"""What is the account's own on Pinterest (technical design, *Sandbox pins in production lists*;
ADR-0082).

Production's lists have the sandbox's boards and pins too, under the same names and with nothing
that says so, while the sandbox lists only its own. So the app keeps the id of everything the
sandbox has ever listed, and every reader of the account's lists goes through :class:`Production`,
which leaves those out."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Sequence
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    ApiPin,
    Environment,
    PinterestAuthError,
    PinterestClient,
)
from etsy_listings.core.pinterest import inventory_state
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.model import Board, Pin, PinStatus, moved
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


class Production:
    """The account's own boards and pins. The sandbox is listed first when it has to be, and a
    :class:`PinterestError` there is raised: what isn't known to be the account's isn't read."""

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
        """Before anything of the account's is read."""
        try:
            refresh_sandbox(self._workspace, self._connection, now=self._now)
        except PinterestAuthError as exc:
            _log.warning("the sandbox can't be listed until the seller signs in: %s", exc)

    def boards(self) -> list[ApiBoard]:
        self.refresh_exclusions()
        # Filtered after the listing: a copy made meanwhile is on record by now.
        listed = self._client.boards()
        sandbox = self._store.sandbox_board_ids()
        return [board for board in listed if board.id not in sandbox]

    def pins(self, *, since: datetime) -> list[ApiPin]:
        self.refresh_exclusions()
        return own_pins(self._store, self._client.pins(since=since))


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
        inventory_state.set_boards_due(workspace, due=True)
    for pin in store.sandbox_posted():
        _log.warning("pin %s was linked to a copy in Pinterest's sandbox", pin.id)
        unlinked = {"status": "scheduled", "pinterest_id": None, "url": None, "checks": 0}
        store.put_pin(pin.model_copy(update=unlinked))
        week = store.week(pin.week_id)
        if week is not None and week.status == "done":
            store.put_week(week.model_copy(update={"status": "running"}))


_OPEN: Final[tuple[PinStatus, ...]] = ("pending", "approved", "skipped")


def save_boards_locked(workspace: Workspace, listed: Sequence[ApiBoard], *, now: datetime) -> None:
    """The account's boards as a full read of them found them, and each pin not yet posted
    proposing its board as a new one, or not, to match."""
    store = PinterestStore(workspace)
    held = store.boards()
    store.replace_boards([seen_board(held, board.id, board.name, now) for board in listed])
    settle_new_boards(store)
    names = {board.name for board in store.boards()}
    claims = PostingLedger(workspace).claims(Environment.PRODUCTION)
    sent = {claim.pin.id for claim in claims}
    free = [pin for pin in store.pins_with(_OPEN) if pin.id not in sent]
    for pin in without_sandbox_boards_locked(store, free):
        if not pin.new_board and pin.board not in names:
            store.put_pin(pin.model_copy(update={"new_board": True}))
    inventory_state.set_boards_due(workspace, due=False)


def seen_board(known: Sequence[Board], board_id: str, name: str, now: datetime) -> Board:
    held = next((board for board in known if board.name == name), Board(name=name))
    return held.model_copy(update={"id": board_id, "seen_at": now})


def settle_new_boards(store: PinterestStore) -> None:
    """Pins proposing a board that exists now no longer propose it."""
    names = {board.name for board in store.boards()}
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
