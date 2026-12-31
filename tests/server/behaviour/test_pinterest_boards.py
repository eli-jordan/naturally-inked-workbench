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

from tests.support.pinterest import (
    WEEK,
    PinWorld,
    fields,
    make_pin,
    pin_id,
    pin_world,
    published,
    saved_by_an_earlier_version,
)
from tests.support.pinterest_stats import sign_in
from tests.support.t3 import THREAD

T0 = datetime.now(UTC).replace(microsecond=0)
DAY, HOUR, MINUTE = timedelta(days=1), timedelta(hours=1), timedelta(minutes=1)
API_TEST = "Workbench API test"
SANDBOX_ONLY = "naturally-inked-workbench pinterest auth --sandbox-only"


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
        world.identity.vouch(name)


def _shown(world: PinWorld) -> tuple[dict[str, Any], dict[str, Any]]:
    week = world.get(f"weeks/{WEEK}")
    return week, week["slots"][0]["pin"]


def _why_held(world: PinWorld) -> str:
    """The same on the pin and in the week's heading, with the last hour it can be put right."""
    week, pin = _shown(world)
    [held] = week["held"]
    assert (pin["state"], pin["why"], held["pins"]) == ("held", held["why"], 1)
    last = [datetime.fromisoformat(at) for at in (held["upload_by"], pin["due_at"])]
    assert last == [T0 + 2 * DAY - 3 * HOUR] * 2
    why: str = held["why"]
    return why


def _offered(world: PinWorld) -> list[str]:
    boards: list[str] = world.get(f"options/{pin_id(1)}")["boards"]
    return boards


def _goes_up(world: PinWorld) -> bool:
    week, pin = _shown(world)
    return len(world.sent()) == 1 and week["held"] == [] and pin["state"] == "sending"


@pytest.mark.parametrize("environments", [(Environment.PRODUCTION,), tuple(Environment)])
def test_boards_from_the_csv_days_are_confirmed_by_the_first_read(
    world: PinWorld, environments: tuple[Environment, ...]
) -> None:
    """The live workspace's state when it first runs the API."""
    _from_csv_days(world, "Hiking Shirts", "Closed Shirts")
    _approved(world)
    world.run()
    assert (world.sent(), _offered(world)) == ([], [])
    assert "Run naturally-inked-workbench pinterest auth on the PC" in _why_held(world)

    world.api.put_board(ApiBoard(id="b-1", name="Hiking Shirts"))
    world.sandbox.put_board(ApiBoard(id="sb-1", name=API_TEST))
    for environment in environments:
        sign_in(world.workspace, environment)
    world.run(at=T0 + MINUTE)

    assert _goes_up(world)
    assert _offered(world) == ["Hiking Shirts"]
    assert world.identity.own_board_names() == {"b-1": "Hiking Shirts"}


def _in_the_sandbox_s_record(world: PinWorld) -> None:
    world.identity.made_sandbox_board("Hiking Shirts", "sb-1", now=T0)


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


@pytest.mark.parametrize(
    ("board", "proposed"), [("Hiking Shirts", {}), ("hiking  shirts", {"new_board": True})]
)
def test_a_name_the_sandbox_has_too_holds_its_pins_even_once_told_apart(
    world: PinWorld, board: str, proposed: dict[str, bool]
) -> None:
    """The ids tell which board is the account's, but a CSV has only the name."""
    _from_csv_days(world, "Hiking Shirts")
    _approved(world, board, **proposed)
    world.api.put_board(ApiBoard(id="b-1", name="Hiking Shirts"))
    world.sandbox.put_board(ApiBoard(id="sb-1", name="Hiking Shirts"))
    for environment in Environment:
        sign_in(world.workspace, environment)

    world.run()

    assert world.sent() == []
    assert world.identity.own_board_names() == {"b-1": "Hiking Shirts"}
    why = _why_held(world)
    assert "sandbox has a board named" in why
    assert "Choose another board" in why

    world.patch(pin_id(1), board="Trail Shirts")
    world.run(at=T0 + MINUTE)
    assert _goes_up(world)


def test_pins_go_up_once_the_sandbox_s_board_has_another_name(world: PinWorld) -> None:
    _from_csv_days(world, "Hiking Shirts")
    _approved(world)
    world.api.put_board(ApiBoard(id="b-1", name="Hiking Shirts"))
    world.sandbox.put_board(ApiBoard(id="sb-1", name="Hiking Shirts"))
    for environment in Environment:
        sign_in(world.workspace, environment)
    world.run()
    assert world.sent() == []

    world.sandbox.put_board(ApiBoard(id="sb-1", name=API_TEST))
    world.run(at=T0 + DAY + MINUTE)

    assert _goes_up(world)


# An unfamiliar board, while only the sandbox could say whose it is


def _signed_in(world: PinWorld, environment: Environment = Environment.PRODUCTION) -> None:
    """As ``naturally-inked-workbench pinterest auth`` leaves it: the server reads the boards
    again."""
    sign_in(world.workspace, environment)
    assert world.post("connection/refresh").status_code == 200


def _waits_until_the_sandbox_frees_the_name(world: PinWorld) -> None:
    """The board ``sb-1`` is placed by a sandbox sign-in, and then renamed there."""
    assert world.sent() == []
    assert SANDBOX_ONLY in _why_held(world)

    _signed_in(world, Environment.SANDBOX)
    world.run(at=T0 + MINUTE)
    assert world.sent() == []
    assert "sandbox has a board named" in _why_held(world)

    world.sandbox.put_board(ApiBoard(id="sb-1", name="Old test"))
    world.run(at=T0 + DAY + 2 * MINUTE)
    assert _goes_up(world)


def test_a_verified_board_waits_while_an_unfamiliar_board_has_its_name(world: PinWorld) -> None:
    """The CSV has only the name, so it could take the pin to either."""
    world.own_board()
    world.sandbox.put_board(ApiBoard(id="sb-1", name="Hiking Shirts"))
    _approved(world)
    _signed_in(world)

    world.run()

    _waits_until_the_sandbox_frees_the_name(world)


@pytest.mark.parametrize("proposed", [API_TEST, "workbench  API Test"])
def test_a_proposed_board_waits_while_an_unfamiliar_board_has_its_name(
    world: PinWorld, proposed: str
) -> None:
    world.sandbox.put_board(ApiBoard(id="sb-1", name=API_TEST))
    _approved(world, proposed, new_board=True)
    _signed_in(world)

    world.run()

    _waits_until_the_sandbox_frees_the_name(world)


def test_the_sandbox_s_own_boards_hold_no_pins(world: PinWorld) -> None:
    """Shadow posting's boards and the API test's share no name with the account's."""
    _from_csv_days(world, "Hiking Shirts")
    _approved(world)
    world.api.put_board(ApiBoard(id="b-1", name="Hiking Shirts"))
    for board_id, name in (("sb-1", "Sandbox · Hiking Shirts"), ("sb-2", API_TEST)):
        world.sandbox.put_board(ApiBoard(id=board_id, name=name))
    for environment in Environment:
        sign_in(world.workspace, environment)

    world.run()

    assert _goes_up(world)
    assert _offered(world) == ["Hiking Shirts"]


# Names kept for the sandbox


@pytest.mark.parametrize("name", ["Sandbox · Hiking Shirts", "sandbox  ·  hiking shirts"])
def test_a_production_board_named_for_the_sandbox_is_never_the_account_s(
    world: PinWorld, name: str
) -> None:
    world.api.put_board(ApiBoard(id="b-1", name="Hiking Shirts"))
    world.api.put_board(ApiBoard(id="b-2", name=name))
    saved_by_an_earlier_version(world.workspace, Board(name=name, id="b-2", vouched=True))
    _approved(world, name)
    for environment in Environment:
        sign_in(world.workspace, environment)

    world.run()

    assert (world.sent(), _offered(world)) == ([], ["Hiking Shirts"])
    assert [board.name for board in world.boards] == ["Hiking Shirts"]
    assert world.identity.own_board_names() == {"b-1": "Hiking Shirts"}
    assert "names that start with Sandbox · are for the app's test boards" in _why_held(world)


def test_no_pin_can_be_put_on_a_name_kept_for_the_sandbox(world: PinWorld) -> None:
    _approved(world)
    board = "Sandbox · Hiking Shirts"

    refused = world.replace(
        pin_id(1),
        ok=False,
        pattern="mockup",
        title="t",
        description="d",
        board=board,
        new_board="",
    )
    edited = world.client.patch(f"/api/pinterest/pins/{pin_id(1)}", json={"board": board})

    [why] = [error["message"] for error in refused["errors"] if error["field"] == "board"]
    assert "is a name for the app's test boards" in why
    assert (edited.status_code, world.pin(pin_id(1)).board) == (422, "Hiking Shirts")


@pytest.mark.parametrize("name", ["Sandbox· X", "SANDBOX·Test", "sandbox · x"])
def test_a_board_name_kept_for_the_sandbox_is_known_however_it_is_spaced(
    world: PinWorld, name: str
) -> None:
    _approved(world)
    edited = world.patch(pin_id(1), board=name)
    added = world.add(ok=False, board=name)
    world.api.put_board(ApiBoard(id="b-2", name=name))
    for environment in Environment:
        _signed_in(world, environment)
    world.run()

    known = {
        "edit": edited.status_code == 422,
        "add": "board" in fields(added["errors"]),
        "listing": _offered(world) == [],
    }
    assert known == {"edit": True, "add": True, "listing": True}


def test_a_board_renamed_to_a_kept_name_stops_being_offered(world: PinWorld) -> None:
    """Also once a pin that went up on it before is found there."""
    _approved(world)
    world.own_board("Trail Shirts", "b-2")
    world.api.put_board(ApiBoard(id="b-2", name="Sandbox · Trail Shirts"))
    for environment in Environment:
        _signed_in(world, environment)
    world.run()
    assert _offered(world) == []

    pin = make_pin(2, status="scheduled", slot_at=T0, board="Trail Shirts")
    world.store.put_pin(pin)
    world.api.put_pin(published(pin, "101", "b-2"))
    world.run(at=T0 + MINUTE)

    assert _offered(world) == []


@pytest.mark.parametrize("board_id", ["sb-1", None])
def test_a_board_nobody_vouches_for_is_never_offered_or_uploaded_to(
    world: PinWorld, board_id: str | None
) -> None:
    """Saved from the sandbox by an earlier version, or left without its id by a disconnect."""
    world.sandbox.put_board(ApiBoard(id="sb-1", name=API_TEST))
    saved_by_an_earlier_version(world.workspace, Board(name=API_TEST, id=board_id))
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
    saved_by_an_earlier_version(world.workspace, Board(name=API_TEST, id="sb-1"))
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
    assert world.boards == []


@pytest.mark.parametrize("proposed", [False, True])
def test_a_disconnect_sends_back_the_pins_of_every_board_it_drops(
    world: PinWorld, *, proposed: bool
) -> None:
    """With no board known to be the account's own, one without an id goes too."""
    saved_by_an_earlier_version(world.workspace, Board(name=API_TEST))
    _approved(world, API_TEST, new_board=proposed)

    disconnect_workspace(world.workspace, now=T0)
    world.run()

    assert (world.sent(), world.boards) == ([], [])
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
    kept = [(board.name, board.id, board.vouched) for board in world.boards]
    assert kept == [("Hiking Shirts", None, True), ("Trail Shirts", None, True)]
    assert (world.sent(), world.pin(pin_id(1)).status) == ([], "approved")
    assert "Run naturally-inked-workbench pinterest auth on the PC" in _why_held(world)

    sign_in(world.workspace)
    world.run(at=T0 + MINUTE)
    assert _goes_up(world)


def test_a_board_the_seller_proposes_goes_up_as_new(world: PinWorld) -> None:
    """Whatever else is unresolved: the CSV makes it."""
    saved_by_an_earlier_version(world.workspace, Board(name=API_TEST, id="sb-1"))
    _approved(world, "Trail Shirts", new_board=True)

    world.run()

    assert _goes_up(world)
