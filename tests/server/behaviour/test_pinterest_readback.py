"""Monday's read-back (plan, PR 13; technical design, *Read-back and stats*, *Auto-adjust*): the
``pinterest_turns`` job sends a readback turn into the latest week's thread at 9 am each Monday,
once, and the agent answers with ``week readback`` (:class:`~tests.support.pinterest.PinWorld`).
The app matches what the agent found to its own pins by title, board and date, records each
pin's link and replaces the boards. Auto-adjust follows, from the numbers in memory (D2)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.pinterest.adjust import read_auto
from etsy_listings.core.pinterest.model import Board, PinWeek, ShortlistReasons
from etsy_listings.core.pinterest.slots import EASTERN

from tests.support.pinterest import WEEK, PinWorld, evening, fields, make_pin, missing, pin_world
from tests.support.pinterest_stats import day, hold
from tests.support.t3 import THREAD

LAST_WEEK = date(2026, 12, 21)
MONDAY_9AM = datetime.combine(WEEK, time(9)).astimezone()
"""9 am on the PC's clock, the Monday the week of Dec 28 starts."""
OTHER_THREAD = "thread-last-week"


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """Last week, done, in its own thread."""
    world = pin_world(workspace_root, monkeypatch)
    world.now = MONDAY_9AM
    _week(world, LAST_WEEK, OTHER_THREAD, status="done")
    return world


def _week(world: PinWorld, monday: date, thread: str | None, status: str = "running") -> None:
    created = datetime.combine(monday, time(), EASTERN) - timedelta(days=2)
    slots = tuple(evening(monday + timedelta(days=n)) for n in range(7))
    world.store.put_week(
        PinWeek(id=monday, status=status, thread_id=thread, created_at=created, slots=slots)
    )


def _pin(world: PinWorld, n: int, **changes: Any) -> str:
    """Pin ``n`` of last week, posted on its ``n``-th evening."""
    given = {"status": "posted", "reasons": ShortlistReasons(units_sold=3)}
    pin = make_pin(n, week=LAST_WEEK, **(given | changes))
    world.store.put_pin(pin)
    return pin.id


def _sent(world: PinWorld) -> None:
    """This Monday's turn, into this week's thread."""
    _week(world, WEEK, THREAD)
    world.run()


def _found(n: int, **changes: Any) -> dict[str, Any]:
    found = {
        "title": f"Hiking Shirt {n}",
        "board": "Hiking Shirts",
        "date": (LAST_WEEK + timedelta(days=n - 1)).isoformat(),
        "url": f"https://www.pinterest.com/pin/10{n}/",
    }
    return found | changes


# The turn


def test_the_readback_turn_goes_on_monday_at_9_am_once(world: PinWorld) -> None:
    _week(world, WEEK, THREAD)
    pin_id = _pin(world, 1)

    world.run(at=MONDAY_9AM - timedelta(minutes=1))
    assert world.sent() == []
    for later in (timedelta(), timedelta(minutes=1), timedelta(days=1)):
        world.run(at=MONDAY_9AM + later)

    [turn] = world.sent()
    assert not missing(
        turn, "pinterest-week skill", "Turn: readback", f"Week: {WEEK}", "week readback"
    )
    assert world.sent(OTHER_THREAD) == []
    assert world.run_file(f"readback-{WEEK}.json")["pins"] == [
        {
            "id": pin_id,
            "title": "Hiking Shirt 1",
            "board": "Hiking Shirts",
            "date": LAST_WEEK.isoformat(),
            "url": None,
        }
    ]


def test_the_readback_goes_to_last_week_s_thread_when_the_new_week_has_none(
    world: PinWorld,
) -> None:
    _week(world, WEEK, None, status="building")
    _pin(world, 1)

    world.run()

    assert (len(world.sent(OTHER_THREAD)), world.sent()) == (1, [])


def test_no_readback_turn_with_no_pin_to_read(world: PinWorld) -> None:
    _sent(world)

    assert world.sent() == []


# What the agent found


def test_found_pins_are_matched_by_title_board_and_date(world: PinWorld) -> None:
    one, two, gone = (_pin(world, n) for n in (1, 2, 3))
    _sent(world)

    found = [
        _found(1),
        # Pinterest's own spacing and case don't hide a match.
        _found(2, title="hiking  shirt 2"),
        # Same title and board on another day is another pin.
        _found(3, date="2026-12-25"),
        _found(9),
    ]
    answer = world.reports("readback", {"pins": found})

    assert (answer["matched"], answer["not_found"]) == ([one, two], [gone])
    assert answer["unmatched"] == ["Hiking Shirt 3", "Hiking Shirt 9"]
    assert world.pin(one).url == "https://www.pinterest.com/pin/101/"
    assert world.pin(gone).url is None


def test_the_account_s_boards_replace_the_known_ones(world: PinWorld) -> None:
    world.store.put_board(Board(name="Old Board"))
    _pin(world, 1)
    pending = _pin(world, 4, status="pending", board="Trail Shirts", new_board=True)
    _sent(world)

    hiking = {"name": "Hiking Shirts", "url": "https://pinterest.com/x/hiking/", "pin_count": 12}
    trail = {"name": "Trail Shirts", "pin_count": 1}
    world.reports("readback", {"pins": [], "boards": [hiking, trail]})

    boards = {board.name: board.pin_count for board in world.store.boards()}
    assert boards == {"Hiking Shirts": 12, "Trail Shirts": 1}
    assert world.pin(pending).new_board is False


def test_a_readback_with_no_turn_waiting_is_refused(world: PinWorld) -> None:
    _week(world, WEEK, THREAD)

    refused = world.reports("readback", {"pins": []}, ok=False)

    assert fields(refused["errors"]) == ["week"]


def _read_back(world: PinWorld, *, numbers: bool) -> None:
    """A seasonal pin with 30 clicks and a best seller's with none, and Monday's read-back done,
    before or after the app has read their numbers."""
    eve = {"id": "nye", "name": "New Year's Eve", "day": "2026-12-31", "days_until": 3}
    _pin(world, 1, reasons={"seasonal": [eve]}, pinterest_id="101")
    _pin(world, 2, pinterest_id="102")
    _sent(world)
    if numbers:
        _hold_numbers(world)
    world.reports("readback", {"pins": [_found(1), _found(2)]})


def _hold_numbers(world: PinWorld) -> None:
    # Older than the 8 weeks auto-adjust looks at, so they don't count.
    old = day(LAST_WEEK - timedelta(weeks=9), 500)
    days = [old, day(LAST_WEEK, 10), day(LAST_WEEK + timedelta(days=2), 20)]
    hold(world.workspace, world.live, {"101": days, "102": [day(LAST_WEEK, 0)]})


def _expect_adjusted(world: PinWorld) -> None:
    auto = read_auto(world.workspace)
    assert auto is not None
    assert (auto.clicks, auto.shares.seasonal, auto.shares.best) == (30, 70, 10)
    assert auto.balance_reason.startswith("Seasonal pins earned")


def test_the_readback_runs_auto_adjust_from_memory(world: PinWorld) -> None:
    _read_back(world, numbers=True)

    _expect_adjusted(world)


def test_auto_adjust_waits_for_the_next_complete_read_then_moves_once(world: PinWorld) -> None:
    _read_back(world, numbers=False)
    world.run()
    assert read_auto(world.workspace) is None

    _hold_numbers(world)
    for minutes in (1, 2):
        world.run(at=MONDAY_9AM + timedelta(minutes=minutes))

    _expect_adjusted(world)


def test_a_readback_the_agent_can_t_finish_tells_the_seller(world: PinWorld) -> None:
    _pin(world, 1)
    _sent(world)

    world.ends("turn", "failed", "--reason", "Chrome isn't signed in to Pinterest")

    [push] = world.pushes
    assert push.title == "Pinterest stats need you"
    assert push.body == "Chrome isn't signed in to Pinterest"
    assert world.week.readback is not None
    assert world.week.readback.error == push.body
    assert world.week.turn is None
    world.run(at=MONDAY_9AM + timedelta(minutes=5))
    assert len(world.sent()) == 1
