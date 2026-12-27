"""The Chrome extension's API, ``/api/extension`` (technical design, *Chrome extension*;
extension-updates.md; plan PR 14). The extension reports what it sees on Etsy Messages and
the app applies it through the transition table; nothing here sends on Etsy.

The built extension's folder is a temp dir: tests never read the seller's install."""

from __future__ import annotations

import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from etsy_listings.core.application.orders.deadlines import check_deadlines
from etsy_listings.core.application.receipts import send_watch
from etsy_listings.core.application.receipts.readings import send_readings
from etsy_listings.core.browser_extension import capture_alert
from etsy_listings.core.config.custom_designs import CustomDesignsSettings
from etsy_listings.core.conversations import ConversationStore, CustomRead, Message
from etsy_listings.core.orders import Variant, transitions
from etsy_listings.core.workspace.sqlite import KV_EXTENSION_HEALTH, kv_get, state_db
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app

from tests.support.clients import FakeClients
from tests.support.custom_journey import BUILD
from tests.support.custom_order import (
    MODEL,
    RECEIPT,
    Api,
    BoughtOrder,
    custom_designs,
    custom_shop,
)
from tests.support.orders import Stage, advance_to
from tests.support.t3 import (
    DesignAgent,
    ScriptedThreads,
    design_queue,
    name_t3_project,
    run_until_idle,
    saves_a_version,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
SETTINGS = CustomDesignsSettings()
EXTENSION_ID = "gldimlijihppolajjcnaokplbapnimfj"
"""Pinned by the manifest's ``key`` (the skeleton's README)."""
REPLY = "Love it! Could his collar be red instead of blue?"
CHANGE_NOTES = "Make his collar red instead of blue; change nothing else."
SENT_AT = "2026-12-02T18:30:00Z"
"""A proof sent in the evening: design.md's reason for the 48-hour print-anyway time."""


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    name_t3_project(workspace_root)
    return custom_shop(workspace_root, proof_mockup={"template": "flat-lay-01"})


@pytest.fixture
def order(workspace: Workspace) -> BoughtOrder:
    return BoughtOrder(workspace)


@pytest.fixture
def extension_dir(tmp_path: Path) -> Path:
    return _built(tmp_path / "browser-extension" / "chrome")


@pytest.fixture
def client(workspace: Workspace, extension_dir: Path) -> TestClient:
    app = create_app(workspace, clients=FakeClients().factories(), extension_dir=extension_dir)
    return TestClient(app, headers={"X-Extension-Version": BUILD})


@pytest.fixture
def api(client: TestClient) -> Api:
    return Api(client)


def _walk(order: BoughtOrder, status: Stage, receipt: int = RECEIPT) -> None:
    """Marco's order walked to ``status``: two candidates with their pictures, ``v1`` picked."""
    advance_to(
        order.store,
        receipt,
        status,
        at=NOW,
        model=MODEL,
        versions=2,
        picked="v1",
        current=False,
        buyer="Marco",
        variant=Variant(colour="Black", size="L"),
        answers={"photo": "photo/1.jpg"},
    )
    folder = order.workspace.order_dir(receipt) / "versions"
    folder.mkdir(parents=True)
    for n in (1, 2, 3):
        (folder / f"v{n}.png").write_bytes(_design(n))


def _design(n: int) -> bytes:
    """A version as the cutout leaves it: RGBA, as the mockup renderer requires."""
    buffer = io.BytesIO()
    Image.new("RGBA", (64 + n, 80), (200, 40 * n, 40, 255)).save(buffer, "PNG")
    return buffer.getvalue()


def _buyer(message_id: str, text: str, **fields: object) -> dict[str, object]:
    return {"id": message_id, "sender": "buyer", "text": text, **fields}


def _capture(api: Api, *messages: dict[str, object]) -> Any:
    return api.post("/api/extension/messages", {"receipt": RECEIPT, "messages": list(messages)})


def _panel(api: Api, **shown_for: str) -> Any:
    return api.get(f"/api/extension/orders/{RECEIPT}", **shown_for)


def _send(api: Api, kind: str | None, message: str, text: str = "Hi Marco") -> Any:
    """The seller sends what the panel inserted for ``kind``: the app checks the words against
    the kind's draft (ADR-0070)."""
    shown = _panel(api, message=kind)["message"] if kind is not None else None
    if shown and shown["kind"] == kind:
        text = shown["text"]
    body = {"receipt": RECEIPT, "message_id": message, "kind": kind, "text": text, "at": SENT_AT}
    return api.post("/api/extension/sent", body)


# ------------------------------------------------------------- the build and its health


def test_the_version_is_the_built_extensions_not_the_apps(
    client: TestClient, workspace: Workspace, extension_dir: Path, tmp_path: Path
) -> None:
    """Asked without the header: the extension learns the version to reload to from this one
    call. The manifest names it, else ``build.json``; there is none before any build."""

    def version(app: Any) -> object:
        answer = TestClient(app).get("/api/extension/version")
        assert answer.status_code == 200
        assert answer.json()["simulator"] is False
        return answer.json()["version"]

    assert version(client.app) == BUILD
    _built(extension_dir, "8ca9eb41-dirty-20261203090000")
    assert version(client.app) == "8ca9eb41-dirty-20261203090000"

    half = _built(tmp_path / "half")
    (half / "manifest.json").unlink()
    assert version(create_app(workspace, extension_dir=half)) == BUILD
    assert version(create_app(workspace, extension_dir=tmp_path / "never-built")) is None


def _built(folder: Path, version: str = BUILD) -> Path:
    """The install folder as the build leaves it: the manifest stamped, and ``build.json``."""
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {"manifest_version": 3, "version": "0.0.1", "version_name": version}
    (folder / "manifest.json").write_bytes(json.dumps(manifest).encode())
    (folder / "build.json").write_bytes(json.dumps({"version": version}).encode())
    return folder


def _health(**report: object) -> dict[str, object]:
    return {"page": "conversation", "messages": 3, "conversations": None, **report}


def test_a_request_from_another_build_is_refused_with_409(client: TestClient, api: Api) -> None:
    """extension-updates.md, *No silent drift*: the extension reloads itself on a 409."""
    old = {"X-Extension-Version": "0443f52e-20261201080000"}

    stale = api.ask("POST", "/api/extension/health", 409, json=_health(), headers=old)

    assert stale["detail"] == {
        "message": "Extension out of date, reloading",
        "expected": BUILD,
        "got": "0443f52e-20261201080000",
    }
    Api(TestClient(client.app)).post("/api/extension/health", _health(), 409)
    api.ask("GET", "/api/extension/needs-you", 409, headers=old)


def test_the_pinned_extensions_origin_is_allowed_and_others_are_not(client: TestClient) -> None:
    def preflight(extension: str) -> dict[str, str]:
        headers = {
            "Origin": f"chrome-extension://{extension}",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-extension-version",
        }
        return dict(client.options("/api/extension/messages", headers=headers).headers)

    allowed = preflight(EXTENSION_ID)

    assert allowed["access-control-allow-origin"] == f"chrome-extension://{EXTENSION_ID}"
    assert "x-extension-version" in allowed["access-control-allow-headers"].lower()
    assert "access-control-allow-origin" not in preflight("aaaabbbbccccddddeeeeffffgggghhhh")


def test_a_capture_that_found_nothing_raises_an_alert_until_one_reads_again(
    api: Api, workspace: Workspace
) -> None:
    """technical design, *Chrome extension*: zero messages captured, or an empty inbox, so a
    markup change cannot break capture silently (design.md). The orders list carries it."""

    def report(**seen: object) -> str | None:
        answer = api.post("/api/extension/health", _health(**seen))["alert"]
        assert api.get("/api/orders")["extension_alert"] == answer
        assert capture_alert(workspace) == answer
        return answer

    assert api.get("/api/orders")["extension_alert"] is None
    assert report() is None
    assert "found no messages" in (report(messages=0) or "")
    inbox = report(page="inbox", messages=0, conversations=0) or ""
    assert "showed no conversations" in inbox
    with state_db(workspace).read() as conn:
        saved = json.loads(kv_get(conn, KV_EXTENSION_HEALTH) or "{}")
    assert (saved["alert"], saved["version"]) == (inbox, BUILD)
    assert report(messages=4) is None


# ------------------------------------------------------- the buyer's replies and revisions


def test_a_buyer_reply_is_recorded_once_and_read_in_a_turn_of_the_orders_thread(
    api: Api, order: BoughtOrder
) -> None:
    """design.md, *Reply*; technical design, *Idempotency*: a captured message is ignored if
    its Etsy message id is already in the receipt's conversation. The reading job sends the
    buyer's words as a turn (ADR-0070)."""
    _walk(order, "proof_sent")

    assert _capture(api, _buyer("13021991552", REPLY))["recorded"] == ["13021991552"]
    assert _capture(api, _buyer("13021991552", REPLY)) == {
        "recorded": [],
        "duplicates": ["13021991552"],
        "classify_run": None,
        "history_verified": False,
        "attachments": [],
    }

    said = order.conversation.buyer_messages()
    assert [(m.message_id, m.text) for m in said] == [("13021991552", REPLY)]
    assert order.runs == []
    threads = ScriptedThreads()
    send_readings(order.workspace, threads, now=NOW)
    [brief] = threads.briefs
    assert f"\n> {REPLY}\n" in brief
    assert order.status == "proof_sent"


def _asked_for_changes(api: Api, order: BoughtOrder, message: str) -> None:
    """The reading job's turn answered with ``design reading``, as the agent records it, then
    the design run the reading queued, if any."""
    workspace = order.workspace
    _capture(api, _buyer(message, REPLY))
    assert send_readings(workspace, ScriptedThreads(), now=NOW) == 1
    read = api.post(f"/messages/{message}/reading", {"value": "changes", "note": CHANGE_NOTES})
    assert read == {"vocabulary": "custom", "value": "changes"}
    agent = DesignAgent(workspace, {"edit": saves_a_version(workspace)})
    run_until_idle(design_queue(agent, clock=lambda: NOW))


def _revised(order: BoughtOrder, times: int) -> None:
    """``times`` revised proofs sent after the first proof, each on a change request."""
    _walk(order, "proof_sent")
    for revision in range(1, times + 1):
        transitions.reply_classified(
            order.store, RECEIPT, classification="changes", at=NOW, settings=SETTINGS
        )
        transitions.run_requested(order.store, RECEIPT, job="edit", at=NOW)
        transitions.run_finished(order.store, RECEIPT, at=NOW)
        transitions.proof_sent(order.store, RECEIPT, at=NOW, settings=SETTINGS)
        assert order.part.revisions_used == revision


def test_revisions_past_the_free_ones_are_made_once_then_only_when_the_seller_says_so(
    api: Api, order: BoughtOrder
) -> None:
    """design.md, *Revise*: the first change request past the free revisions is still made,
    and its proof says further ones cost extra. The next waits for **Make it anyway**, which
    works from the notes an automatic revision would, not the buyer's message. Messages sent
    and captured are never rewritten: each step only appends to the order's log and the
    receipt's conversation."""

    def written() -> tuple[list[Any], list[Any]]:
        return order.store.events_after(RECEIPT, 0), order.conversation.messages()

    def only_appended(before: tuple[list[Any], list[Any]]) -> tuple[list[Any], list[Any]]:
        after = written()
        assert all(now[: len(then)] == then for then, now in zip(before, after, strict=True))
        return after

    _revised(order, 2)
    _send(api, None, "13021990020", text="Here is revision 2.")
    before = written()

    _asked_for_changes(api, order, "13021991560")

    before = only_appended(before)
    assert order.status == "awaiting_review"
    assert api.get()["custom"]["presentation"]["label"] == "Review revision"
    assert [run.job for run in order.runs] == ["edit"]
    [read] = order.conversation.custom_readings()
    assert read.by == "ai"
    assert "Past the 2 free revisions, at no extra cost" in (read.action or "")
    message = _panel(api)["message"]
    assert message["kind"] == "extra-revised-proof"
    assert "no additional cost, but further revisions will cost extra" in message["text"]

    _send(api, "extra-revised-proof", "13021990021")
    _asked_for_changes(api, order, "13021991561")
    priced = _send(api, "extra-revision-price", "13021990022")

    before = only_appended(before)
    assert priced["status"] == "extra_revision_requested", "the buyer pays a custom order on Etsy"
    assert len(order.runs) == 1

    made = api.post("/extra-revision", status=201)

    only_appended(before)
    assert made["custom"]["order"]["status"] == order.status == "generating"
    assert (order.runs[-1].job, order.runs[-1].notes) == ("edit", CHANGE_NOTES)


def test_make_it_anyway_on_an_order_classified_before_notes_were_kept_uses_the_buyer_s_words(
    api: Api, order: BoughtOrder
) -> None:
    _revised(order, 2)
    api.post("/extra-revision", status=409)
    assert order.runs == [], "nothing extra was asked for"
    said = Message(message_id="m4", sender="buyer", text=REPLY, at=NOW, recorded_at=NOW)
    read = CustomRead(at=NOW, recorded_at=NOW, messages=["m4"], by="ai", value="changes")
    ConversationStore(order.workspace).append(RECEIPT, said, read)
    order.change(revisions_used=3)
    transitions.reply_classified(
        order.store, RECEIPT, classification="changes", at=NOW, settings=SETTINGS
    )

    api.post("/extra-revision", status=201)

    assert order.runs[-1].notes == REPLY


# ------------------------------------------------------------------- the seller's sends


def test_a_sent_proof_moves_the_order_on_records_it_and_starts_the_reply_clock(
    api: Api, order: BoughtOrder
) -> None:
    """technical design, *Sending through the extension*; P5: the hours come from settings."""
    custom_designs(order.workspace.root, reply_within_hours=12, print_anyway_after_hours=30)
    _walk(order, "proof_ready")

    answer = _send(api, "proof", "13021990001")

    assert answer == {"status": "proof_sent", "proof": 1, "duplicate": False}
    deadlines = order.part.deadlines
    assert deadlines is not None
    assert deadlines.reminder.isoformat() == "2026-12-03T06:30:00+00:00"
    assert deadlines.print_anyway.isoformat() == "2026-12-04T00:30:00+00:00"
    proof = order.folder / "proofs" / "1"
    assert [path.name for path in proof.iterdir()] == ["proof.json"], "v1.png is its only picture"
    recorded = json.loads((proof / "proof.json").read_bytes())
    assert (recorded["version"], recorded["message_id"]) == ("v1", "13021990001")
    assert recorded["colour"] == "Black"
    [message] = order.conversation.messages()
    assert message.message_id == "13021990001"
    assert message.text.startswith("Hi Marco,\n\nHere is the proof")
    [sent] = order.conversation.sends()
    assert (sent.message_id, sent.kind, sent.proof) == ("13021990001", "proof", 1)
    assert sent.versions == ["v1"]


def test_an_approved_proof_goes_with_its_images_in_the_sellers_words(
    api: Api, order: BoughtOrder
) -> None:
    """ADR-0080: the order page drafts the proof with both images; the seller rewrites it and
    approves it; the extension attaches the images, sends it and reports what it read back."""
    _walk(order, "proof_ready")
    draft = api.get()["draft"]
    assert (draft["kind"], draft["tag"]) == ("proof", "Proof")
    assert [a["role"] for a in draft["attachments"]] == ["design", "mockup"]
    words = "Marco! Here it is. Tell me what you think."

    approved = api.post("/outbox", {"kind": "proof", "text": words})

    assert approved["outgoing"]["attachments"] == draft["attachments"]
    [send] = api.get("/api/extension/send-watch")["outbox"]
    assert (send["text"], send["attachments"]) == (words, draft["attachments"])
    claimed = api.post(f"/api/extension/outbox/{RECEIPT}/claim")
    assert claimed["send"] == send
    read_back = {"message_id": "13021990001", "text": words, "at": SENT_AT}
    report = {"claim": claimed["claim"], **read_back}
    api.post(f"/api/extension/outbox/{RECEIPT}/sent", report, 204)
    assert order.status == "proof_sent"
    [sent] = order.conversation.sends()
    assert (sent.kind, sent.how) == ("proof", "extension")


def test_an_approved_proof_isnt_sent_with_another_version_picked_or_once_the_order_is_past_it(
    api: Api, order: BoughtOrder
) -> None:
    approval, claim = {"kind": "proof", "text": "Here."}, f"/api/extension/outbox/{RECEIPT}/claim"
    _walk(order, "proof_ready")
    api.post("/outbox", approval)

    transitions.version_picked(order.store, RECEIPT, version="v2", at=NOW)

    api.post(claim, status=409)
    page = api.get()
    assert (page["outgoing"], page["draft"]["kind"]) == (None, "proof")

    api.post("/outbox", approval)
    transitions.proof_sent(order.store, RECEIPT, at=NOW, settings=SETTINGS)
    api.post(claim, status=409)


def test_a_proof_sent_while_none_is_being_picked_is_recorded_with_a_warning(
    api: Api, order: BoughtOrder
) -> None:
    """The message went out on Etsy, so it is on the timeline and not reported again."""
    _walk(order, "proof_sent")

    answer = _send(api, "proof", "13021990005")

    assert answer == {"status": "proof_sent", "proof": None, "duplicate": False}
    assert _send(api, "proof", "13021990005")["duplicate"] is True
    assert len(order.part.proofs_sent) == 1
    assert order.store.events(RECEIPT)[-1].kind == "warning"
    assert [s.message_id for s in order.conversation.sends()] == ["13021990005"]


# ------------------------------------------------------------------ the panel and popup


def test_the_panel_offers_the_proof_with_its_message_and_both_images(
    api: Api, order: BoughtOrder
) -> None:
    """interactions, *Etsy extension* (Proof ready): the order, the two attachments and the
    message *Insert proof* fills, which the panel shows first."""
    _walk(order, "proof_ready")

    panel = _panel(api)

    assert (panel["state"], panel["label"]) == ("proof_ready", "Pick a proof")
    assert (panel["group"], panel["order_url"]) == ("needs_you", f"/orders/{RECEIPT}")
    message = panel["message"]
    assert message["kind"] == "proof"
    assert message["text"].startswith("Hi Marco,")
    assert "Free revisions left: 2." in message["text"]
    assert "Please reply within 24 hours." in message["text"]
    design, mockup = panel["attachments"]
    assert (design["role"], mockup["role"]) == ("design", "mockup")
    assert api.client.get(design["url"]).content == _design(1)
    assert "template=flat-lay-01" in mockup["url"]
    assert "colour=black" in mockup["url"]
    assert api.client.get(mockup["url"]).headers["content-type"].startswith("image/")


def test_the_panel_shows_the_message_asked_for_and_the_printing_notice_until_it_is_sent(
    api: Api, order: BoughtOrder
) -> None:
    """The Next card's send button carries the message kind, which wins over the status's.
    design.md, *Silence*: the proof prints anyway and the seller sends the notice."""
    _walk(order, "proof_sent")
    for kind in ("reminder", "photo-request"):
        assert _panel(api, message=kind)["message"]["kind"] == kind

    check_deadlines(order.workspace, now=NOW + timedelta(hours=48))
    assert _panel(api)["message"]["kind"] == "printing-notice"
    _send(api, "printing-notice", "13021990009")

    panel = _panel(api)
    assert (panel["state"], panel["message"]) == ("waiting", None)


def test_the_popup_lists_the_orders_waiting_on_the_seller(api: Api, order: BoughtOrder) -> None:
    """The toolbar popup's *Waiting on you*: the Custom orders page's Needs you group. An order
    waiting on the buyer isn't in it."""
    _walk(order, "proof_ready")
    _walk(order, "proof_sent", receipt=RECEIPT + 1)

    marco = {"receipt": RECEIPT, "buyer_first_name": "Marco"}
    waiting = {**marco, "label": "Pick a proof", "message": None}
    assert api.get("/api/extension/needs-you") == {"orders": [waiting]}


# ---------------------------------------------------- a send the extension can't see


def test_a_phone_send_has_the_extension_check_its_conversation(
    api: Api, order: BoughtOrder
) -> None:
    """A phone's *Copy & open in Etsy* sends where the extension can't see: until the app
    knows the conversation the extension checks the inbox's newest threads, then that one."""

    def watched() -> tuple[list[int], bool]:
        answer = api.get("/api/extension/send-watch")
        assert answer["outbox"] == []
        return answer["conversations"], answer["new_conversation"]

    _walk(order, "proof_sent")
    assert watched() == ([], False)

    api.post("/send-watch", status=204)
    assert watched() == ([], True)
    order.change(shared={"conversation_id": 1489203317})
    assert watched() == ([1489203317], False)
    api.of(RECEIPT + 9).post("/send-watch", status=404)


def test_a_send_watch_ends_after_ten_minutes_or_once_the_message_is_read_back(
    order: BoughtOrder,
) -> None:
    workspace, later = order.workspace, NOW + timedelta(minutes=2)
    send_watch.watch_send(workspace, RECEIPT, now=NOW)
    assert send_watch.watching(workspace, now=NOW + timedelta(minutes=9)).new_conversation
    assert not send_watch.watching(workspace, now=NOW + timedelta(minutes=10)).new_conversation

    _walk(order, "proof_sent")
    order.change(shared={"conversation_id": 2000})
    said = {"sender": "seller", "text": "Hi"}
    earlier = Message(message_id="s1", at=NOW, recorded_at=NOW, **said)
    ConversationStore(workspace).append(RECEIPT, earlier)
    send_watch.watch_send(workspace, RECEIPT, now=NOW)
    assert send_watch.watching(workspace, now=later).conversations == [2000]
    went = Message(message_id="s2", at=later, recorded_at=later, **said)
    ConversationStore(workspace).append(RECEIPT, went)
    assert send_watch.watching(workspace, now=later).conversations == []


def test_concurrent_send_watches_preserve_every_watched_conversation(order: BoughtOrder) -> None:
    workspace, receipts = order.workspace, [RECEIPT + n for n in range(6)]
    for receipt in receipts:
        _walk(order, "proof_sent", receipt=receipt)
        BoughtOrder(workspace, receipt).change(shared={"conversation_id": receipt})

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda r: send_watch.watch_send(workspace, r, now=NOW), receipts))

    watched = send_watch.watching(workspace, now=NOW + timedelta(minutes=1))
    assert sorted(watched.conversations) == receipts
    assert not watched.new_conversation


# ------------------------------------------------------------------- the buyer's photos

PHOTO_URL = "https://i.etsystatic.com/biscuit-again.jpg"


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), (120, 100, 80)).save(buffer, "JPEG")
    return buffer.getvalue()


def _attach(api: Api, message: str, status: int = 200, image: bytes | None = None) -> Any:
    data = {"receipt": str(RECEIPT), "message_id": message, "url": PHOTO_URL}
    files = {"image": ("photo.jpg", _jpeg() if image is None else image, "image/jpeg")}
    return api.ask("POST", "/api/extension/attachments", status, data=data, files=files)


def _needs_photo(order: BoughtOrder) -> None:
    order.bought(NOW, answers={"photo": "photo/1.jpg", "name": "Biscuit"})
    transitions.run_requested(order.store, RECEIPT, job="photo-check", at=NOW)
    problem = "Half of his face is in shadow."
    transitions.photo_checked(order.store, RECEIPT, problem=problem, at=NOW)


def _attached(order: BoughtOrder) -> list[dict[str, Any]]:
    events = order.store.events(RECEIPT)
    return [event.payload for event in events if event.payload.get("attachment")]


def test_a_new_photo_from_the_buyer_replaces_the_one_that_needed_a_clearer_photo(
    api: Api, order: BoughtOrder
) -> None:
    """design.md: needs_photo, then the new photo is captured, then the check runs again and
    generation follows."""
    _needs_photo(order)
    better = _buyer("13021991600", "Here's a better one!")

    captured = _capture(api, {**better, "attachments": [PHOTO_URL]})

    assert captured["attachments"] == [{"message_id": "13021991600", "url": PHOTO_URL}]
    assert _attach(api, "13021991600") == {"status": "photo_check"}
    assert order.part.answers["photo"] == "photo/message-1.jpg"
    assert (order.folder / "photo" / "message-1.jpg").read_bytes() == _jpeg()
    [note] = _attached(order)
    assert (note["photo"], note["replaced"]) == ("photo/message-1.jpg", "photo/1.jpg")
    assert (order.runs[-1].job, order.runs[-1].state) == ("photo-check", "queued")
    assert _capture(api, better)["attachments"] == []
    assert _attach(api, "13021991600") == {"status": "photo_check"}, "saved once"
    assert (len(_attached(order)), len(order.runs)) == (1, 1)


def test_a_photo_on_an_order_that_has_its_photo_is_only_recorded(
    api: Api, order: BoughtOrder
) -> None:
    _walk(order, "proof_sent")
    _capture(api, _buyer("13021991601", "Another angle", attachments=[PHOTO_URL]))

    _attach(api, "13021991601")

    assert (order.part.answers["photo"], order.status) == ("photo/1.jpg", "proof_sent")
    [note] = _attached(order)
    assert note["photo"] == "photo/message-1.jpg"
    assert "replaced" not in note


def test_an_attachment_no_captured_message_named_or_no_image_is_refused(
    api: Api, order: BoughtOrder
) -> None:
    _needs_photo(order)

    _attach(api, "13021999999", 404)
    _capture(api, _buyer("1302", "", attachments=[PHOTO_URL]))
    _attach(api, "1302", 422, image=b"not an image")
    assert order.status == "needs_photo"
