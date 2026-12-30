"""Which boards a pin may go up on (ADR-0082; technical design, *Sandbox pins in production
lists*): only one the app knows to be the account's own is offered, given to the agent or named in
a CSV as existing. Any other holds its pins, and the page says why
(:class:`~tests.support.pinterest.PinWorld`).

Production's lists have the sandbox's boards too, so ``world.sandbox.put_board`` puts one in
both."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.application.pinterest.connection import disconnect_workspace
from etsy_listings.core.clients.pinterest import ApiBoard, Environment
from etsy_listings.core.pinterest.model import Board, PinMedia, PinWeek, Readback
from etsy_listings.core.pinterest.stats import monday

from tests.support.pinterest import WEEK, PinWorld, make_pin, pin_id, pin_world
from tests.support.pinterest_stats import sign_in
from tests.support.t3 import THREAD

T0 = datetime.now(UTC).replace(microsecond=0)
DAY, HOUR, MINUTE = timedelta(days=1), timedelta(hours=1), timedelta(minutes=1)
API_TEST = "Workbench API test"
SANDBOX_ONLY = "etsy-listings pinterest auth --sandbox-only"


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """A week with one approved pin, two days ahead, and nobody signed in."""
    global T0  # noqa: PLW0603 -- the routes stamp the wall clock
    T0 = datetime.now(UTC).replace(microsecond=0)
    world = pin_world(workspace_root, monkeypatch)
    world.now = T0
    # This Monday's read of the boards is over, so each one here is for a reason of its own.
    today = T0.astimezone().date()
    read = Readback(on=monday(today), sent_at=T0, done_at=T0)
    values = {"status": "ready", "thread_id": THREAD, "created_at": T0 - DAY, "readback": read}
    world.store.put_week(PinWeek(id=WEEK, slots=(T0 + 2 * DAY,), **values))
    return world


def _approved(world: PinWorld, board: str = "Hiking Shirts", **changes: Any) -> None:
    media = PinMedia(file=f".state/pinterest/{WEEK}/{pin_id(1)}.jpg", render="done")
    given = {"slot_at": T0 + 2 * DAY, "media": media, "approved_at": T0 - HOUR, "board": board}
    world.store.put_pin(make_pin(1, status="approved", **(given | changes)))


def _from_csv_days(world: PinWorld, *names: str) -> None:
    """The boards as the upgrade leaves those the agent read before the app used the API."""
    for name in names:
        world.store.put_board(Board(name=name, vouched=True))


def _shown(world: PinWorld) -> tuple[dict[str, Any], dict[str, Any]]:
    week = world.get(f"weeks/{WEEK}")
    return week, week["slots"][0]["pin"]


def _why_held(world: PinWorld) -> str:
    """The same on the pin and in the week's heading, with the last hour it can be put right."""
    week, pin = _shown(world)
    [held] = week["held"]
    assert (pin["posting"], held["pins"]) == ({"state": "held", "why": held["why"]}, 1)
    assert datetime.fromisoformat(held["upload_by"]) == T0 + 2 * DAY - 3 * HOUR
    why: str = held["why"]
    return why


def _offered(world: PinWorld) -> list[str]:
    boards: list[str] = world.get(f"options/{pin_id(1)}")["boards"]
    return boards


def _goes_up(world: PinWorld) -> bool:
    week, pin = _shown(world)
    return len(world.sent()) == 1 and week["held"] == [] and pin["posting"] is None


@pytest.mark.parametrize("environments", [(Environment.PRODUCTION,), tuple(Environment)])
def test_boards_from_the_csv_days_are_confirmed_by_the_first_read(
    world: PinWorld, environments: tuple[Environment, ...]
) -> None:
    """The live workspace's state when it first runs the API."""
    _from_csv_days(world, "Hiking Shirts", "Closed Shirts")
    _approved(world)
    world.run()
    assert (world.sent(), _offered(world)) == ([], [])
    assert "Run etsy-listings pinterest auth on the PC" in _why_held(world)

    world.api.put_board(ApiBoard(id="b-1", name="Hiking Shirts"))
    world.sandbox.put_board(ApiBoard(id="sb-1", name=API_TEST))
    for environment in environments:
        sign_in(world.workspace, environment)
    world.run(at=T0 + MINUTE)

    assert _goes_up(world)
    assert _offered(world) == ["Hiking Shirts"]
    assert world.store.own_boards() == {"b-1": "Hiking Shirts"}


def _in_the_sandbox_s_record(world: PinWorld) -> None:
    world.store.exclude(boards={"sb-1": "Hiking Shirts"}, now=T0)


def _twice_in_production(world: PinWorld) -> None:
    world.sandbox.put_board(ApiBoard(id="sb-1", name="Hiking Shirts"))


@pytest.mark.parametrize(
    ("twin", "words"),
    [
        (_in_the_sandbox_s_record, "sandbox has a board named Hiking Shirts too"),
        (_twice_in_production, "can't tell whether the board Hiking Shirts is yours"),
    ],
)
def test_a_name_the_sandbox_may_have_too_holds_its_pins(
    world: PinWorld, twin: Any, words: str
) -> None:
    _from_csv_days(world, "Hiking Shirts")
    _approved(world)
    world.api.put_board(ApiBoard(id="b-1", name="Hiking Shirts"))
    twin(world)
    sign_in(world.workspace)

    world.run()

    assert (world.sent(), _offered(world)) == ([], [])
    assert words in _why_held(world)
    assert SANDBOX_ONLY in _why_held(world)
    # Listing the sandbox tells by id.
    sign_in(world.workspace, Environment.SANDBOX)
    world.run(at=T0 + MINUTE)
    assert _goes_up(world)
    assert world.store.own_boards() == {"b-1": "Hiking Shirts"}


@pytest.mark.parametrize("board_id", ["sb-1", None])
def test_a_board_nobody_vouches_for_is_never_offered_or_uploaded_to(
    world: PinWorld, board_id: str | None
) -> None:
    """Saved from the sandbox by an earlier version, or left without its id by a disconnect."""
    world.sandbox.put_board(ApiBoard(id="sb-1", name=API_TEST))
    world.store.put_board(Board(name=API_TEST, id=board_id))
    _approved(world, API_TEST)
    sign_in(world.workspace)

    world.run()

    assert (world.sent(), _offered(world)) == ([], [])
    assert SANDBOX_ONLY in _why_held(world)
    refused = world.replace(
        pin_id(1), ok=False, pattern="mockup", title="t", description="d", board=API_TEST
    )
    assert "new_board" in [error["field"] for error in refused["errors"]]


def test_boards_only_the_sandbox_can_settle_are_read_once_a_day(world: PinWorld) -> None:
    world.sandbox.put_board(ApiBoard(id="sb-1", name=API_TEST))
    world.store.put_board(Board(name=API_TEST, id="sb-1"))
    sign_in(world.workspace)

    for minutes in range(30):
        world.run(at=T0 + minutes * MINUTE)
    assert world.api.calls.count("boards") == 1
    world.run(at=T0 + DAY)
    assert world.api.calls.count("boards") == 2

    # A sign-in is worth a read at once.
    sign_in(world.workspace, Environment.SANDBOX)
    world.run(at=T0 + DAY + MINUTE)
    assert world.api.calls.count("boards") == 3
    assert world.store.boards() == []


def test_a_disconnect_sends_back_the_pins_of_every_board_it_drops(world: PinWorld) -> None:
    """With no board known to be the account's own, one without an id goes too."""
    world.store.put_board(Board(name=API_TEST))
    _approved(world, API_TEST)

    disconnect_workspace(world.workspace, now=T0)
    world.run()

    assert (world.sent(), world.store.boards()) == ([], [])
    pin = world.pin(pin_id(1))
    assert (pin.status, pin.board, pin.new_board) == ("pending", API_TEST, True)


def test_a_disconnect_keeps_the_account_s_boards_by_name_until_the_next_read(
    world: PinWorld,
) -> None:
    world.own_board()
    _from_csv_days(world, "Trail Shirts")
    _approved(world)

    disconnect_workspace(world.workspace, now=T0)
    world.run()
    kept = [(board.name, board.id, board.vouched) for board in world.store.boards()]
    assert kept == [("Hiking Shirts", None, True), ("Trail Shirts", None, True)]
    assert (world.sent(), world.pin(pin_id(1)).status) == ([], "approved")
    assert "Run etsy-listings pinterest auth on the PC" in _why_held(world)

    sign_in(world.workspace)
    world.run(at=T0 + MINUTE)
    assert _goes_up(world)


def test_a_board_the_seller_proposes_goes_up_as_new(world: PinWorld) -> None:
    """Whatever else is unresolved: the CSV makes it."""
    world.store.put_board(Board(name=API_TEST, id="sb-1"))
    _approved(world, "Trail Shirts", new_board=True)

    world.run()

    assert _goes_up(world)
