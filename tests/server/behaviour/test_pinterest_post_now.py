"""Post now (D6, ADR-0082; technical design, *Post now*): on Trial, creates an approved pin in
Pinterest's sandbox with a ``post_now`` row and leaves the pin approved; behind the Standard
flag, creates it on production, marks it ``posted`` with ``posted_early`` and leaves it out of
the next CSV (:class:`~tests.support.pinterest.PinWorld`)."""

from __future__ import annotations

import base64
import csv
import io
import threading
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core import connections
from etsy_listings.core.application.pinterest import connection as pinterest_connection
from etsy_listings.core.application.pinterest.connection import (
    PinterestConnection,
    disconnect_workspace,
)
from etsy_listings.core.application.pinterest.jobs import STATS_JOB
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    ApiPin,
    Environment,
    NewPin,
    PinterestAuthError,
    PinterestError,
    PinterestUnreachableError,
)
from etsy_listings.core.pinterest import auth_state
from etsy_listings.core.pinterest.auth_state import PinterestAuthIssue
from etsy_listings.core.pinterest.model import Board, Pin, PinWeek, Readback

from tests.support.builders import FIXTURE_LISTING, edit_listing
from tests.support.pinterest import (
    WEEK,
    PinWorld,
    make_pin,
    pin_world,
    published,
    record_sandbox,
    saved_by_an_earlier_version,
    variant,
)
from tests.support.pinterest_stats import sign_in
from tests.support.t3 import THREAD

T0 = datetime.now(UTC).replace(microsecond=0)
DAY, HOUR, MINUTE = timedelta(days=1), timedelta(hours=1), timedelta(minutes=1)
LINK = "https://naturallyinkedstudio.etsy.com/listing/4630158848"
HIKING = "b-1"
LOST = PinterestUnreachableError("The app couldn't reach Pinterest: timed out")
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
    world.own_board(board_id=HIKING)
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


@pytest.fixture
def standard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)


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
    assert world.sandbox.creates == ["create_board", "create_pin"]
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
    assert world.sandbox.creates.count("create_board") == 1


def test_a_sandbox_refusal_records_a_failed_post_now_row_and_keeps_the_pin_approved(
    world: PinWorld,
) -> None:
    pin = _pin(world)
    world.sandbox.fail(PinterestError("board name too long", status=400), on="create_board")

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "approved"
    assert body["sandbox"]["status"] == "failed"
    assert body["sandbox"]["error"] == "board name too long"
    [test] = world.store.sandbox_tests(pin.id)
    assert (test.kind, test.status, test.error) == ("post_now", "failed", "board name too long")


def test_a_copy_with_no_answer_is_found_by_the_next_press_not_made_again(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.fail(LOST, on="create_pin", after=True)

    first = world.post(f"pins/{pin.id}/post-now")
    at_once = world.post(f"pins/{pin.id}/post-now")
    connection: PinterestConnection = world.client.app.state.services.pinterest_connection  # type: ignore[attr-defined]  # -- TestClient types app as ASGIApp
    connection.clock = lambda: datetime.now(UTC) + 11 * MINUTE
    second = world.post(f"pins/{pin.id}/post-now")

    assert (first.status_code, at_once.status_code) == (422, 422)
    assert "still finding out" in first.json()["detail"]
    assert "waiting before it calls Pinterest again" in at_once.json()["detail"]
    assert (second.status_code, second.json()["sandbox"]["status"]) == (200, "made")
    assert world.sandbox.creates == ["create_board", "create_pin"]
    assert len(world.store.sandbox_tests(pin.id)) == 1


# Refusals


@pytest.mark.parametrize("status", ["pending", "skipped", "uploading", "scheduled", "posted"])
def test_post_now_refuses_every_status_other_than_approved(world: PinWorld, status: str) -> None:
    pin = _pin(world, status=status)

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert world.sandbox.creates == []
    assert world.store.sandbox_tests(pin.id) == []


def test_post_now_refuses_a_video_pin_during_trial(world: PinWorld) -> None:
    pin = _pin(world, pattern="video")

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "video" in response.json()["detail"].lower()
    assert world.sandbox.creates == []
    assert world.store.sandbox_tests(pin.id) == []


def test_post_now_refuses_with_needs_you_without_a_sandbox_token(world: PinWorld) -> None:
    pin = _pin(world)
    connections.pinterest_tokens_file(world.workspace.root, Environment.SANDBOX).unlink()

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "naturally-inked-workbench pinterest auth" in response.json()["detail"]
    assert world.sandbox.creates == []


def test_post_now_refuses_with_needs_you_when_sandbox_auth_failed(world: PinWorld) -> None:
    pin = _pin(world)
    issue = PinterestAuthIssue(reason="Expired", at=T0)
    auth_state.update(world.workspace, Environment.SANDBOX, lambda _held: {"issue": issue})

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "naturally-inked-workbench pinterest auth" in response.json()["detail"]
    assert world.sandbox.creates == []


def test_a_refused_sandbox_sign_in_during_post_now_records_no_sandbox_row(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.fail(PinterestAuthError(Environment.SANDBOX, "Expired"))

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "naturally-inked-workbench pinterest auth" in response.json()["detail"]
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
    assert world.sandbox.creates == []
    assert world.api.creates == ["create_pin"]
    assert world.store.sandbox_tests(early.id) == []
    [used] = world.store.seo(FIXTURE_LISTING)
    assert used.used_at is not None

    world.run()
    [uploaded] = world.run_folder.glob("upload-*.csv")
    rows = list(csv.DictReader(io.StringIO(uploaded.read_text("utf-8"))))
    assert [row["Title"] for row in rows] == [later.title]


def test_with_standard_access_post_now_creates_a_new_board_on_production(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    pin = _pin(world, board="Trail Shirts", new_board=True)

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 200, response.text
    assert response.json()["new_board"] is False
    assert world.api.creates == ["create_board", "create_pin"]
    assert any(b.name == "Trail Shirts" and b.id is not None for b in world.boards)


def test_with_standard_access_post_now_refuses_without_a_production_token(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    pin = _pin(world)
    connections.pinterest_tokens_file(world.workspace.root, Environment.PRODUCTION).unlink()

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "naturally-inked-workbench pinterest auth" in response.json()["detail"]
    assert world.pin(pin.id).status == "approved"


def test_with_standard_access_a_production_refusal_leaves_the_pin_approved(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    pin = _pin(world)
    refused = PinterestError("Pinterest refused it: link rejected", status=400)
    world.api.fail(refused, on="create_pin")

    response = world.post(f"pins/{pin.id}/post-now")

    assert response.status_code == 422
    assert "link rejected" in response.json()["detail"]
    assert world.pin(pin.id).status == "approved"
    assert world.pin(pin.id).posted_early is False


def test_two_presses_at_once_post_one_pin(world: PinWorld, standard: None) -> None:
    pin = _pin(world)
    create = world.api.create_pin
    answers: list[int] = []
    second = threading.Thread(
        target=lambda: answers.append(world.post(f"pins/{pin.id}/post-now").status_code)
    )

    def slowly(new: NewPin) -> ApiPin:
        if not answers and not second.ident:
            second.start()
        return create(new)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(world.api, "create_pin", slowly)
        first = world.post(f"pins/{pin.id}/post-now")
        second.join(timeout=30)

    # The second is refused while the first is still posting, or answered with the pin it posted.
    assert first.status_code == 200
    assert answers in ([200], [422])
    assert world.api.creates == ["create_pin"]
    assert world.pin(pin.id).status == "posted"


def test_a_live_post_with_no_answer_is_locked_then_found(world: PinWorld, standard: None) -> None:
    pin = _pin(world)
    world.api.fail(LOST, on="create_pin", after=True)

    assert world.post(f"pins/{pin.id}/post-now").status_code == 422
    assert world.patch(pin.id, title="Another title").status_code == 422
    world.run(at=datetime.now(UTC) + 11 * MINUTE)

    posted = world.pin(pin.id)
    assert posted.status == "posted"
    assert [posted.pinterest_id] == [made.id for made in world.api.own_pins()]
    assert world.api.creates == ["create_pin"]
    assert world.sent() == []


def _shown(world: PinWorld) -> dict[str, Any]:
    pin: dict[str, Any] = world.get(f"weeks/{WEEK}")["slots"][0]["pin"]
    return pin


def _lost(world: PinWorld) -> Pin:
    """A live post that Pinterest neither answered nor lists."""
    pin = _pin(world)
    world.api.fail(LOST, on="create_pin")
    assert world.post(f"pins/{pin.id}/post-now").status_code == 422
    assert _shown(world)["ask_posted"] is None
    # The app waits 10 minutes, then looks once.
    world.run(at=datetime.now(UTC) + 11 * MINUTE)
    return pin


def test_a_live_post_the_app_can_t_find_is_the_seller_s_to_look_at(
    world: PinWorld, standard: None
) -> None:
    pin = _lost(world)

    shown = _shown(world)
    assert (shown["status"], shown["locked"]) == ("approved", True)
    assert "the app can't find it there" in shown["ask_posted"]
    # Neither the seller nor the job posts it again until the seller has looked.
    assert world.post(f"pins/{pin.id}/post-now").status_code == 422
    world.run(at=datetime.now(UTC) + 3 * HOUR)
    assert (world.api.creates, world.sent()) == (["create_pin"], [])


@pytest.mark.parametrize(
    ("posted", "status", "locked"), [(True, "posted", True), (False, "approved", False)]
)
def test_the_seller_says_whether_a_lost_post_is_on_pinterest(
    world: PinWorld, standard: None, *, posted: bool, status: str, locked: bool
) -> None:
    pin = _lost(world)

    answer = world.post(f"pins/{pin.id}/posted", {"posted": posted})

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["status"], body["locked"], body["ask_posted"]) == (status, locked, None)
    assert world.api.creates == ["create_pin"]
    assert world.post(f"pins/{pin.id}/posted", {"posted": posted}).status_code == 422


def test_of_several_pins_that_could_be_the_live_post_none_is_taken(
    world: PinWorld, standard: None
) -> None:
    pin = _pin(world)
    world.api.fail(LOST, on="create_pin", after=True)
    assert world.post(f"pins/{pin.id}/post-now").status_code == 422
    world.api.put_pin(published(pin, "101", HIKING, created_at=datetime.now(UTC)))

    world.run(at=datetime.now(UTC) + 11 * MINUTE)

    assert world.pin(pin.id).status == "approved"
    assert "more than one pin it could be" in _shown(world)["ask_posted"]
    assert "101" in [candidate["id"] for candidate in _shown(world)["candidates"]]


def test_a_pin_like_it_from_before_isn_t_taken_for_the_live_post(
    world: PinWorld, standard: None
) -> None:
    pin = _pin(world)
    before = datetime.now(UTC) - timedelta(seconds=2)
    world.api.put_pin(published(pin, "101", HIKING, created_at=before))

    _lost(world)

    assert world.pin(pin.id).pinterest_id is None
    assert "the app can't find it there" in _shown(world)["ask_posted"]


def _confirmed(world: PinWorld) -> tuple[Pin, datetime]:
    """A lost post the seller says is there. Pin 101 was like it two seconds before."""
    pin = _pin(world)
    at = datetime.now(UTC)
    before = at - timedelta(seconds=2)
    world.api.put_pin(published(pin, "101", HIKING, created_at=before))
    _lost(world)
    assert world.post(f"pins/{pin.id}/posted", {"posted": True}).status_code == 200
    return pin, at


def _next_read_back(world: PinWorld) -> None:
    """The Monday after, 9 am."""
    now = datetime.now(UTC).astimezone()
    monday = now.date() + timedelta(days=7 - now.weekday())
    world.store.put_pin(world.pin(f"{WEEK}-1").model_copy(update={"slot_at": now}))
    world.run(at=datetime.combine(monday, time(9, 5)).astimezone())


def test_a_confirmed_post_is_found_by_what_was_known_when_it_was_sent(
    world: PinWorld, standard: None
) -> None:
    pin, at = _confirmed(world)
    world.api.put_pin(published(pin, "102", HIKING, created_at=at + timedelta(seconds=10)))

    _next_read_back(world)

    assert (world.pin(pin.id).status, world.pin(pin.id).pinterest_id) == ("posted", "102")


def test_the_seller_picks_the_confirmed_post_of_several(world: PinWorld, standard: None) -> None:
    pin, at = _confirmed(world)
    for made in ("102", "103"):
        world.api.put_pin(published(pin, made, HIKING, created_at=at + timedelta(seconds=10)))

    _next_read_back(world)

    assert world.pin(pin.id).pinterest_id is None
    there = "https://www.pinterest.com/pin"
    refused = [
        {"posted": True},  # which one?
        {"posted": True, "address": f"{there}/101/"},  # it was there before
        {"posted": True, "address": "https://example.com/pin/102/"},
    ]
    answers = [world.post(f"pins/{pin.id}/posted", body) for body in refused]
    assert [answer.status_code for answer in answers] == [422] * 3
    picked = world.post(f"pins/{pin.id}/posted", {"posted": True, "address": f"{there}/103/"})
    assert picked.json()["url"] == f"{there}/103/"
    dispatch = world.pin(pin.id).dispatch
    assert dispatch is not None
    assert (dispatch.chosen, dispatch.candidates) == ("103", ())
    assert picked.json()["ask_posted"] is None


def test_the_seller_pastes_the_address_of_a_lost_post(world: PinWorld, standard: None) -> None:
    pin = _lost(world)
    address = "https://no.pinterest.com/pin/102/?utm_source=share"

    answer = world.post(f"pins/{pin.id}/posted", {"posted": True, "address": address})

    assert (answer.json()["status"], answer.json()["pinterest_id"]) == ("posted", "102")


@pytest.mark.parametrize("listed", [True, False], ids=["both listed", "only the older one"])
def test_a_pasted_address_is_never_swapped_for_a_pin_like_it(
    world: PinWorld, standard: None, *, listed: bool
) -> None:
    """101 was there before the post, and 102 is the seller's word."""
    pin = _pin(world)
    before = datetime.now(UTC) - timedelta(seconds=2)
    world.api.put_pin(published(pin, "101", HIKING, created_at=before))
    _lost(world)
    pasted = {"posted": True, "address": "https://www.pinterest.com/pin/102/"}
    assert world.post(f"pins/{pin.id}/posted", pasted).status_code == 200
    if listed:
        world.api.put_pin(published(pin, "102", HIKING, created_at=datetime.now(UTC)))

    # The wait after the lost answer is over.
    auth_state.update(world.workspace, Environment.PRODUCTION, lambda _held: {"paused_until": None})
    world.live.refresh()
    world.run(STATS_JOB)

    kept = world.pin(pin.id)
    assert (kept.pinterest_id, kept.id_verified) == ("102", listed)
    assert _shown(world)["ask_posted"] is None


def test_a_picked_pin_that_is_the_sandbox_s_is_looked_for_again(
    world: PinWorld, standard: None
) -> None:
    pin = _lost(world)
    copy = {"posted": True, "address": "https://www.pinterest.com/pin/901/"}
    assert world.post(f"pins/{pin.id}/posted", copy).status_code == 200
    record_sandbox(world.workspace, pins=["901"])

    world.run(at=datetime.now(UTC) + 12 * MINUTE)

    freed = world.pin(pin.id)
    assert (freed.status, freed.pinterest_id) == ("scheduled", None)
    assert freed.dispatch is not None
    assert freed.dispatch.chosen is None


def test_a_disconnect_leaves_a_lost_post_to_the_seller(world: PinWorld, standard: None) -> None:
    pin = _pin(world)
    world.api.fail(LOST, on="create_pin", after=True)
    assert world.post(f"pins/{pin.id}/post-now").status_code == 422

    disconnect_workspace(world.workspace, now=T0)

    assert _shown(world)["ask_posted"] is not None
    assert world.post(f"pins/{pin.id}/posted", {"posted": True}).json()["status"] == "posted"


def test_a_live_post_waits_when_its_board_may_be_the_sandbox_s(
    world: PinWorld, standard: None
) -> None:
    pin = _pin(world, board="Trail Shirts", new_board=True)
    world.sandbox.put_board(ApiBoard(id="sb-1", name="Trail Shirts"))
    connections.pinterest_tokens_file(world.workspace.root, Environment.SANDBOX).unlink()

    answer = world.post(f"pins/{pin.id}/post-now")

    assert answer.status_code == 422
    assert "Trail Shirts is yours or the sandbox's" in answer.json()["detail"]
    assert world.api.creates == []
    assert _shown(world)["locked"] is False


def test_a_live_post_never_makes_a_board_named_for_the_sandbox(
    world: PinWorld, standard: None
) -> None:
    pin = _pin(world, board="Sandbox · Trail Shirts", new_board=True)

    answer = world.post(f"pins/{pin.id}/post-now")

    assert answer.status_code == 422
    assert "are for the app's test boards" in answer.json()["detail"]
    assert world.api.creates == []


def test_a_pin_posted_now_counts_from_when_it_went_up(world: PinWorld, standard: None) -> None:
    pin = _pin(world)

    world.post(f"pins/{pin.id}/post-now")

    posted = world.pin(pin.id)
    assert posted.published_at is not None
    assert abs(posted.published_at - datetime.now(UTC)) < HOUR
    assert (posted.slot_at, posted.went_up_at) == (pin.slot_at, posted.published_at)


def test_a_live_post_never_uses_a_sandbox_board(world: PinWorld, standard: None) -> None:
    """Even when its id was saved as the account's own."""
    world.sandbox.put_board(ApiBoard(id="sb-1", name="Hiking Shirts"))
    saved_by_an_earlier_version(world.workspace, Board(name="Hiking Shirts", id="sb-1"))
    pin = _pin(world)

    assert world.post(f"pins/{pin.id}/post-now").status_code == 200

    [sent] = world.api.sent.values()
    assert sent.board_id == HIKING


def test_connection_reports_standard_when_the_flag_is_on(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert world.get("connection")["access"] == "trial"
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    assert world.get("connection")["access"] == "standard"
