"""The publish check, Check again and Monday's read-back (D4, ADR-0082; technical design, *The
publish check and Monday's read-back*): the ``pinterest_turns`` job looks for each scheduled pin
in the account's pin list from its slot time, with no turn to the agent, and never takes a pin the
app made in the sandbox for a real one (:class:`~tests.support.pinterest.PinWorld`)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core import connections
from etsy_listings.core.application.pinterest import jobs
from etsy_listings.core.application.pinterest.connection import disconnect_workspace
from etsy_listings.core.application.pinterest.jobs import STATS_JOB
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    ApiPin,
    Environment,
    PinterestAuthError,
    PinterestError,
    PinterestRateLimitedError,
)
from etsy_listings.core.config.pinterest import Shares
from etsy_listings.core.pinterest.adjust import read_auto
from etsy_listings.core.pinterest.ledger import Claim, PostingLedger
from etsy_listings.core.pinterest.model import Board, Pin, PinWeek, Readback, ShortlistReasons
from etsy_listings.core.workspace.sqlite import state_db

from tests.support.pinterest import (
    WEEK,
    PinWorld,
    evening,
    make_pin,
    pin_world,
    published,
    record_sandbox,
    sandbox_test,
)
from tests.support.pinterest_stats import day, hold, sign_in
from tests.support.t3 import THREAD

T0 = evening(WEEK).astimezone(UTC)
"""The first pin's slot, long past on the wall clock, which Check again's route runs at."""
SECOND, MINUTE, HOUR = timedelta(seconds=1), timedelta(minutes=1), timedelta(hours=1)
DAY = timedelta(days=1)
CHECKS = [20 * SECOND, MINUTE, 10 * MINUTE, 30 * MINUTE, HOUR, 2 * HOUR]
LINK = "https://naturallyinkedstudio.etsy.com/listing/4630158848"
HIKING, TRAIL, SANDBOX_BOARD = "b-1", "b-2", "sb-1"
DIDNT_POST = "Didn't post: not on Pinterest 2 hours after its time"
LAST_WEEK = date(2026, 12, 21)
MONDAY_9AM = datetime.combine(WEEK, time(9)).astimezone()


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """Signed in to both, with the account's one board known to be its own."""
    world = pin_world(workspace_root, monkeypatch)
    sign_in(world.workspace)
    sign_in(world.workspace, Environment.SANDBOX)
    world.api.put_board(ApiBoard(id=HIKING, name="Hiking Shirts"))
    world.store.put_board(Board(name="Hiking Shirts", id=HIKING))
    world.store.put_own_boards({HIKING: "Hiking Shirts"}, now=T0)
    done = Readback(on=WEEK, sent_at=T0, done_at=T0)
    _week(world, WEEK, (T0, T0 + 8 * HOUR), readback=done)
    return world


def _week(world: PinWorld, monday: date, slots: tuple[datetime, ...] = (), **given: Any) -> None:
    values = {"status": "running", "thread_id": THREAD, "created_at": T0, "slots": slots, **given}
    world.store.put_week(PinWeek(id=monday, **values))


def _pin(world: PinWorld, n: int = 1, *, week: date = WEEK, **changes: Any) -> Pin:
    given = {"slot_at": T0, "status": "scheduled", "link": LINK}
    pin = make_pin(n, week=week, **(given | changes))
    world.store.put_pin(pin)
    return pin


def _reads(world: PinWorld) -> int:
    return world.api.calls.count("pins")


def _run_out(world: PinWorld) -> None:
    for after in CHECKS:
        world.run(at=T0 + after)


def _is_posted(pin: Pin, pinterest_id: str) -> bool:
    url = f"https://www.pinterest.com/pin/{pinterest_id}/"
    return (pin.status, pin.pinterest_id, pin.url, pin.error) == (
        "posted",
        pinterest_id,
        url,
        None,
    )


# The publish check


def test_a_pin_is_looked_for_at_each_check_time_and_not_between(world: PinWorld) -> None:
    pin = _pin(world)

    world.run(at=T0 + 19 * SECOND)
    assert _reads(world) == 0
    for n, after in enumerate(CHECKS, start=1):
        world.run(at=T0 + after)
        world.run(at=T0 + after + 10 * SECOND)
        assert _reads(world) == n
        assert world.pin(pin.id).checks == n
        assert world.pin(pin.id).status == "scheduled"
    world.run(at=T0 + 3 * HOUR)

    assert _reads(world) == len(CHECKS)
    assert world.sent() == []


def test_a_pin_found_is_posted_with_its_id_and_address(world: PinWorld) -> None:
    pin = _pin(world)
    # Pinterest's own spacing and case don't hide it.
    world.api.put_pin(published(pin, "101", HIKING, title="hiking  shirt 1"))

    world.run(at=T0 + 20 * SECOND)

    assert _is_posted(world.pin(pin.id), "101")
    assert (world.sent(), world.pushes) == ([], [])
    # Known boards need no reading.
    assert world.api.calls == ["pins"]


def test_one_reading_serves_every_pin_due(world: PinWorld) -> None:
    due = [_pin(world, 1), _pin(world, 2)]
    for n, pin in enumerate(due, start=101):
        world.api.put_pin(published(pin, str(n), HIKING))

    world.run(at=T0 + MINUTE)

    assert [world.pin(pin.id).pinterest_id for pin in due] == ["101", "102"]
    assert _reads(world) == 1


def test_the_reading_goes_back_a_day_before_the_oldest_pin_due(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[datetime | None] = []

    def pins(*, since: datetime | None = None) -> list[ApiPin]:
        asked.append(since)
        return []

    monkeypatch.setattr(world.api, "pins", pins)
    _pin(world, 1)
    _pin(world, 2, slot_at=T0 - 5 * HOUR)

    world.run(at=T0 + MINUTE)

    assert asked == [T0 - 29 * HOUR]


@pytest.mark.parametrize(
    "other",
    [
        {"title": "Hiking Shirt 2"},
        {"link": f"{LINK}0"},
        {"created_at": T0 - HOUR - MINUTE},
        {"created_at": T0 + 24 * HOUR + MINUTE},
        {"created_at": None},
    ],
    ids=["title", "link", "too early", "too late", "undated"],
)
def test_another_pin_is_not_taken_for_it(world: PinWorld, other: dict[str, Any]) -> None:
    pin = _pin(world)
    world.api.put_pin(published(pin, "101", HIKING, **other))

    world.run(at=T0 + MINUTE)

    assert world.pin(pin.id).status == "scheduled"
    assert world.pin(pin.id).pinterest_id is None


def test_a_pin_on_another_board_is_not_taken_for_it(world: PinWorld) -> None:
    pin = _pin(world)
    world.api.put_board(ApiBoard(id=TRAIL, name="Trail Shirts"))
    world.api.put_pin(published(pin, "101", TRAIL))

    world.run(at=T0 + MINUTE)

    assert world.pin(pin.id).status == "scheduled"
    assert [board.name for board in world.store.boards()] == ["Hiking Shirts"]


def test_a_pin_recorded_on_another_is_not_taken_twice(world: PinWorld) -> None:
    _pin(world, 2, status="posted", pinterest_id="101", slot_at=T0 - 5 * HOUR)
    pin = _pin(world)
    world.api.put_pin(published(pin, "101", HIKING))

    world.run(at=T0 + MINUTE)

    assert world.pin(pin.id).status == "scheduled"


def test_of_two_alike_each_takes_the_one_made_nearest_its_time(world: PinWorld) -> None:
    alike = {"title": "Hiking Shirt"}
    early, late = _pin(world, 1, slot_at=T0 - 5 * HOUR, **alike), _pin(world, 2, **alike)
    world.api.put_pin(published(late, "102", HIKING))

    world.run(at=T0 + MINUTE)
    assert [world.pin(p.id).status for p in (early, late)] == ["scheduled", "posted"]

    world.api.put_pin(published(early, "101", HIKING))
    world.run(at=T0 + 2 * MINUTE)
    assert _is_posted(world.pin(early.id), "101")
    assert _is_posted(world.pin(late.id), "102")


def test_a_board_the_csv_made_is_recorded_and_no_longer_proposed(world: PinWorld) -> None:
    proposed = {"board": "Trail Shirts", "new_board": True}
    pin = _pin(world, **proposed)
    waiting = _pin(world, 2, status="pending", slot_at=T0 + 8 * HOUR, **proposed)
    world.api.put_board(ApiBoard(id=TRAIL, name="Trail Shirts"))
    world.api.put_pin(published(pin, "101", TRAIL))

    world.run(at=T0 + MINUTE)

    assert _is_posted(world.pin(pin.id), "101")
    assert {board.name: board.id for board in world.store.boards()} == {
        "Hiking Shirts": HIKING,
        "Trail Shirts": TRAIL,
    }
    assert [world.pin(p.id).new_board for p in (pin, waiting)] == [False, False]


def test_a_pin_missing_at_the_last_check_needs_the_seller(world: PinWorld) -> None:
    pin = _pin(world)

    _run_out(world)
    world.run(at=T0 + 3 * HOUR)

    missed = world.pin(pin.id)
    assert (missed.status, missed.error) == ("scheduled", DIDNT_POST)
    [push] = world.pushes
    assert (push.title, push.path) == ("Didn't post", f"/pinterest/pin/{pin.id}")
    assert push.body == "Hiking Shirt 1: not on Pinterest 2 hours after its time"
    [week] = world.get("weeks")
    assert week["didnt_post"] == 1
    assert world.sent() == []


def test_the_same_words_pinned_weeks_later_are_the_seller_s_to_look_at(world: PinWorld) -> None:
    pin = _pin(world, checks=6, error=DIDNT_POST)
    world.api.put_pin(published(pin, "101", HIKING, created_at=T0 + timedelta(days=39)))

    answer = world.post(f"pins/{pin.id}/check").json()

    assert (answer["status"], answer["pinterest_id"]) == ("scheduled", None)
    assert "a similar pin went up on Feb 5" in answer["posting"]["why"]
    [week] = world.get("weeks")
    assert (answer["error"], week["didnt_post"], week["uncertain"]) == (None, 0, 1)


def test_a_similar_pin_that_went_up_late_is_pushed_once_as_one_to_check(world: PinWorld) -> None:
    pin = _pin(world)
    world.api.put_pin(published(pin, "101", HIKING, created_at=T0 + 25 * HOUR))

    for hours in (26, 27, 28, 29, 30, 31, 32, 33):
        world.run(at=T0 + hours * HOUR)

    [push] = world.pushes
    assert push.title == "Check a Pinterest pin"
    assert "a similar pin went up on Dec 29" in push.body


def test_a_week_stays_on_show_while_a_pin_may_still_turn_up(world: PinWorld) -> None:
    _week(world, WEEK, (T0,))
    _pin(world)

    for days, status in ((0, "running"), (6, "running"), (7, "done")):
        world.run(at=T0 + timedelta(days=days))
        assert world.week.status == status


def test_a_week_is_done_once_its_last_pin_is_found(world: PinWorld) -> None:
    _week(world, WEEK, (T0,))
    world.api.put_pin(published(_pin(world), "101", HIKING))

    world.run(at=T0 + MINUTE)
    world.run(at=T0 + 2 * MINUTE)

    assert world.week.status == "done"


# Checks that can't be made


def test_a_check_skipped_while_pinterest_needs_the_seller_is_made_later(world: PinWorld) -> None:
    pin = _pin(world)
    world.api.fail(PinterestAuthError(Environment.PRODUCTION, "Expired"))

    world.run(at=T0 + MINUTE)  # refused, and recorded
    world.run(at=T0 + 3 * HOUR)
    assert (world.pin(pin.id).checks, world.pin(pin.id).error, _reads(world)) == (0, None, 1)

    sign_in(world.workspace)
    world.api.put_pin(published(pin, "101", HIKING))
    world.run(at=T0 + 4 * HOUR)

    assert _is_posted(world.pin(pin.id), "101")


@pytest.mark.parametrize(
    "failure",
    [
        PinterestError("Pinterest is down", status=503),
        PinterestRateLimitedError("Pinterest is limiting the app's calls", status=429),
    ],
    ids=["down", "rate limit"],
)
def test_a_check_pinterest_fails_to_answer_waits_10_minutes(
    world: PinWorld, failure: PinterestError
) -> None:
    pin = _pin(world)
    world.api.fail(failure)

    world.run(at=T0 + MINUTE)
    for minutes in (2, 10):
        world.run(at=T0 + minutes * MINUTE)
    assert (_reads(world), world.pin(pin.id).checks) == (1, 0)
    world.run(at=T0 + 11 * MINUTE)

    assert (_reads(world), world.pin(pin.id).checks) == (2, 1)


def test_a_failed_check_again_holds_the_publish_checks(world: PinWorld) -> None:
    now = datetime.now(UTC)
    pin = _pin(world, slot_at=now - 5 * MINUTE)
    world.api.fail(PinterestError("Pinterest is down", status=503))

    assert world.post(f"pins/{pin.id}/check").status_code == 422
    world.run(at=now + MINUTE)
    assert (_reads(world), world.pin(pin.id).checks) == (1, 0)
    world.run(at=now + 11 * MINUTE)

    assert (_reads(world), world.pin(pin.id).checks) == (2, 1)


def test_check_again_waits_as_long_as_pinterest_asked_and_says_until_when(world: PinWorld) -> None:
    now = datetime.now(UTC)
    pin = _pin(world, slot_at=now - 5 * MINUTE)
    until = now + 26 * HOUR
    world.api.rate_limit(retry_at=until)
    assert world.post(f"pins/{pin.id}/check").status_code == 422

    again = world.post(f"pins/{pin.id}/check")

    shown = until.astimezone()
    assert again.status_code == 422
    assert f"until {shown:%b} {shown.day}, " in again.json()["detail"]
    paused = world.get("connection")["production"]["paused_until"]
    assert datetime.fromisoformat(paused) == until
    # A new server reads the same pause, and the timed checks keep to it too.
    world.run(at=now + 25 * HOUR)
    assert _reads(world) == 1
    world.run(at=until)
    assert _reads(world) == 2


@pytest.mark.parametrize("again", [False, True], ids=["signed out", "signed in again"])
def test_a_check_under_way_at_a_disconnect_saves_nothing(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch, *, again: bool
) -> None:
    pin = _pin(world)
    world.api.put_pin(published(pin, "101", HIKING))
    listed = world.api.pins

    def disconnected_meanwhile(*, since: datetime | None = None) -> list[ApiPin]:
        found = listed(since=since)
        disconnect_workspace(world.workspace, now=T0)
        if again:
            sign_in(world.workspace)
        return found

    monkeypatch.setattr(world.api, "pins", disconnected_meanwhile)
    world.run(at=T0 + MINUTE)

    after = world.pin(pin.id)
    assert (after.status, after.pinterest_id, after.url, after.checks) == (
        "scheduled",
        None,
        None,
        0,
    )
    assert world.get("connection")["production"]["state"] == ("working" if again else "missing")
    assert world.pushes == []


# Check again


def test_check_again_posts_a_late_pin(world: PinWorld) -> None:
    pin = _pin(world, checks=6, error=DIDNT_POST)
    world.api.put_pin(published(pin, "101", HIKING, created_at=T0 + 2.5 * HOUR))

    answer = world.post(f"pins/{pin.id}/check")

    assert (answer.status_code, answer.json()["status"]) == (200, "posted")
    assert _is_posted(world.pin(pin.id), "101")
    assert world.get("weeks")[0]["didnt_post"] == 0


def test_check_again_keeps_the_reason_and_says_when_it_looked(world: PinWorld) -> None:
    pin = _pin(world, checks=6, error=DIDNT_POST)

    answer = world.post(f"pins/{pin.id}/check").json()

    assert (answer["status"], answer["error"]) == ("scheduled", DIDNT_POST)
    looked = datetime.fromisoformat(answer["checked_again_at"])
    assert timedelta() <= datetime.now(UTC) - looked < MINUTE
    assert world.pushes == []


def test_check_again_is_refused_when_it_can_t_look(world: PinWorld) -> None:
    waiting = _pin(world, 1, slot_at=datetime.now(UTC) + 24 * HOUR)
    posted = _pin(world, 2, status="posted")
    missed = _pin(world, 3, checks=6, error=DIDNT_POST)

    for pin in (waiting, posted):
        assert world.post(f"pins/{pin.id}/check").status_code == 422
    world.api.fail(PinterestError("Pinterest is down", status=503))
    down = world.post(f"pins/{missed.id}/check")
    disconnect_workspace(world.workspace, now=T0)
    signed_out = world.post(f"pins/{missed.id}/check")

    assert (down.status_code, down.json()["detail"]) == (422, "Pinterest is down")
    assert signed_out.status_code == 422
    assert "etsy-listings pinterest auth" in signed_out.json()["detail"]
    assert world.pin(missed.id).checked_again_at is None


# Monday's read-back


def _last_week(world: PinWorld) -> None:
    """The week that ended yesterday, and this Monday's, whose pins are still to come."""
    _week(world, LAST_WEEK, tuple(evening(LAST_WEEK + timedelta(days=n)) for n in range(7)))
    _week(world, WEEK)


def _old_pin(world: PinWorld, n: int, **changes: Any) -> Pin:
    slot = evening(LAST_WEEK + timedelta(days=n - 1))
    return _pin(world, n, week=LAST_WEEK, **({"slot_at": slot, "status": "posted"} | changes))


def test_monday_s_read_back_runs_once_at_9_am_without_a_turn(world: PinWorld) -> None:
    _last_week(world)
    _old_pin(world, 1)

    world.run(at=MONDAY_9AM - MINUTE)
    assert world.api.calls == []
    for later in (timedelta(), MINUTE, timedelta(days=1)):
        world.run(at=MONDAY_9AM + later)

    assert sorted(world.api.calls) == ["boards", "pins"]
    assert world.week.readback is not None
    assert (world.week.readback.on, world.week.readback.done_at) == (WEEK, MONDAY_9AM)
    assert world.sent() == []


def test_the_read_back_fills_links_and_posts_a_late_pin(world: PinWorld) -> None:
    _last_week(world)
    linked = _old_pin(world, 1)
    late = _old_pin(world, 2, status="scheduled", checks=6, error=DIDNT_POST)
    gone = _old_pin(world, 3)
    # The Chrome read-back found some with only an address, or while they were scheduled.
    addressed = _old_pin(world, 4, url="https://www.pinterest.com/pin/104/sent/")
    numbered = _old_pin(world, 5, pinterest_id="105")
    for n, pin in ((101, linked), (102, late), (104, addressed), (105, numbered)):
        world.api.put_pin(published(pin, str(n), HIKING))

    world.run(at=MONDAY_9AM)

    for n, pin in ((101, linked), (102, late), (104, addressed), (105, numbered)):
        assert _is_posted(world.pin(pin.id), str(n))
    assert world.pin(gone.id).url is None


def test_the_read_back_s_boards_replace_the_known_ones(world: PinWorld) -> None:
    _last_week(world)
    address = "https://pinterest.com/x/hiking/"
    world.store.replace_boards([Board(name="Old Board"), Board(name="Hiking Shirts", url=address)])
    world.api.put_board(ApiBoard(id=TRAIL, name="Trail Shirts"))
    proposed = _pin(world, 1, status="pending", slot_at=None, board="Trail Shirts", new_board=True)

    world.run(at=MONDAY_9AM)

    assert [(b.name, b.id, b.url) for b in world.store.boards()] == [
        ("Hiking Shirts", HIKING, address),
        ("Trail Shirts", TRAIL, None),
    ]
    assert world.pin(proposed.id).new_board is False


def test_two_boards_of_one_name_are_one_known_board(world: PinWorld) -> None:
    _last_week(world)
    world.api.put_board(ApiBoard(id=TRAIL, name="Hiking Shirts"))

    world.run(at=MONDAY_9AM)

    assert [(board.name, board.id) for board in world.store.boards()] == [("Hiking Shirts", HIKING)]
    assert world.week.readback is not None


def test_a_read_back_pinterest_doesn_t_answer_is_made_later(world: PinWorld) -> None:
    _last_week(world)
    world.api.fail(PinterestError("Pinterest is down", status=503))

    for minutes in (0, 1, 9):
        world.run(at=MONDAY_9AM + minutes * MINUTE)
    assert world.week.readback is None
    assert len(world.api.calls) == 1
    world.run(at=MONDAY_9AM + 10 * MINUTE)

    assert world.week.readback is not None


def _seasonal_and_best(world: PinWorld) -> None:
    """A seasonal pin with 30 clicks and a best seller's with none, last week's."""
    _last_week(world)
    eve = {"id": "nye", "name": "New Year's Eve", "day": "2026-12-31", "days_until": 3}
    _old_pin(world, 1, reasons={"seasonal": [eve]}, pinterest_id="101", url="https://p/101")
    best = ShortlistReasons(units_sold=3)
    _old_pin(world, 2, reasons=best, pinterest_id="102", url="https://p/102")


def _hold_numbers(world: PinWorld) -> None:
    # Older than the 8 weeks auto-adjust looks at, so they don't count.
    old = day(LAST_WEEK - timedelta(weeks=9), 500)
    days = [old, day(LAST_WEEK, 10), day(LAST_WEEK + timedelta(days=2), 20)]
    hold(world.workspace, world.live, {"101": days, "102": [day(LAST_WEEK, 0)]})


@pytest.mark.parametrize("numbers_first", [True, False])
def test_auto_adjust_follows_the_read_back_once_the_numbers_are_in(
    world: PinWorld, *, numbers_first: bool
) -> None:
    _seasonal_and_best(world)
    if numbers_first:
        _hold_numbers(world)
    world.run(at=MONDAY_9AM)
    assert (read_auto(world.workspace) is not None) is numbers_first

    _hold_numbers(world)
    for minutes in (1, 2):
        world.run(at=MONDAY_9AM + minutes * MINUTE)

    auto = read_auto(world.workspace)
    assert auto is not None
    assert (auto.enough, auto.shares.seasonal, auto.shares.best) == (True, 70, 10)
    assert auto.pins == (f"{LAST_WEEK}-1", f"{LAST_WEEK}-2")


def test_auto_adjust_waits_for_every_pin_s_numbers(world: PinWorld) -> None:
    _seasonal_and_best(world)
    _old_pin(world, 3, pinterest_id="103", url="https://p/103")
    _hold_numbers(world)  # not the third's
    world.live.read_if_due = lambda: None  # type: ignore[method-assign]  # -- keeps the gap open

    world.run(at=MONDAY_9AM)

    assert read_auto(world.workspace) is None


def test_a_pin_found_after_the_read_back_corrects_it_from_where_it_started(
    world: PinWorld,
) -> None:
    _seasonal_and_best(world)
    _hold_numbers(world)
    world.run(at=MONDAY_9AM)
    first = read_auto(world.workspace)

    best = ShortlistReasons(units_sold=3)
    _old_pin(world, 3, reasons=best, pinterest_id="103", url="https://p/103")
    days = {"101": [day(LAST_WEEK, 30)], "102": [], "103": [day(LAST_WEEK, 600)]}
    hold(world.workspace, world.live, days)
    for minutes in (1, 2):
        world.run(at=MONDAY_9AM + minutes * MINUTE)

    corrected = read_auto(world.workspace)
    assert first is not None
    assert corrected is not None
    assert corrected.at == first.at
    # A point under 10 from the hand-set 60, not from the 70 the first answer gave.
    assert (first.shares.seasonal, corrected.shares.seasonal) == (70, 50)
    assert corrected.before == first.before


def test_clicks_only_on_pins_the_seller_chose_stop_nothing(world: PinWorld) -> None:
    _last_week(world)
    _old_pin(world, 1, pinterest_id="101", url="https://p/101")
    hold(world.workspace, world.live, {"101": [day(LAST_WEEK, 30)]})

    world.run(at=MONDAY_9AM)

    auto = read_auto(world.workspace)
    assert auto is not None
    assert (auto.enough, auto.shares) == (True, Shares())


def test_a_step_that_fails_each_minute_keeps_no_other_from_running(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = _pin(world)
    world.api.put_pin(published(pin, "101", HIKING))

    def broken(*_args: object, **_given: object) -> None:
        raise IndexError("a defect")

    monkeypatch.setattr(jobs, "end_timed_out_builds", broken)
    with pytest.raises(ExceptionGroup) as failed:
        world.run(at=T0 + 20 * SECOND)

    assert _is_posted(world.pin(pin.id), "101")
    assert [type(each) for each in failed.value.exceptions] == [IndexError]


# Every link again after a sign-in


def test_signing_in_again_finds_90_days_of_pins_before_their_stats_count(world: PinWorld) -> None:
    _last_week(world)
    now = datetime.now(UTC)
    pins = []
    for n, ago in enumerate((5, 36, 89, 95), start=1):
        pin = _old_pin(world, n, slot_at=now - timedelta(days=ago), pinterest_id=str(100 + n))
        world.api.put_pin(published(pin, str(100 + n), HIKING), [day(now.date(), n)])
        pins.append(pin)
    disconnect_workspace(world.workspace, now=now)
    assert {world.pin(pin.id).pinterest_id for pin in pins} == {None}

    sign_in(world.workspace)
    sign_in(world.workspace, Environment.SANDBOX)
    world.live.refresh()
    world.api.calls.clear()
    world.run(STATS_JOB, at=now)
    world.run(STATS_JOB, at=now)

    assert [world.pin(pin.id).pinterest_id for pin in pins] == ["101", "102", "103", None]
    read = world.live.complete()
    assert read is not None
    assert set(read.pins) == {"101", "102", "103"}
    assert world.api.calls[0] == "pins"
    assert world.api.calls.count("pin_analytics") == 3


def test_a_pin_being_copied_at_the_sign_in_is_found_all_the_same(world: PinWorld) -> None:
    _last_week(world)
    now = datetime.now(UTC)
    pin = _old_pin(world, 1, slot_at=now - timedelta(days=42))
    world.api.put_pin(published(pin, "101", HIKING), [day(now.date(), 7)])
    claim = Claim(environment=Environment.SANDBOX, kind="shadow", pin=pin, claimed_at=now)
    PostingLedger(world.workspace).claim(claim)
    world.live.refresh()

    world.run(STATS_JOB, at=now)

    read = world.live.complete()
    assert read is not None
    assert [each.outbound_clicks for each in read.pins["101"]] == [7]


def test_a_pin_like_a_test_copy_is_looked_for_again_once_the_sandbox_is_read(
    world: PinWorld,
) -> None:
    _last_week(world)
    now = datetime.now(UTC)
    pin = _old_pin(world, 1, slot_at=now - timedelta(days=42), board="Trail Shirts")
    world.api.put_board(ApiBoard(id=TRAIL, name="Trail Shirts"))
    world.api.put_pin(published(pin, "101", TRAIL), [day(now.date(), 7)])
    disconnect_workspace(world.workspace, now=now)
    sign_in(world.workspace)
    world.live.refresh()

    world.run(STATS_JOB, at=now)
    assert (world.pin(pin.id).pinterest_id, world.live.complete()) == (None, None)
    world.api.calls.clear()
    world.run(STATS_JOB, at=now + MINUTE)
    assert world.api.calls == []

    sign_in(world.workspace, Environment.SANDBOX)
    world.run(STATS_JOB, at=now + 2 * MINUTE)

    assert world.pin(pin.id).pinterest_id == "101"
    assert world.live.complete() is not None


def _contaminated(world: PinWorld, now: datetime) -> Pin:
    """Saved before the app told the sandbox's pins apart, with the id of a copy that was made
    outside it on a board of the same name. Only production can be read."""
    _last_week(world)
    pin = _old_pin(world, 1, slot_at=now - 5 * DAY, pinterest_id="803", id_verified=False)
    _only_production(world, pin)
    world.api.put_board(ApiBoard(id="802", name="Hiking Shirts"))
    world.api.put_pin(published(pin, "803", "802"), [day(now.date(), 90)])
    world.live.refresh()
    return pin


def _numbers_asked(world: PinWorld) -> int:
    return world.api.calls.count("pin_analytics")


def test_a_pin_linked_to_a_test_copy_gets_the_real_one_s_numbers(world: PinWorld) -> None:
    now = datetime.now(UTC)
    pin = _contaminated(world, now)
    world.api.put_pin(published(pin, "804", HIKING), [day(now.date(), 7)])

    world.run(STATS_JOB, at=now)

    assert _is_posted(world.pin(pin.id), "804")
    read = world.live.complete()
    assert read is not None
    assert set(read.pins) == {"804"}
    assert _numbers_asked(world) == 1


def test_an_id_that_may_be_a_copy_s_counts_for_nothing_until_the_sandbox_is_read(
    world: PinWorld,
) -> None:
    now = datetime.now(UTC)
    pin = _contaminated(world, now)

    world.run(STATS_JOB, at=now)

    assert world.pin(pin.id).verified_id is None
    assert (_numbers_asked(world), world.live.complete()) == (0, None)
    assert world.live.numbers() is not None

    world.sandbox.put_board(ApiBoard(id="802", name="Hiking Shirts"))
    world.sandbox.put_pin(published(pin, "803", "802"))
    sign_in(world.workspace, Environment.SANDBOX)
    world.run(at=now + MINUTE)
    world.run(STATS_JOB, at=now + MINUTE)

    assert (world.pin(pin.id).pinterest_id, _numbers_asked(world)) == (None, 0)


def test_an_unverified_id_is_verified_by_the_account_s_own_list(world: PinWorld) -> None:
    """One the seller pasted since the last look, and one of a pin deleted on Pinterest."""
    _last_week(world)
    now = datetime.now(UTC)
    world.live.refresh()
    world.run(STATS_JOB, at=now)
    given = {"slot_at": now - 5 * DAY, "id_verified": False}
    pasted = _old_pin(world, 1, pinterest_id="101", **given)
    deleted = _old_pin(world, 2, pinterest_id="102", **given)
    # The seller changed its title on Pinterest.
    world.api.put_pin(published(pasted, "101", HIKING, title="New"), [day(now.date(), 7)])
    world.api.calls.clear()

    for minutes in range(1, 6):
        world.run(STATS_JOB, at=now + minutes * MINUTE)

    assert world.pin(pasted.id).verified_id == "101"
    assert world.pin(deleted.id).verified_id is None
    read = world.live.complete()
    assert read is not None
    assert set(read.pins) == {"101"}
    assert (_reads(world), _numbers_asked(world)) == (1, 1)


def test_a_link_nobody_can_tell_is_looked_for_less_and_less(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both sign-ins work, and Pinterest lists the pin but not its board."""
    _last_week(world)
    now = datetime.now(UTC)
    pin = _old_pin(world, 1, slot_at=now - 5 * DAY, board="Trail Shirts")
    world.api.put_pin(published(pin, "101", "b-404"))
    monkeypatch.setattr(world.live, "_now", lambda: world.now)
    world.live.refresh()

    for minutes in range(180):
        world.run(STATS_JOB, at=now + minutes * MINUTE)

    # At once, and after 10, 30, 70 and 150 minutes.
    assert _reads(world) == 5
    assert world.live.complete() is None

    world.api.put_board(ApiBoard(id="b-404", name="Trail Shirts"))
    world.run(STATS_JOB, at=now + 7 * HOUR)
    assert world.pin(pin.id).verified_id == "101"
    assert world.live.complete() is not None


def test_a_sandbox_that_is_down_keeps_no_pin_from_its_numbers(world: PinWorld) -> None:
    _last_week(world)
    now = datetime.now(UTC)
    pin = _old_pin(world, 1, slot_at=now - 5 * DAY)
    world.api.put_pin(published(pin, "101", HIKING), [day(now.date(), 7)])
    world.sandbox.fail(PinterestError("Pinterest is down", status=503), on="boards")
    world.live.refresh()

    world.run(STATS_JOB, at=now)

    assert world.live.status().error is None
    read = world.live.complete()
    assert read is not None
    assert set(read.pins) == {"101"}


def test_stats_don_t_count_while_the_links_can_t_be_looked_for(world: PinWorld) -> None:
    _last_week(world)
    _old_pin(world, 1, slot_at=datetime.now(UTC) - timedelta(days=5))
    world.live.refresh()
    world.api.fail(PinterestError("Pinterest is down", status=503), on="pins")

    world.run(STATS_JOB, at=datetime.now(UTC))

    status = world.live.status()
    assert (status.loading, status.error) == (False, "Pinterest is down")
    assert (world.live.numbers(), world.live.complete()) == (None, None)


# The sandbox's pins, which the production list has too


def _with_sandbox_copies(world: PinWorld, pin: Pin) -> None:
    """One recorded by its own id, and one only by its board's."""
    record_sandbox(world.workspace, pins=["901"], boards=[SANDBOX_BOARD])
    world.api.put_board(ApiBoard(id=SANDBOX_BOARD, name="Hiking Shirts"))
    world.api.put_pin(published(pin, "901", HIKING))
    world.api.put_pin(published(pin, "902", SANDBOX_BOARD))


def test_the_publish_check_never_takes_a_sandbox_pin_for_the_real_one(world: PinWorld) -> None:
    pin = _pin(world)
    _with_sandbox_copies(world, pin)

    world.run(at=T0 + 20 * SECOND)
    assert (world.pin(pin.id).status, world.pin(pin.id).pinterest_id) == ("scheduled", None)
    world.post(f"pins/{pin.id}/check")
    assert (world.pin(pin.id).status, world.pin(pin.id).url) == ("scheduled", None)

    world.api.put_pin(published(pin, "101", HIKING, created_at=T0 + 5 * MINUTE))
    world.run(at=T0 + 10 * MINUTE)
    assert _is_posted(world.pin(pin.id), "101")


def test_the_read_back_leaves_out_the_sandbox_s_pins_and_boards(world: PinWorld) -> None:
    _last_week(world)
    pin = _old_pin(world, 1)
    _with_sandbox_copies(world, pin)

    world.run(at=MONDAY_9AM)

    assert (world.pin(pin.id).pinterest_id, world.pin(pin.id).url) == (None, None)
    assert [board.id for board in world.store.boards()] == [HIKING]


def test_disconnect_keeps_only_the_ids_that_tell_the_sandbox_s_pins_apart(world: PinWorld) -> None:
    sent = {"title": "Hiking Shirt 1"}
    made = sandbox_test(1, sandbox_pin_id="901", sent=sent)
    failed = sandbox_test(2, status="failed", error="Pinterest refused it")
    for test in (made, failed):
        world.store.put_sandbox_test(test)
    world.store.put_sandbox_board("Trail Shirts", SANDBOX_BOARD, now=T0)

    disconnect_workspace(world.workspace, now=T0)

    kept = state_db(world.workspace).rows("SELECT id, payload_json FROM pinterest_sandbox")
    assert [(row, json.loads(payload)) for row, payload in kept] == [
        (made.id, {"sandbox_pin_id": "901"}),
        (failed.id, {"sandbox_pin_id": None}),
    ]
    assert world.store.sandbox_boards() == {"Trail Shirts": SANDBOX_BOARD}
    assert [(board.name, board.id) for board in world.store.boards()] == [("Hiking Shirts", None)]


def test_after_a_new_sign_in_the_sandbox_s_pins_and_boards_are_still_left_out(
    world: PinWorld,
) -> None:
    """Pinterest keeps the copies through a disconnect, in the account's own list too."""
    _last_week(world)
    old, pin = _old_pin(world, 1), _pin(world)
    record_sandbox(world.workspace, pins=["901", "903"], boards=[SANDBOX_BOARD])
    world.api.put_board(ApiBoard(id=SANDBOX_BOARD, name="Trail Shirts"))
    # Each pin's copies: one known by its own id, one only by its board's.
    for of, by_id, by_board in ((pin, "901", "902"), (old, "903", "904")):
        world.api.put_pin(published(of, by_id, HIKING))
        world.api.put_pin(published(of, by_board, SANDBOX_BOARD))

    disconnect_workspace(world.workspace, now=T0)
    for environment in Environment:
        sign_in(world.workspace, environment)
    world.run(at=MONDAY_9AM)
    world.run(at=T0 + 20 * SECOND)
    world.post(f"pins/{pin.id}/check")

    assert world.week.readback is not None
    assert [(board.name, board.id) for board in world.store.boards()] == [("Hiking Shirts", HIKING)]
    assert [world.pin(each.id).pinterest_id for each in (old, pin)] == [None, None]
    assert world.pin(pin.id).status == "scheduled"

    world.api.put_pin(published(pin, "101", HIKING, created_at=T0 + 5 * MINUTE))
    world.run(at=T0 + 10 * MINUTE)
    assert _is_posted(world.pin(pin.id), "101")


# Sandbox boards and pins the app has no record of


def _unrecorded(world: PinWorld, pin: Pin) -> None:
    """A sandbox board and pin made by other means, which no record of the app's names."""
    sign_in(world.workspace, Environment.SANDBOX)
    world.sandbox.put_board(ApiBoard(id=SANDBOX_BOARD, name="Hiking Shirts"))
    world.sandbox.put_board(ApiBoard(id="sb-2", name="Workbench API test"))
    world.sandbox.put_pin(published(pin, "901", SANDBOX_BOARD))


def test_an_unrecorded_sandbox_pin_never_becomes_the_real_one(world: PinWorld) -> None:
    pin = _pin(world)
    _unrecorded(world, pin)
    world.api.put_pin(published(pin, "101", HIKING, created_at=T0 + 5 * MINUTE))

    world.run(at=T0 + 10 * MINUTE)

    assert _is_posted(world.pin(pin.id), "101")
    assert [(board.name, board.id) for board in world.store.boards()] == [("Hiking Shirts", HIKING)]


def test_an_unrecorded_sandbox_board_is_never_offered(world: PinWorld) -> None:
    _last_week(world)
    _unrecorded(world, _old_pin(world, 1))

    world.run(at=MONDAY_9AM)

    assert [board.id for board in world.store.boards()] == [HIKING]


def test_what_was_saved_from_the_sandbox_by_mistake_is_undone(world: PinWorld) -> None:
    """The board's name has the account's id again, and the pin is looked for again."""
    _week(world, WEEK, (T0,), status="done", readback=world.week.readback)
    wrong = {"status": "posted", "pinterest_id": "901", "url": "https://p/901", "checks": 3}
    pin = _pin(world, **wrong)
    offered = {"status": "approved", "slot_at": T0 + 72 * HOUR, "board": "Workbench API test"}
    astray = _pin(world, 2, **offered)
    _unrecorded(world, pin)
    for name, board_id in (("Hiking Shirts", SANDBOX_BOARD), ("Workbench API test", "sb-2")):
        world.store.put_board(Board(name=name, id=board_id))
    world.api.put_pin(published(pin, "101", HIKING))

    for minutes in (10, 11, 12):
        world.run(at=T0 + minutes * MINUTE)

    assert _is_posted(world.pin(pin.id), "101")
    assert [(board.name, board.id) for board in world.store.boards()] == [("Hiking Shirts", HIKING)]
    assert (world.pin(astray.id).status, world.pin(astray.id).new_board) == ("pending", True)
    assert world.sent() == []


def test_a_sandbox_that_can_t_be_listed_holds_the_publish_check(world: PinWorld) -> None:
    pin = _pin(world)
    _unrecorded(world, pin)
    world.sandbox.fail(PinterestError("Pinterest is down", status=503), times=2, on="pins")

    world.run(at=T0 + MINUTE)

    # A pin on a board nobody can vouch for is neither taken nor said to be missing.
    assert (world.pin(pin.id).status, world.pin(pin.id).pinterest_id) == ("scheduled", None)
    assert {board.id for board in world.store.boards()} == {HIKING}


def _sandbox_made_after_the_last_listing(world: PinWorld, _pin: Pin) -> None:
    world.run(at=T0)
    assert "pins" in world.sandbox.calls


def _sandbox_sign_in_refused(world: PinWorld, _pin: Pin) -> None:
    expired = PinterestAuthError(Environment.SANDBOX, "Expired")
    world.sandbox.fail(expired, on="boards")


def _only_production(world: PinWorld, _pin: Pin) -> None:
    tokens = connections.pinterest_tokens_file(world.workspace.root, Environment.SANDBOX)
    tokens.unlink()


@pytest.mark.parametrize(
    "before", [_sandbox_made_after_the_last_listing, _sandbox_sign_in_refused, _only_production]
)
def test_a_sandbox_pin_listed_first_never_beats_the_real_one(
    world: PinWorld, before: Callable[[PinWorld, Pin], None]
) -> None:
    """Pin 803 is on a sandbox board made outside the app, and closer to the slot than the
    real 804."""
    pin = _pin(world)
    before(world, pin)
    world.sandbox.put_board(ApiBoard(id="802", name="Hiking Shirts"))
    world.sandbox.put_pin(published(pin, "803", "802"))
    world.api.put_pin(published(pin, "804", HIKING, created_at=T0 + 30 * SECOND))

    world.run(at=T0 + MINUTE)

    assert _is_posted(world.pin(pin.id), "804")
    assert [(b.name, b.id) for b in world.store.boards()] == [("Hiking Shirts", HIKING)]


def test_a_match_only_the_sandbox_could_settle_waits_for_it(world: PinWorld) -> None:
    """The CSV made the pin's board, but the app can't tell it from a sandbox one."""
    pin = _pin(world, board="Trail Shirts", new_board=True)
    _only_production(world, pin)
    world.api.put_board(ApiBoard(id=TRAIL, name="Trail Shirts"))
    world.api.put_pin(published(pin, "101", TRAIL))

    _run_out(world)
    waiting = world.pin(pin.id)
    assert (waiting.status, waiting.pinterest_id) == ("scheduled", None)
    assert waiting.error is None
    assert waiting.unsure is not None
    assert "can't tell whether it posted" in waiting.unsure.text
    [week] = world.get("weeks")
    assert (week["didnt_post"], week["uncertain"]) == (0, 1)
    assert week["slots"][0]["pin"]["posting"]["state"] == "uncertain"
    assert (world.pushes, len(world.store.boards())) == ([], 1)

    sign_in(world.workspace, Environment.SANDBOX)
    world.run(at=T0 + 3 * HOUR)

    assert _is_posted(world.pin(pin.id), "101")
    assert world.store.own_boards()[TRAIL] == "Trail Shirts"


def test_a_copy_nobody_answered_for_doesn_t_keep_the_real_pin_waiting(world: PinWorld) -> None:
    """The real one is on the account's own board, where no copy can be."""
    pin = _pin(world)
    _only_production(world, pin)
    claim = Claim(environment=Environment.SANDBOX, kind="shadow", pin=pin, claimed_at=T0)
    unanswered = {"sent_at": T0, "board_id": "sb-9", "unanswered": "timed out"}
    assert PostingLedger(world.workspace).claim(claim.model_copy(update=unanswered))
    world.api.put_pin(published(pin, "101", HIKING))

    for minutes in range(1, 11):
        world.run(at=T0 + minutes * MINUTE)

    assert _is_posted(world.pin(pin.id), "101")
    assert _reads(world) == 1


def test_a_pin_on_a_board_pinterest_doesn_t_list_is_looked_for_less_and_less(
    world: PinWorld,
) -> None:
    pin = _pin(world, board="Trail Shirts", new_board=True)
    world.api.put_pin(published(pin, "101", "b-404"))
    _run_out(world)
    unsure = world.pin(pin.id).unsure
    assert unsure is not None
    assert unsure.reason == "board_unknown"
    world.api.calls.clear()

    for minutes in range(1, 180, 3):
        world.run(at=T0 + 2 * HOUR + minutes * MINUTE)
    # After 10, 20, 40 and 80 minutes.
    assert _reads(world) == 4

    for days in range(1, 12):
        world.run(at=T0 + days * 24 * HOUR)
    waiting = world.pin(pin.id)
    assert _reads(world) <= 12
    assert (waiting.status, waiting.error) == ("scheduled", None)
    assert waiting.unsure is not None
    assert waiting.unsure.retry_at is None


def test_sandbox_boards_of_one_name_are_all_left_out_and_one_is_used(world: PinWorld) -> None:
    sign_in(world.workspace, Environment.SANDBOX)
    for board_id in ("sb-1", "sb-2"):
        world.sandbox.put_board(ApiBoard(id=board_id, name="Sandbox · Trail Shirts"))

    world.run()

    assert world.store.sandbox_board_ids() == {"sb-1", "sb-2"}
    assert world.store.sandbox_board("trail shirts") == "sb-1"
