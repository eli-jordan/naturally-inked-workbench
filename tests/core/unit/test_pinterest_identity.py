"""``core/pinterest/identity.py``: whose a board or pin on Pinterest is, and which board name holds
a pin (ADR-0082; pinterest-architecture technical design, *PR 1: account identity*)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from etsy_listings.core.clients.pinterest import ApiBoard, ApiPin
from etsy_listings.core.pinterest.forgetting import forget_pinterest
from etsy_listings.core.pinterest.identity import AccountBoards, AccountIdentity, SignIns
from etsy_listings.core.pinterest.model import Board
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest import (
    PREPARE,
    boards_on_record,
    make_pin,
    saved_by_an_earlier_version,
)

NOW = PREPARE
DAY = timedelta(days=1)
HIKING, TRAIL = ApiBoard(id="b-1", name="Hiking Shirts"), ApiBoard(id="b-2", name="Trail Shirts")
ONLY_PRODUCTION = SignIns(production=True, sandbox=False)


@pytest.fixture
def identity(ws: Workspace) -> AccountIdentity:
    return AccountIdentity(ws)


def _reads(identity: AccountIdentity, *listed: ApiBoard, sandbox: bool = False) -> AccountBoards:
    """A full read of the account's boards, kept. ``sandbox``: it was listed just after."""
    boards = identity.saw_account(listed, sandbox_listed_after=sandbox, now=NOW)
    identity.keep_boards(boards, now=NOW)
    return boards


def _offered(identity: AccountIdentity) -> list[str]:
    return [board.name for board in identity.offerable()]


def _why(
    identity: AccountIdentity, board: str, *, new: bool = False, on: SignIns = ONLY_PRODUCTION
) -> str | None:
    return identity.upload_check(on).why_held(make_pin(board=board, new_board=new))


# Whose a board is


def test_a_board_is_the_account_s_only_once_a_later_sandbox_listing_lacks_it(
    identity: AccountIdentity,
) -> None:
    identity.saw_sandbox({}, [], now=NOW)  # before the account's list, so it tells nothing
    assert identity.needs_sandbox([HIKING])
    assert _reads(identity, HIKING) == AccountBoards(own=(), unplaced=(HIKING,))
    assert (_offered(identity), identity.own_board_names()) == ([], {})

    assert _reads(identity, HIKING, sandbox=True) == AccountBoards(own=(HIKING,))
    assert (_offered(identity), identity.own_board_names()) == (
        ["Hiking Shirts"],
        {"b-1": HIKING.name},
    )
    assert not identity.needs_sandbox([HIKING])


def test_a_known_board_stays_the_account_s_while_the_sandbox_can_t_be_listed(
    identity: AccountIdentity,
) -> None:
    identity.made_board(HIKING, now=NOW)

    assert _reads(identity, HIKING, TRAIL) == AccountBoards(own=(HIKING,), unplaced=(TRAIL,))
    assert _offered(identity) == ["Hiking Shirts"]


def test_a_sandbox_board_is_in_neither_part_of_the_account_s_list(
    identity: AccountIdentity,
) -> None:
    identity.saw_sandbox({"b-2": "Trail Shirts"}, [], now=NOW)

    assert not identity.needs_sandbox([TRAIL])
    assert _reads(identity, TRAIL) == AccountBoards(own=())


def test_a_vouched_name_the_account_lists_once_is_its_own(identity: AccountIdentity) -> None:
    identity.vouch("Hiking Shirts")
    assert _offered(identity) == []

    listed = ApiBoard(id="b-1", name="hiking  shirts")
    assert _reads(identity, listed) == AccountBoards(own=(listed,))


def test_a_vouched_name_listed_twice_doesn_t_tell_which_is_the_account_s(
    identity: AccountIdentity,
) -> None:
    identity.vouch("Hiking Shirts")
    twice = (HIKING, ApiBoard(id="b-9", name="Hiking Shirts"))

    assert _reads(identity, *twice) == AccountBoards(own=(), unplaced=twice)
    assert [board.vouched for board in identity.lasting()] == [True]


def test_a_vouched_name_the_sandbox_has_too_isn_t_enough(identity: AccountIdentity) -> None:
    identity.vouch("Hiking Shirts")
    identity.made_sandbox_board("hiking shirts", "sb-1", now=NOW)

    assert _reads(identity, HIKING) == AccountBoards(own=(), unplaced=(HIKING,))


def test_a_renamed_board_stays_the_account_s_unless_its_new_name_is_kept(
    identity: AccountIdentity,
) -> None:
    identity.made_board(HIKING, now=NOW)
    renamed = ApiBoard(id="b-1", name="Camping Shirts")
    assert _reads(identity, renamed) == AccountBoards(own=(renamed,))
    assert _offered(identity) == ["Camping Shirts"]

    kept = ApiBoard(id="b-1", name="SANDBOX·Camping")
    assert identity.saw_account([kept], sandbox_listed_after=False, now=NOW) == AccountBoards(())
    assert (_offered(identity), identity.own_board_names()) == ([], {})


def test_of_two_boards_with_one_name_the_first_is_kept(identity: AccountIdentity) -> None:
    _reads(identity, HIKING, ApiBoard(id="b-9", name="Hiking Shirts"), sandbox=True)

    assert [(board.name, board.id) for board in identity.offerable()] == [("Hiking Shirts", "b-1")]


def test_a_board_saved_from_the_sandbox_is_dropped_and_the_boards_read_again(
    ws: Workspace, identity: AccountIdentity
) -> None:
    _reads(identity, HIKING, sandbox=True)
    assert not identity.repair()
    assert not identity.boards_are_due(sandbox_readable=True, now=NOW)

    identity.made_in_sandbox(boards={"sb-1": "Trail Shirts"}, now=NOW)
    wrong = (Board(name="Trail Shirts", id="sb-1"), Board(name="Sandbox· X", vouched=True))
    saved_by_an_earlier_version(ws, *wrong)

    assert identity.repair()
    assert [board.name for board in boards_on_record(ws)] == ["Hiking Shirts"]
    assert identity.boards_are_due(sandbox_readable=False, now=NOW)


# The sandbox's own


def test_the_twin_in_use_is_kept_when_the_sandbox_has_two(identity: AccountIdentity) -> None:
    name = "Sandbox · Hiking Shirts"
    identity.saw_sandbox({"sb-1": name, "sb-2": name}, [], now=NOW)
    assert identity.twin("hiking shirts") == "sb-1"

    identity.made_sandbox_board(name, "sb-2", now=NOW)
    identity.saw_sandbox({"sb-1": name, "sb-2": name}, [], now=NOW)
    assert identity.twin("Hiking Shirts") == "sb-2"

    identity.saw_sandbox({"sb-1": name, "sb-2": "Old test"}, [], now=NOW)
    assert identity.twin("Hiking Shirts") == "sb-1"
    identity.saw_sandbox({}, [], now=NOW)
    assert identity.twin("Hiking Shirts") is None


def test_a_pin_is_the_sandbox_s_by_its_own_id_or_its_board_s(identity: AccountIdentity) -> None:
    identity.saw_sandbox({"sb-1": "Hiking Shirts"}, ["901"], now=NOW)
    identity.made_in_sandbox(pins=["902"], now=NOW)
    ours = ApiPin(id="101", board_id="b-1")
    listed = [
        ApiPin(id="901", board_id="b-1"),
        ApiPin(id="902"),
        ApiPin(id="903", board_id="sb-1"),
        ours,
    ]

    assert identity.own_pins(listed) == [ours]
    assert identity.sandbox_pin_ids() == {"901", "902"}


def test_a_name_only_the_sandbox_has_had_isn_t_the_account_s(identity: AccountIdentity) -> None:
    identity.saw_sandbox({"sb-1": "Hiking Shirts", "sb-2": "Old test"}, [], now=NOW)
    identity.saw_sandbox({}, [], now=NOW)
    identity.made_board(HIKING, now=NOW)

    assert identity.sandbox_only_names() == {"Old test"}


# Which name holds a pin


def test_an_offerable_board_or_an_unknown_proposal_lets_a_pin_up(
    identity: AccountIdentity,
) -> None:
    _reads(identity, HIKING, sandbox=True)

    assert _why(identity, "Hiking Shirts") is None
    assert _why(identity, "Trail Shirts", new=True) is None
    held = _why(identity, "hiking shirts")
    assert held is not None
    assert "can't tell whether the board hiking shirts is yours" in held


def test_an_unplaced_board_holds_its_name_whatever_else_has_it(
    identity: AccountIdentity,
) -> None:
    identity.made_board(HIKING, now=NOW)
    _reads(identity, HIKING, ApiBoard(id="b-9", name="HIKING  shirts"))
    for name, new in (("Hiking Shirts", False), ("hiking shirts", True)):
        held = _why(identity, name, new=new)
        assert held is not None
        assert "--sandbox-only" in held
    assert _offered(identity) == ["Hiking Shirts"]

    identity.saw_sandbox({"b-9": "Old test"}, [], now=NOW)
    assert _why(identity, "Hiking Shirts") is None


def test_the_reasons_come_in_order(identity: AccountIdentity) -> None:
    """A kept name before a sandbox board's, and that before one nobody has placed."""
    _reads(identity, HIKING)
    identity.made_sandbox_board("Hiking Shirts", "sb-1", now=NOW)
    identity.made_sandbox_board("Sandbox · X", "sb-2", now=NOW)

    kept, both = _why(identity, "sandbox· x"), _why(identity, "hiking shirts", new=True)

    assert kept is not None
    assert "names that start with Sandbox ·" in kept
    assert both is not None
    assert "sandbox has a board named hiking shirts too" in both


@pytest.mark.parametrize(
    ("on", "words"),
    [
        (
            SignIns(production=False, sandbox=True),
            "Run naturally-inked-workbench pinterest auth on the PC",
        ),
        (SignIns(production=True, sandbox=True), "The app is checking the board"),
        (ONLY_PRODUCTION, "auth --sandbox-only"),
    ],
)
def test_what_a_board_waits_for_depends_on_the_sign_ins(
    identity: AccountIdentity, on: SignIns, words: str
) -> None:
    _reads(identity, HIKING)

    held = _why(identity, "Hiking Shirts", new=True, on=on)

    assert held is not None
    assert words in held


def test_a_board_waits_to_be_read_before_the_sandbox_is_asked_for(
    identity: AccountIdentity,
) -> None:
    identity.vouch("Hiking Shirts")

    held = _why(identity, "Hiking Shirts")

    assert held == "The app is checking the board Hiking Shirts on Pinterest first"


# When the boards are read again


def test_an_unplaced_board_keeps_them_due_daily_or_at_once_with_the_sandbox(
    identity: AccountIdentity,
) -> None:
    _reads(identity, HIKING, sandbox=True)
    assert not identity.boards_are_due(sandbox_readable=True, now=NOW + DAY)

    # A read for the publish check alone, which keeps no boards.
    identity.saw_account([HIKING, TRAIL], sandbox_listed_after=False, now=NOW)

    assert identity.boards_are_due(sandbox_readable=True, now=NOW)
    assert not identity.boards_are_due(sandbox_readable=False, now=NOW + DAY / 2)
    assert identity.boards_are_due(sandbox_readable=False, now=NOW + DAY)


# A disconnect


def test_a_disconnect_leaves_the_account_s_boards_by_name_and_the_sandbox_s_ids(
    ws: Workspace, identity: AccountIdentity
) -> None:
    identity.vouch("Camping Shirts")
    identity.made_board(HIKING, now=NOW)
    saved_by_an_earlier_version(ws, Board(name="Old Board"))
    identity.saw_account([HIKING, TRAIL], sandbox_listed_after=False, now=NOW)
    identity.made_sandbox_board("Sandbox · Hiking Shirts", "sb-1", now=NOW)
    identity.made_in_sandbox(pins=["901"], now=NOW)
    lasting = identity.lasting()
    assert identity.fleeting_names() == {"Old Board"}

    forget_pinterest(ws)

    assert boards_on_record(ws) == lasting
    assert [(b.name, b.id, b.vouched) for b in lasting] == [
        ("Camping Shirts", None, True),
        ("Hiking Shirts", None, True),
    ]
    assert (identity.own_board_names(), _offered(identity)) == ({}, [])
    assert _why(identity, "Trail Shirts", new=True) is None
    assert identity.twin("Hiking Shirts") == "sb-1"
    assert identity.sandbox_pin_ids() == {"901"}
