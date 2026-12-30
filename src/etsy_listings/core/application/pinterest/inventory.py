"""What is the account's own on Pinterest (technical design, *Sandbox pins in production lists*;
ADR-0082).

Production's lists have the sandbox's boards and pins too, under the same names and with nothing
that says so, while the sandbox lists only its own. So the app keeps the id of everything the
sandbox has ever listed, and every reader of the account's lists goes through :class:`Production`,
which leaves those out. The sandbox boards the app makes have a prefix of their own
(:data:`SANDBOX_PREFIX`), so a bulk CSV, which names its boards, can't mean one of them.

A board the app hasn't met is the account's own only once the sandbox, listed after it was seen,
doesn't have it; or, while the sandbox can't be listed, once production has it under a name that is
vouched for (:attr:`Board.vouched`) and no sandbox board on record shares. A sandbox pin is always
on a sandbox board, so its board tells what a pin is."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    ApiPin,
    Environment,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
    is_sandbox_name,
)
from etsy_listings.core.pinterest import inventory_state
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.model import Board, Pin, PinStatus, moved, same_words
from etsy_listings.core.pinterest.store import PINNED, PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

_READING = threading.Lock()


def read_sandbox(workspace: Workspace, client: PinterestClient, *, now: datetime) -> list[ApiPin]:
    """The sandbox's pins. Every one of them, and every board, is kept out of the account's own
    from now on."""
    if client.environment is not Environment.SANDBOX:
        raise ValueError("only the sandbox lists nothing but its own")
    with _READING:
        writes = inventory_state.read(workspace).writes
        boards = {board.id: board.name for board in client.boards()}
        pins = client.pins()
        store = PinterestStore(workspace)
        store.exclude(boards=boards, pins=[pin.id for pin in pins], now=now)
        store.keep_sandbox_boards(boards, now=now)
        inventory_state.sandbox_read(workspace, writes, now=now)
        return pins


def refresh_sandbox(
    workspace: Workspace, connection: PinterestConnection, *, now: datetime
) -> None:
    """:func:`read_sandbox` when something was sent since the last time, or a day has passed.
    Without a working sandbox sign-in nothing is made there either, so the ids on record stand."""
    stale = inventory_state.read(workspace).is_stale(now)
    if stale and connection.can_read(Environment.SANDBOX):
        read_sandbox(workspace, connection.client(Environment.SANDBOX), now=now)


@dataclass(frozen=True)
class Boards:
    """The account's list of boards, without those known to be the sandbox's or named as one."""

    own: Sequence[ApiBoard]
    unsure: Sequence[ApiBoard] = ()
    """Those that may be the sandbox's, which can't be listed: nothing may be taken from them."""


class Production:
    """The account's own boards and pins."""

    def __init__(
        self, workspace: Workspace, connection: PinterestConnection, *, now: datetime
    ) -> None:
        self._workspace = workspace
        self._connection = connection
        self._now = now
        self._store = PinterestStore(workspace)
        self._client = connection.client(Environment.PRODUCTION)

    def committing(self) -> AbstractContextManager[None]:
        """Held while what was read is saved: refused once the sign-in it was read with has
        ended."""
        return self._client.committing()

    def refresh_exclusions(self) -> None:
        """Before the numbers are read. They are asked for verified ids alone, so a sandbox that
        can't be listed is no reason to go without."""
        try:
            refresh_sandbox(self._workspace, self._connection, now=self._now)
        except (PinterestError, PinterestAuthError) as exc:
            _log.warning("couldn't list the sandbox before reading the numbers: %s", exc)

    def boards(self) -> Boards:
        listed = _without_sandbox_names(self._client.boards())
        known = self._store.own_boards().keys()
        met = known | self._store.sandbox_board_ids()
        # The sandbox is listed second, so that it has every board the first list got from it.
        told_apart = all(board.id in met for board in listed) or self._list_sandbox()
        sandbox = self._store.sandbox_board_ids()
        rest = [board for board in listed if board.id not in sandbox]
        vouched = frozenset() if told_apart else self._vouched(rest)
        own = [b for b in rest if told_apart or b.id in known or b.id in vouched]
        with self.committing():
            self._store.put_own_boards({board.id: board.name for board in own}, now=self._now)
        return Boards(own, [board for board in rest if board not in own])

    def _vouched(self, listed: Sequence[ApiBoard]) -> frozenset[str]:
        """The ids production has under a vouched name. A name listed twice, or that a sandbox
        board has too, doesn't tell which is the account's."""
        sandbox = self._store.sandbox_boards()
        found = set()
        for name in (board.name for board in self._store.boards() if board.vouched):
            alike = [board.id for board in listed if same_words(board.name, name)]
            if len(alike) == 1 and not any(same_words(name, other) for other in sandbox):
                found.add(alike[0])
        return frozenset(found)

    def _list_sandbox(self) -> bool:
        if not self._connection.may_check(Environment.SANDBOX, now=self._now):
            return False
        try:
            client = self._connection.client(Environment.SANDBOX)
            read_sandbox(self._workspace, client, now=self._now)
        except (PinterestError, PinterestAuthError) as exc:
            _log.warning("couldn't tell the sandbox's boards from the account's: %s", exc)
            return False
        return True

    def pins(self, *, since: datetime) -> list[ApiPin]:
        """Without those known to be the sandbox's. One on a board that isn't in
        :meth:`PinterestStore.own_boards` may still be."""
        return own_pins(self._store, self._client.pins(since=since))


def _without_sandbox_names(listed: Iterable[ApiBoard]) -> list[ApiBoard]:
    return [board for board in listed if not is_sandbox_name(board.name)]


def own_pins(store: PinterestStore, listed: Iterable[ApiPin]) -> list[ApiPin]:
    """``listed`` without the pins now known to be the sandbox's."""
    pins, boards = store.sandbox_pin_ids(), store.sandbox_board_ids()
    return [pin for pin in listed if pin.id not in pins and pin.board_id not in boards]


def repair_locked(workspace: Workspace) -> None:
    """Undoes what was saved from a sandbox object before its id was known: its board is
    forgotten, and a pin linked to it is looked for again."""
    store = PinterestStore(workspace)
    if store.drop_sandbox_boards():
        _log.warning("a board of Pinterest's sandbox was saved as the account's")
        inventory_state.set_boards_due(workspace)
    for pin in store.sandbox_posted():
        _log.warning("pin %s was linked to a copy in Pinterest's sandbox", pin.id)
        unlinked = {
            "status": "scheduled",
            "pinterest_id": None,
            "id_verified": False,
            "url": None,
            "checks": 0,
        }
        store.put_pin(pin.model_copy(update=unlinked))
        week = store.week(pin.week_id)
        if week is not None and week.status == "done":
            store.put_week(week.model_copy(update={"status": "running"}))


_OPEN: Final[tuple[PinStatus, ...]] = ("pending", "approved", "skipped")


def save_boards_locked(workspace: Workspace, listed: Boards, *, now: datetime) -> None:
    """The account's boards as a full read of them found them, and each pin not yet posted
    proposing its board as a new one, or not, to match. A board already held that can't be told
    apart yet is kept as it was, and the boards stay due."""
    store = PinterestStore(workspace)
    held = store.boards()
    seen = [seen_board(held, board.id, board.name, now) for board in listed.own]
    unsure = {board.name for board in listed.unsure}
    store.replace_boards([*seen, *(board for board in held if board.name in unsure)])
    settle_new_boards(store)
    names = {board.name for board in store.boards()} | unsure
    claims = PostingLedger(workspace).claims(Environment.PRODUCTION)
    sent = {claim.pin.id for claim in claims}
    free = [pin for pin in store.pins_with(_OPEN) if pin.id not in sent]
    for pin in without_sandbox_boards_locked(store, free):
        if not pin.new_board and pin.board not in names:
            store.put_pin(pin.model_copy(update={"new_board": True}))
    inventory_state.boards_read(workspace, due=bool(listed.unsure), now=now)


NOT_TOLD_APART: Final = (
    "The app can't tell whether the board {name} is yours or the sandbox's. "
    "Run etsy-listings pinterest auth --sandbox-only on the PC"
)
_TWO_OF_A_NAME: Final = (
    "Pinterest's sandbox has a board named {name} too, so the pin could go up on the wrong one. "
    "Choose another board"
)
KEPT_NAME: Final = (
    "{name} can't be used: names that start with Sandbox · are for the app's test boards. "
    "Choose another board"
)
_NOT_READ: Final = (
    "The app must find the board {name} on Pinterest first. "
    "Run etsy-listings pinterest auth on the PC"
)
_READING_BOARDS: Final = "The app is checking the board {name} on Pinterest first"


class BoardCheck:
    """Which pins may go up on their board: one that the account is known to have, or one the
    seller proposes as new. Any other may be a sandbox board saved as the account's, so its pins
    are held until the app has read the account's boards and can tell. So are those on a name that
    a sandbox board has too, even once the ids tell the two apart: a CSV has only the name."""

    def __init__(self, workspace: Workspace, connection: PinterestConnection) -> None:
        self._connection = connection
        store = PinterestStore(workspace)
        self._own = frozenset(board.name for board in store.verified_boards())
        self._unresolved = frozenset(board.name for board in store.boards()) - self._own
        self._sandbox = store.sandbox_boards()
        self._read = inventory_state.read(workspace).boards_read_at is not None

    def holds(self, pin: Pin) -> bool:
        if is_sandbox_name(pin.board) or self._in_sandbox(pin.board):
            return True
        if pin.board in self._own:
            return False
        return not pin.new_board or pin.board in self._unresolved

    def why(self, name: str) -> str:
        """Why a pin on the board is held, and what the seller can do about it."""
        if is_sandbox_name(name):
            words = KEPT_NAME
        elif self._in_sandbox(name):
            words = _TWO_OF_A_NAME
        elif not self._connection.can_read(Environment.PRODUCTION):
            words = _NOT_READ
        elif not self._read or self._connection.can_read(Environment.SANDBOX):
            words = _READING_BOARDS
        else:
            words = NOT_TOLD_APART
        return words.format(name=name)

    def _in_sandbox(self, name: str) -> bool:
        return any(same_words(name, other) for other in self._sandbox)


def boards_are_due(workspace: Workspace, *, sandbox_read: bool, now: datetime) -> bool:
    """The account's boards must be read again before anything goes up on them. While the sandbox
    can't be listed another read tells no more than the last, so then once a day does."""
    state, store = inventory_state.read(workspace), PinterestStore(workspace)
    if not state.boards_due and len(store.verified_boards()) == len(store.boards()):
        return False
    last = state.boards_read_at
    return sandbox_read or last is None or now >= last + inventory_state.EVERY


def seen_board(known: Sequence[Board], board_id: str, name: str, now: datetime) -> Board:
    held = next((board for board in known if board.name == name), Board(name=name))
    return held.model_copy(update={"id": board_id, "seen_at": now})


def settle_new_boards(store: PinterestStore) -> None:
    """Pins proposing a board that the account has now no longer propose it."""
    names = {board.name for board in store.verified_boards()}
    for pin in store.pins_with((*_OPEN, *PINNED)):
        if pin.new_board and pin.board in names:
            store.put_pin(pin.model_copy(update={"new_board": False}))


def without_sandbox_boards_locked(store: PinterestStore, pins: Sequence[Pin]) -> list[Pin]:
    """``pins`` less those the seller approved for a board that only the sandbox has: each goes
    back to review, proposing it as a new one."""
    names = {board.name for board in store.boards()}
    astray = store.sandbox_board_names() - names
    kept = []
    for pin in pins:
        if pin.status != "approved" or pin.new_board or pin.board not in astray:
            kept.append(pin)
        else:
            store.put_pin(moved(pin, "pending").model_copy(update={"new_board": True}))
    return kept
