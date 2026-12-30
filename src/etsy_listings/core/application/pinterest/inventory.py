"""Listing what the account and the sandbox have, and changing pins to match (technical design,
*Sandbox pins in production lists*; ADR-0082). Whose a board or pin is,
:class:`~etsy_listings.core.pinterest.identity.AccountIdentity` says: every reader of the
account's lists goes through :class:`Production`, which leaves out what is the sandbox's."""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.clients.pinterest import (
    ApiPin,
    Environment,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
)
from etsy_listings.core.pinterest import inventory_state
from etsy_listings.core.pinterest.identity import AccountBoards, AccountIdentity, SignIns
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.model import Pin, PinStatus, moved
from etsy_listings.core.pinterest.store import PINNED, PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

_READING_LOCK = threading.Lock()


def read_sandbox(workspace: Workspace, client: PinterestClient, *, now: datetime) -> list[ApiPin]:
    """The sandbox's pins. Every one of them, and every board, is kept out of the account's own
    from now on."""
    if client.environment is not Environment.SANDBOX:
        raise ValueError("only the sandbox lists nothing but its own")
    with _READING_LOCK:
        writes = inventory_state.read(workspace).writes
        boards = {board.id: board.name for board in client.boards()}
        pins = client.pins()
        identity = AccountIdentity(workspace)
        identity.saw_sandbox(boards, [pin.id for pin in pins], now=now)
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


def sign_ins(connection: PinterestConnection) -> SignIns:
    return SignIns(
        production=connection.can_read(Environment.PRODUCTION),
        sandbox=connection.can_read(Environment.SANDBOX),
    )


class Production:
    """The account's own boards and pins."""

    def __init__(
        self, workspace: Workspace, connection: PinterestConnection, *, now: datetime
    ) -> None:
        self._workspace = workspace
        self._connection = connection
        self._now = now
        self._identity = AccountIdentity(workspace)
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

    def boards(self) -> AccountBoards:
        listed = self._client.boards()
        # The sandbox is listed second, so that it has every board the first list got from it.
        placed = self._identity.needs_sandbox(listed) and self._list_sandbox()
        with self.committing():
            return self._identity.saw_account(listed, sandbox_listed_after=placed, now=self._now)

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
        :meth:`AccountIdentity.own_board_names` may still be."""
        return self._identity.own_pins(self._client.pins(since=since))


def repair_locked(workspace: Workspace) -> None:
    """Undoes what was saved from a sandbox object before its id was known: its board is
    forgotten, and a pin linked to it is looked for again."""
    store, identity = PinterestStore(workspace), AccountIdentity(workspace)
    if identity.repair():
        _log.warning("a board of Pinterest's sandbox was saved as the account's")
    for pin in store.pins_linked_to(identity.sandbox_pin_ids()):
        _log.warning("pin %s was linked to a copy in Pinterest's sandbox", pin.id)
        unlinked: dict[str, object] = {
            "status": "scheduled",
            "pinterest_id": None,
            "id_verified": False,
            "url": None,
            "checks": 0,
        }
        if pin.dispatch is not None:  # the seller chose the copy
            unlinked["dispatch"] = pin.dispatch.model_copy(update={"chosen": None})
        store.put_pin(pin.model_copy(update=unlinked))
        week = store.week(pin.week_id)
        if week is not None and week.status == "done":
            store.put_week(week.model_copy(update={"status": "running"}))


_OPEN: Final[tuple[PinStatus, ...]] = ("pending", "approved", "skipped")


def save_boards_locked(workspace: Workspace, listed: AccountBoards, *, now: datetime) -> None:
    """The account's boards as a full read of them found them, and each pin not yet posted
    proposing its board as a new one, or not, to match."""
    store = PinterestStore(workspace)
    AccountIdentity(workspace).keep_boards(listed, now=now)
    settle_new_boards_locked(workspace)
    names = {board.name for board in (*listed.own, *listed.unplaced)}
    attempts = PostingLedger(workspace).open(Environment.PRODUCTION)
    sent = {attempt.pin.id for attempt in attempts}
    free = [pin for pin in store.pins_with(_OPEN) if pin.id not in sent]
    for pin in without_sandbox_boards_locked(workspace, free):
        if not pin.new_board and pin.board not in names:
            store.put_pin(pin.model_copy(update={"new_board": True}))


def settle_new_boards_locked(workspace: Workspace) -> None:
    """Pins proposing a board that the account has now no longer propose it."""
    store = PinterestStore(workspace)
    names = {board.name for board in AccountIdentity(workspace).offerable()}
    for pin in store.pins_with((*_OPEN, *PINNED)):
        if pin.new_board and pin.board in names:
            store.put_pin(pin.model_copy(update={"new_board": False}))


def without_sandbox_boards_locked(workspace: Workspace, pins: Sequence[Pin]) -> list[Pin]:
    """``pins`` less those the seller approved for a board that only the sandbox has: each goes
    back to review, proposing it as a new one."""
    store = PinterestStore(workspace)
    astray = AccountIdentity(workspace).sandbox_only_names()
    kept = []
    for pin in pins:
        if pin.status != "approved" or pin.new_board or pin.board not in astray:
            kept.append(pin)
        else:
            store.put_pin(moved(pin, "pending").model_copy(update={"new_board": True}))
    return kept
