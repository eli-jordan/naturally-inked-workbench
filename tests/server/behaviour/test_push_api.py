"""The push API the Home Screen app turns notifications on with (technical design, *API*): it
keeps devices by endpoint, never hands an endpoint back, refuses a plain ``http:`` origin, and
sends a test. ``pywebpush.webpush`` is patched where a real sender is used (plan, P4)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.push.keys import vapid_keys
from etsy_listings.core.push.samples import SAMPLE_KINDS
from etsy_listings.core.push.sender import PushSender, RecordingSender, WebPushSender
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app
from etsy_listings.server.api.simulator import SimulatorMode

from tests.support.custom_order import Api

ORIGIN = "https://studio.tailnet.ts.net"
ENDPOINT = "https://web.push.apple.com/QAbc"


def _push(
    workspace: Workspace, sender: PushSender | None = None, simulator: SimulatorMode | None = None
) -> Api:
    app = create_app(workspace, push_sender=sender, simulator=simulator)
    return Api(TestClient(app), "/api/push")


@pytest.fixture
def push(workspace: Workspace) -> Api:
    return _push(workspace)


def _subscribe(
    push: Api, endpoint: str = ENDPOINT, *, origin: str | None = ORIGIN, status: int = 201
) -> dict[str, Any]:
    keys = {"p256dh": "BPub", "auth": "a1"}
    subscription = {"endpoint": endpoint, "expirationTime": None, "keys": keys}
    body = {"subscription": subscription, "name": "iPhone"}
    headers = {} if origin is None else {"Origin": origin}
    return push.ask("POST", "/devices", status, json=body, headers=headers)


def test_a_subscribed_device_is_listed_without_its_endpoint(
    push: Api, workspace: Workspace
) -> None:
    added = _subscribe(push)

    body = push.get()

    assert body["public_key"] == vapid_keys(workspace).public_key
    listed = {"name": "iPhone", "created_at": added["created_at"], "last_reached_at": None}
    assert body["devices"] == [{"id": added["id"], **listed}]
    assert "web.push.apple.com" not in json.dumps([body, added])


def test_a_plain_http_origin_is_refused(push: Api) -> None:
    refused = _subscribe(push, origin="http://192.168.1.20:8000", status=400)
    _subscribe(push, origin=None, status=400)

    assert "HTTPS" in refused["detail"]
    assert push.get()["devices"] == []


def test_lookup_finds_this_browsers_device_by_its_endpoint(push: Api) -> None:
    added = _subscribe(push)

    assert push.post("/devices/lookup", {"endpoint": ENDPOINT}) == added
    push.post("/devices/lookup", {"endpoint": ENDPOINT + "x"}, status=404)


def test_a_removed_device_stops_being_listed(push: Api) -> None:
    device = f"/devices/{_subscribe(push)['id']}"

    push.ask("DELETE", device, 204)
    push.ask("DELETE", device, 404)

    assert push.get()["devices"] == []


def test_the_test_push_reaches_the_device_through_the_real_sender(
    monkeypatch: pytest.MonkeyPatch, workspace: Workspace
) -> None:
    sent: list[dict[str, Any]] = []

    def webpush(**kwargs: Any) -> SimpleNamespace:
        sent.append(kwargs)
        return SimpleNamespace(status_code=201)

    monkeypatch.setattr("pywebpush.webpush", webpush)
    push = _push(workspace, WebPushSender(workspace))
    device = _subscribe(push)["id"]

    delivery = push.post(f"/devices/{device}/test")

    assert delivery == {"ok": True, "status": 201, "gone": False, "reason": ""}
    (call,) = sent
    assert call["subscription_info"]["endpoint"] == ENDPOINT
    payload = json.loads(call["data"])
    assert payload["web_push"] == 8030
    assert payload["notification"] == {
        "title": "🔔 Notifications are on",
        "body": "Nothing needs you right now",
        "navigate": f"{ORIGIN}/orders",
        "app_badge": "0",
        "tag": "test",
    }
    assert "extras" not in payload
    (listed,) = push.get()["devices"]
    assert listed["last_reached_at"] is not None


def test_a_test_push_answered_gone_forgets_the_device(workspace: Workspace) -> None:
    sender = RecordingSender()
    push = _push(workspace, sender)
    device = _subscribe(push)["id"]
    sender.gone.add(device)

    assert push.post(f"/devices/{device}/test")["gone"] is True

    assert push.get()["devices"] == []
    push.post("/devices/unknown/test", status=404)


def test_a_server_without_a_sender_says_so(push: Api) -> None:
    device = _subscribe(push)["id"]

    delivery = push.post(f"/devices/{device}/test")

    assert delivery["ok"] is False
    assert "--push" in delivery["reason"]


def test_only_a_simulator_sends_sample_pushes(workspace: Workspace) -> None:
    push = _push(workspace, RecordingSender())
    device = _subscribe(push)["id"]

    push.post(f"/devices/{device}/sample/question", status=404)


def test_a_simulator_sends_each_sample_to_that_device_alone(
    workspace: Workspace, tmp_path: Path
) -> None:
    sender = RecordingSender()
    page = tmp_path / "simulator.html"
    page.write_text("<html></html>", encoding="utf-8")
    simulator = SimulatorMode(base_url="http://localhost:8100", page=page)
    push = _push(workspace, sender, simulator)
    device = _subscribe(push)["id"]
    _subscribe(push, "https://web.push.apple.com/Other")

    for kind in SAMPLE_KINDS:
        assert push.post(f"/devices/{device}/sample/{kind}")["ok"] is True

    assert {pushed_to.id for pushed_to, _ in sender.sent} == {device}
    titles = [pushed.title for _, pushed in sender.sent]
    assert titles[SAMPLE_KINDS.index("printify_approval")] == "✅ Approve Alex's order in Printify"
    push.post(f"/devices/{device}/sample/nope", status=422)
