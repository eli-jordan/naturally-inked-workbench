"""Shadow posting (D5, ADR-0082; technical design, *Shadow posting*, *Making a pin*): for the days
``pinterest.yaml`` gives, the ``pinterest_turns`` job makes each uploaded pin in Pinterest's
sandbox too, at its slot time, and nothing the app shows or counts of the real pins moves
(:class:`~tests.support.pinterest.PinWorld`)."""

from __future__ import annotations

import base64
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.application.pinterest import live_stats, sandbox
from etsy_listings.core.application.pinterest.connection import disconnect_workspace
from etsy_listings.core.application.pinterest.live_stats import LiveStats
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    ApiPin,
    Environment,
    NewBoard,
    PinterestAuthError,
    PinterestError,
    PinterestRateLimitedError,
    PinterestUnreachableError,
)
from etsy_listings.core.pinterest.model import Board, Pin, PinWeek, Readback, SandboxTest

from tests.support.builders import edit_listing
from tests.support.pinterest import (
    WEEK,
    PinWorld,
    evening,
    make_pin,
    pin_world,
    published,
    sandbox_test,
)
from tests.support.pinterest_stats import day, hold, sign_in
from tests.support.t3 import THREAD

T0 = evening(WEEK).astimezone(UTC)
SECOND, MINUTE, HOUR = timedelta(seconds=1), timedelta(minutes=1), timedelta(hours=1)
LINK = "https://naturallyinkedstudio.etsy.com/listing/4630158848"
HIKING, TRAIL = "b-1", "b-2"
TRAILS = {"board": "Trail Shirts", "new_board": True}
JPEG = b"\xff\xd8 a made-up picture"


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """Signed in to both, shadow posting from the week's Monday, the account's one board known."""
    edit_listing(workspace_root, etsy={"title": "Vintage Hiking Tee"})
    world = pin_world(workspace_root, monkeypatch)
    for environment in Environment:
        sign_in(world.workspace, environment)
    _shadow(world, WEEK)
    world.api.put_board(ApiBoard(id=HIKING, name="Hiking Shirts"))
    world.store.put_board(Board(name="Hiking Shirts", id=HIKING))
    done = Readback(on=WEEK, sent_at=T0, done_at=T0)
    slots = (T0, T0 + 8 * HOUR)
    values = {"status": "running", "thread_id": THREAD, "created_at": T0, "slots": slots}
    world.store.put_week(PinWeek(id=WEEK, readback=done, **values))
    return world


def _shadow(world: PinWorld, start: date | None) -> None:
    value = "null" if start is None else start.isoformat()
    text = f"api:\n  sandbox_shadow:\n    start: {value}\n"
    (world.workspace.root / "pinterest.yaml").write_bytes(text.encode())


def _pin(world: PinWorld, n: int = 1, **changes: Any) -> Pin:
    file = f".state/pinterest/{WEEK}/media/{WEEK}-{n}.jpg"
    path = world.workspace.root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(JPEG)
    media = {"file": file, "render": "done"}
    given = {"slot_at": T0, "status": "scheduled", "link": LINK, "media": media}
    pin = make_pin(n, **(given | changes))
    world.store.put_pin(pin)
    return pin


def _tests(world: PinWorld, pin: Pin) -> list[SandboxTest]:
    return world.store.sandbox_tests(pin.id)


def _test(world: PinWorld, pin: Pin) -> SandboxTest:
    [test] = _tests(world, pin)
    return test


# When, and which pins


def test_a_pin_is_made_in_the_sandbox_once_at_its_time(world: PinWorld) -> None:
    pin = _pin(world)

    world.run(at=T0 - SECOND)
    assert (_tests(world, pin), world.sandbox.calls) == ([], [])
    for later in (timedelta(), MINUTE, 30 * MINUTE):
        world.run(at=T0 + later)

    test = _test(world, pin)
    assert (test.id, test.kind, test.status, test.created_at) == (
        f"{pin.id}-1",
        "shadow",
        "made",
        T0,
    )
    assert world.sandbox.calls == ["create_board", "create_pin"]
    assert test.sandbox_pin_id is not None
    sent = world.sandbox.sent[test.sandbox_pin_id]
    assert (sent.title, sent.link) == (pin.title, LINK)
    assert sent.alt_text == "Plain mockup of the Vintage Hiking Tee"
    assert base64.b64decode(sent.media_source.data) == JPEG
    # What went, without its picture.
    assert test.sent == sent.model_dump(exclude={"media_source"})
    assert world.pin(pin.id).status == "scheduled"
    assert not {"create_board", "create_pin"} & set(world.api.calls)


@pytest.mark.parametrize("status", ["pending", "approved", "skipped", "dropped"])
def test_a_pin_that_wasn_t_uploaded_isn_t_made(world: PinWorld, status: str) -> None:
    _pin(world, status=status)

    world.run(at=T0)

    assert world.sandbox.calls == []


def test_a_time_an_hour_gone_is_left(world: PinWorld) -> None:
    pin = _pin(world)

    world.run(at=T0 + HOUR)
    assert _tests(world, pin) == []

    world.run(at=T0 + HOUR - SECOND)
    assert _test(world, pin).status == "made"


@pytest.mark.parametrize(
    ("start", "made"),
    [
        (WEEK + timedelta(days=1), False),
        (WEEK, True),
        (WEEK - timedelta(days=13), True),
        (WEEK - timedelta(days=14), False),
        (None, False),
    ],
    ids=["before", "first day", "last day", "after", "off"],
)
def test_only_pins_of_the_window_s_days_are_made(
    world: PinWorld, start: date | None, *, made: bool
) -> None:
    _shadow(world, start)
    pin = _pin(world)

    world.run(at=T0)

    assert bool(_tests(world, pin)) is made


# Boards


def test_a_new_board_is_made_in_the_sandbox_once_and_used_again(world: PinWorld) -> None:
    pins = [_pin(world, 1, **TRAILS), _pin(world, 2, **TRAILS)]
    later = _pin(world, 3, slot_at=T0 + 8 * HOUR, **TRAILS)

    world.run(at=T0)
    world.run(at=T0 + 8 * HOUR)

    assert [_test(world, pin).status for pin in (*pins, later)] == ["made"] * 3
    assert world.sandbox.calls.count("create_board") == 1
    [board] = world.sandbox.boards()
    assert (board.name, board.id) == ("Trail Shirts", world.store.sandbox_board("Trail Shirts"))
    assert {sent.board_id for sent in world.sandbox.sent.values()} == {board.id}


def test_a_board_is_on_record_even_when_its_pin_is_refused(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account's own list may have the board from now on."""
    pin = _pin(world, **TRAILS)
    made = world.sandbox.create_board

    def then_refuse(board: NewBoard) -> ApiBoard:
        answer = made(board)
        world.sandbox.fail(PinterestError("Pinterest refused it: title", status=400))
        return answer

    monkeypatch.setattr(world.sandbox, "create_board", then_refuse)

    world.run(at=T0)

    assert _test(world, pin).status == "failed"
    assert world.store.sandbox_board_ids() == {b.id for b in world.sandbox.boards()} != set()


# What isn't made


def test_a_slideshow_is_skipped(world: PinWorld) -> None:
    pin = _pin(world, pattern="video")

    world.run(at=T0)
    world.run(at=T0 + MINUTE)

    test = _test(world, pin)
    assert (test.status, test.error) == ("skipped", "Videos can't go in the sandbox")
    assert world.sandbox.calls == []


def test_a_refusal_is_kept_and_not_tried_again(world: PinWorld) -> None:
    refused, other = _pin(world, 1), _pin(world, 2)
    world.sandbox.fail(PinterestError("Pinterest refused it: board name too long", status=400))

    world.run(at=T0)
    world.run(at=T0 + MINUTE)

    test = _test(world, refused)
    assert (test.status, test.sandbox_pin_id) == ("failed", None)
    assert test.error == "Pinterest refused it: board name too long"
    assert _test(world, other).status == "made"


def test_a_pin_whose_picture_is_gone_fails(world: PinWorld) -> None:
    pin = _pin(world, media={"file": ".state/pinterest/gone.jpg", "render": "done"})

    world.run(at=T0)

    assert (_test(world, pin).status, _test(world, pin).error) == (
        "failed",
        "the pin's picture isn't on this PC",
    )
    assert world.sandbox.calls == []


def test_a_pin_waits_while_the_sandbox_needs_a_sign_in(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.fail(PinterestAuthError(Environment.SANDBOX, "Expired"))

    world.run(at=T0)  # refused, and recorded
    world.run(at=T0 + MINUTE)
    assert (_tests(world, pin), world.sandbox.calls) == ([], ["create_board"])

    world.post("connection/refresh")
    world.run(at=T0 + 2 * MINUTE)
    assert _test(world, pin).status == "made"


PASSING = [
    PinterestRateLimitedError("Pinterest is limiting the app's calls", status=429),
    PinterestError("Pinterest is down", status=503),
    PinterestUnreachableError("The app couldn't reach Pinterest: timed out"),
]
"""What a later try may get past."""


@pytest.mark.parametrize("error", PASSING, ids=["429", "5xx", "timeout"])
def test_a_passing_failure_is_tried_again_within_the_hour(
    world: PinWorld, error: PinterestError
) -> None:
    pin = _pin(world, **TRAILS)
    world.sandbox.fail(error, times=2)

    world.run(at=T0)
    world.run(at=T0 + MINUTE)
    assert _tests(world, pin) == []
    world.run(at=T0 + 59 * MINUTE)

    assert (_test(world, pin).status, _test(world, pin).error) == ("made", None)
    world.run(at=T0 + HOUR)
    assert _test(world, pin).status == "made"


@pytest.mark.parametrize("error", PASSING, ids=["429", "5xx", "timeout"])
def test_a_pin_still_failing_when_its_hour_is_over_has_failed(
    world: PinWorld, error: PinterestError
) -> None:
    pin = _pin(world)
    world.sandbox.fail(error, times=2)
    world.run(at=T0)
    world.run(at=T0 + 59 * MINUTE)
    assert _tests(world, pin) == []

    for later in (HOUR, HOUR + MINUTE):
        world.run(at=T0 + later)

    test = _test(world, pin)
    assert (test.status, test.error, test.created_at) == ("failed", str(error), T0 + HOUR)
    assert world.sandbox.calls == ["create_board"] * 2


def test_an_answer_that_can_t_be_read_is_not_tried_again(world: PinWorld) -> None:
    """Pinterest may have made the pin."""
    pin = _pin(world)
    world.sandbox.fail(PinterestError("Pinterest sent an answer the app couldn't read"))

    world.run(at=T0)

    assert _test(world, pin).status == "failed"


def test_production_is_never_asked_to_make_a_test_copy(world: PinWorld) -> None:
    pin = _pin(world)

    with pytest.raises(ValueError, match="sandbox only"):
        sandbox.make_pin(world.workspace, world.api, pin, "post_now", now=T0)

    assert (world.api.calls, _tests(world, pin)) == ([], [])


# Signing out and in again


def test_a_new_sign_in_uses_the_sandbox_s_boards_again(world: PinWorld) -> None:
    before = _pin(world, 1, **TRAILS)
    after = _pin(world, 2, slot_at=T0 + 8 * HOUR, **TRAILS)
    world.run(at=T0)

    disconnect_workspace(world.workspace)
    for environment in Environment:
        sign_in(world.workspace, environment)
    # Within the first pin's hour, whose copy is still at Pinterest.
    world.run(at=T0 + MINUTE)
    assert world.sandbox.calls == ["create_board", "create_pin"]
    world.run(at=T0 + 8 * HOUR)

    assert world.sandbox.calls == ["create_board", "create_pin", "create_pin"]
    assert (_tests(world, before), _test(world, after).status) == ([], "made")


def test_a_pin_shows_nothing_of_a_copy_from_before_a_disconnect(world: PinWorld) -> None:
    _shadow(world, datetime.now(UTC).date() - timedelta(days=1))
    pin = _pin(world)
    for n, kind in enumerate(("shadow", "post_now"), start=1):
        made = sandbox_test(n, pin=pin.id, kind=kind, sandbox_pin_id=f"90{n}")
        world.store.put_sandbox_test(made)
    assert _shown(world) is not None

    disconnect_workspace(world.workspace)
    assert _shown(world) is None

    sandbox.make_pin(world.workspace, world.sandbox, pin, "post_now", now=T0)
    assert _shown(world)["status"] == "made"


# What it leaves alone


def test_nothing_of_the_real_pins_changes(world: PinWorld) -> None:
    pin = _pin(world, status="posted", pinterest_id="101")
    posted = _pin(world, 2, status="posted", pinterest_id="102", slot_at=T0 + 8 * HOUR)
    # A slot still to come keeps the week on the page.
    slots = (*world.week.slots, T0 + 72 * HOUR)
    world.store.put_week(world.week.model_copy(update={"slots": slots}))
    today = datetime.now(UTC).date()
    hold(world.workspace, world.live, {"101": [day(today, 1)], "102": [day(today, 4)]})

    def shown() -> tuple[Any, Any, list[Pin]]:
        [week] = world.get("weeks")
        for slot in week["slots"][:2]:
            slot["pin"].pop("sandbox")
        stats = world.get("stats", **{"from": today.isoformat(), "to": today.isoformat()})
        return week, stats, [world.pin(pin.id), world.pin(posted.id)]

    before = shown()
    world.sandbox.fail(PinterestError("Refused", status=400))
    for slot in (T0, T0 + 8 * HOUR):
        world.run(at=slot)

    assert [_test(world, each).status for each in (pin, posted)] == ["failed", "made"]
    assert shown() == before


def test_a_shadow_pin_in_the_account_s_own_list_is_never_taken_for_the_real_one(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One account serving both lists, as Pinterest's does (D4, D5)."""
    found, lost = _pin(world, 1, **TRAILS), _pin(world, 2, slot_at=T0 + 8 * HOUR, **TRAILS)

    world.run(at=T0)
    copy = _test(world, found).sandbox_pin_id
    assert copy in {pin.id for pin in world.api.pins()}
    world.run(at=T0 + 20 * SECOND)
    assert (world.pin(found.id).status, world.pin(found.id).pinterest_id) == ("scheduled", None)

    # The CSV's own board and pin arrive.
    world.api.put_board(ApiBoard(id=TRAIL, name="Trail Shirts"))
    world.api.put_pin(published(found, "101", TRAIL))
    world.run(at=T0 + MINUTE)
    assert (world.pin(found.id).status, world.pin(found.id).pinterest_id) == ("posted", "101")

    for later in (timedelta(), 20 * SECOND, MINUTE):
        world.run(at=T0 + 8 * HOUR + later)
    assert _test(world, lost).status == "made"
    monday = datetime.combine(WEEK + timedelta(weeks=1), time(9)).astimezone()
    world.run(at=monday)
    assert world.week.readback is not None
    assert world.week.readback.on == monday.date()
    assert (world.pin(lost.id).status, world.pin(lost.id).pinterest_id) == ("scheduled", None)
    assert {board.id for board in world.store.boards()} == {HIKING, TRAIL}

    monkeypatch.setattr(live_stats, "CALL_GAP_SECONDS", 0)
    services = world.client.app.state.services  # type: ignore[attr-defined]  # -- TestClient types app as ASGIApp
    live = LiveStats(world.workspace, services.pinterest_connection, now=lambda: monday)
    live.read_if_due()
    read = live.numbers()
    assert read is not None
    assert set(read.pins) == {"101"}


def test_a_copy_made_while_the_account_is_listed_isn_t_taken_for_the_real_one(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = _pin(world)

    def listed(*, since: datetime | None = None) -> list[ApiPin]:
        world.store.put_sandbox_board("Hiking Shirts", "sb-1", now=T0)
        world.sandbox.put_board(ApiBoard(id="sb-1", name="Hiking Shirts"))
        return [published(pin, "901", "sb-1")]

    monkeypatch.setattr(world.api, "pins", listed)
    world.post(f"pins/{pin.id}/check")

    assert (world.pin(pin.id).status, world.pin(pin.id).pinterest_id) == ("scheduled", None)


# What the page is told


def _shown(world: PinWorld) -> Any:
    [week] = world.get("weeks")
    return week["slots"][0]["pin"]["sandbox"]


def test_a_pin_shows_its_latest_copy_while_the_window_is_open(world: PinWorld) -> None:
    today = datetime.now(UTC).date()
    _shadow(world, today - timedelta(days=1))
    pin = _pin(world)
    assert _shown(world) is None

    at = T0 + MINUTE
    world.store.put_sandbox_test(sandbox_test(1, pin=pin.id, created_at=T0))
    world.store.put_sandbox_test(
        sandbox_test(2, pin=pin.id, created_at=at, status="failed", error="No")
    )

    shown = _shown(world)
    assert (shown["status"], shown["error"]) == ("failed", "No")
    assert datetime.fromisoformat(shown["at"]) == at


@pytest.mark.parametrize(("kind", "shown"), [("shadow", False), ("post_now", True)])
def test_after_the_window_only_a_pin_the_seller_tested_shows_it(
    world: PinWorld, kind: str, *, shown: bool
) -> None:
    _shadow(world, date(2026, 1, 5))
    pin = _pin(world)
    world.store.put_sandbox_test(sandbox_test(1, pin=pin.id, kind=kind))

    assert (_shown(world) is not None) is shown


def test_a_pin_s_ai_labels_are_the_ones_pinterest_is_sent(world: PinWorld) -> None:
    _pin(world, pattern="model")

    [week] = world.get("weeks")

    assert week["slots"][0]["pin"]["ai_labels"] == ["AI_MODIFIED", "SYNTHETIC_PERFORMER"]


def test_the_connection_says_until_when_pins_are_shadowed(world: PinWorld) -> None:
    today = datetime.now(UTC).date()

    _shadow(world, today)
    until = world.get("connection")["sandbox_shadow_until"]
    _shadow(world, today - timedelta(days=30))
    after = world.get("connection")["sandbox_shadow_until"]

    assert (until, after) == ((today + timedelta(days=13)).isoformat(), None)


def test_a_pinterest_yaml_that_can_t_be_read_hides_no_pin(world: PinWorld) -> None:
    pin = _pin(world)
    world.store.put_sandbox_test(sandbox_test(1, pin=pin.id))
    (world.workspace.root / "pinterest.yaml").write_bytes(b"api: [\n")

    assert _shown(world) is None
    assert world.get("connection")["sandbox_shadow_until"] is None
