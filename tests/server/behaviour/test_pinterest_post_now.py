"""Post now (D6, ADR-0082; technical design, *Post now*): on Trial, creates an approved pin in
Pinterest's sandbox with a ``post_now`` row and leaves the pin approved; behind the Standard
flag, creates it on production, marks it ``posted`` with ``posted_early`` and leaves it out of
the next CSV (:class:`~tests.support.pinterest.PinWorld`)."""

from __future__ import annotations

import base64
import csv
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core import connections
from etsy_listings.core.application.pinterest import connection as pinterest_connection
from etsy_listings.core.application.pinterest.connection import (
    PinterestAuthIssue,
    write_auth_issue,
)
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    Environment,
    PinterestAuthError,
    PinterestError,
)
from etsy_listings.core.pinterest.model import Board, Pin, PinWeek, Readback

from tests.support.builders import FIXTURE_LISTING, edit_listing
from tests.support.pinterest import (
    WEEK,
    PinWorld,
    make_pin,
    pin_world,
    variant,
)
from tests.support.pinterest_stats import sign_in
from tests.support.t3 import THREAD

T0 = datetime.now(UTC).replace(microsecond=0)
DAY, HOUR = timedelta(days=1), timedelta(hours=1)
LINK = "https://naturallyinkedstudio.etsy.com/listing/4630158848"
HIKING = "b-1"
JPEG = b"\xff\xd8 a made-up picture"


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """Signed in to both environments, with a ready week whose slots are days away."""
    global T0  # noqa: PLW0603 -- slots stay ahead of the wall clock routes stamp
    T0 = datetime.now(UTC).replace(microsecond=0)
    edit_listing(workspace_root, etsy={"title": "Vintage Hiking Tee"})
    world = pin_world(workspace_root, monkeypatch)
    world.now = T0
    for environment in Environment:
        sign_in(world.workspace, environment)
    world.api.put_board(ApiBoard(id=HIKING, name="Hiking Shirts"))
    world.store.put_board(Board(name="Hiking Shirts", id=HIKING))
    done = Readback(on=WEEK, sent_at=T0, done_at=T0)
    slots = (T0 + DAY, T0 + 2 * DAY)
    values = {"status": "ready", "thread_id": THREAD, "created_at": T0, "slots": slots}
    world.store.put_week(PinWeek(id=WEEK, readback=done, **values))
    return world


def _pin(world: PinWorld, n: int = 1, **changes: Any) -> Pin:
    file = f".state/pinterest/{WEEK}/media/{WEEK}-{n}.jpg"
    path = world.workspace.root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(JPEG)
    media = {"file": file, "render": "done"}
    given = {
        "slot_at": T0 + n * DAY,
        "status": "approved",
        "approved_at": T0 - HOUR,
        "link": LINK,
        "media": media,
    }
    pin = make_pin(n, **(given | changes))
    world.store.put_pin(pin)
    return pin


# Trial: sandbox copies


def test_post_now_makes_an_approved_pin_in_the_sandbox_and_leaves_it_approved(
    world: PinWorld,
) -> None:
    pin = _pin(world)

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "approved"
    assert body["posted_early"] is False
    assert body["sandbox"]["status"] == "made"
    assert body["sandbox"]["error"] is None
    assert world.pin(pin.id).status == "approved"
    assert world.sandbox.calls == ["create_board", "create_pin"]
    assert not {"create_board", "create_pin"} & set(world.api.calls)

    [test] = world.store.sandbox_tests(pin.id)
    assert (test.id, test.kind, test.status) == (f"{pin.id}-1", "post_now", "made")
    assert test.sandbox_pin_id is not None
    sent = world.sandbox.sent[test.sandbox_pin_id]
    assert (sent.title, sent.link) == (pin.title, LINK)
    assert base64.b64decode(sent.media_source.data) == JPEG


def test_pressing_post_now_again_reuses_the_sandbox_board_and_adds_a_row(world: PinWorld) -> None:
    pin = _pin(world)

    first = world.post(f"pins/{pin.id}/post-now")
    second = world.post(f"pins/{pin.id}/post-now")

    assert (first.status_code, second.status_code) == (200, 200)
    tests = world.store.sandbox_tests(pin.id)
    assert [(t.id, t.kind, t.status) for t in tests] == [
        (f"{pin.id}-1", "post_now", "made"),
        (f"{pin.id}-2", "post_now", "made"),
    ]
    assert world.sandbox.calls.count("create_board") == 1


def test_a_sandbox_refusal_records_a_failed_post_now_row_and_keeps_the_pin_approved(
    world: PinWorld,
) -> None:
    pin = _pin(world)
    world.sandbox.fail(PinterestError("board name too long", status=400))

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "approved"
    assert body["sandbox"]["status"] == "failed"
    assert body["sandbox"]["error"] == "board name too long"
    [test] = world.store.sandbox_tests(pin.id)
    assert (test.kind, test.status, test.error) == ("post_now", "failed", "board name too long")


# Refusals


@pytest.mark.parametrize("status", ["pending", "skipped", "uploading", "scheduled", "posted"])
def test_post_now_refuses_every_status_other_than_approved(world: PinWorld, status: str) -> None:
    pin = _pin(world, status=status)

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert world.sandbox.calls == []
    assert world.store.sandbox_tests(pin.id) == []


def test_post_now_refuses_a_video_pin_during_trial(world: PinWorld) -> None:
    pin = _pin(world, pattern="video")

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "video" in response.json()["detail"].lower()
    assert world.sandbox.calls == []
    assert world.store.sandbox_tests(pin.id) == []


def test_post_now_refuses_with_needs_you_without_a_sandbox_token(world: PinWorld) -> None:
    pin = _pin(world)
    connections.pinterest_tokens_file(world.workspace.root, Environment.SANDBOX).unlink()

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "etsy-listings pinterest auth" in response.json()["detail"]
    assert world.sandbox.calls == []


def test_post_now_refuses_with_needs_you_when_sandbox_auth_failed(world: PinWorld) -> None:
    pin = _pin(world)
    write_auth_issue(
        world.workspace,
        PinterestAuthIssue(environment=Environment.SANDBOX, reason="Expired", at=T0),
    )

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "etsy-listings pinterest auth" in response.json()["detail"]
    assert world.sandbox.calls == []


def test_a_refused_sandbox_sign_in_during_post_now_records_no_sandbox_row(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.fail(PinterestAuthError(Environment.SANDBOX, "Expired"))

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "etsy-listings pinterest auth" in response.json()["detail"]
    assert world.store.sandbox_tests(pin.id) == []


# Standard access (behind the flag, switched on in a later PR)


def test_with_standard_access_post_now_publishes_to_production_and_skips_the_next_csv(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    world.store.put_seo(FIXTURE_LISTING, (variant("v1"),))
    early = _pin(world, 1, variant_id="v1")
    later = _pin(world, 2)

    response = world.post(f"pins/{early.id}/post-now")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["posted_early"], body["locked"]) == ("posted", True, True)
    assert body["pinterest_id"] is not None
    assert body["url"] == f"https://www.pinterest.com/pin/{body['pinterest_id']}/"
    assert world.sandbox.calls == []
    assert world.api.calls == ["create_pin"]
    assert world.store.sandbox_tests(early.id) == []
    [used] = world.store.seo(FIXTURE_LISTING)
    assert used.used_at is not None

    world.run()
    rows = list(csv.DictReader(io.StringIO((world.run_folder / "upload-1.csv").read_text("utf-8"))))
    assert [row["Title"] for row in rows] == [later.title]


def test_with_standard_access_post_now_creates_a_new_board_on_production(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    pin = _pin(world, board="Trail Shirts", new_board=True)

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 200, response.text
    assert response.json()["new_board"] is False
    assert world.api.calls == ["boards", "create_board", "create_pin"]
    assert any(b.name == "Trail Shirts" and b.id is not None for b in world.store.boards())


def test_with_standard_access_post_now_refuses_without_a_production_token(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    pin = _pin(world)
    connections.pinterest_tokens_file(world.workspace.root, Environment.PRODUCTION).unlink()

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "etsy-listings pinterest auth" in response.json()["detail"]
    assert world.pin(pin.id).status == "approved"


def test_with_standard_access_a_production_refusal_leaves_the_pin_approved(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    pin = _pin(world)
    world.api.fail(PinterestError("Pinterest refused it: link rejected", status=400))

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "link rejected" in response.json()["detail"]
    assert world.pin(pin.id).status == "approved"
    assert world.pin(pin.id).posted_early is False


def test_connection_reports_standard_when_the_flag_is_on(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert world.get("connection")["access"] == "trial"
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    assert world.get("connection")["access"] == "standard"
