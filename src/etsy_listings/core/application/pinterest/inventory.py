"""Listing the sandbox, and changing pins to match whose each board and pin is (technical design,
*Sandbox pins in production lists*; ADR-0082). That,
:class:`~etsy_listings.core.pinterest.identity.AccountIdentity` says. The account's lists are read
in ``lookup.py`` alone."""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from datetime import datetime
from typing import Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.clients.pinterest import ApiPin, Environment, PinterestClient
from etsy_listings.core.pinterest import inventory_state, lifecycle
from etsy_listings.core.pinterest.identity import AccountBoards, AccountIdentity, SignIns
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.model import Pin, PinStatus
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


def sign_ins(connection: PinterestConnection) -> SignIns:
    return SignIns(
        production=connection.can_read(Environment.PRODUCTION),
        sandbox=connection.can_read(Environment.SANDBOX),
    )


def repair_locked(workspace: Workspace) -> None:
    """Undoes what was saved from a sandbox object before its id was known: its board is
    forgotten, and a pin linked to it is looked for again."""
    store, identity = PinterestStore(workspace), AccountIdentity(workspace)
    if identity.repair():
        _log.warning("a board of Pinterest's sandbox was saved as the account's")
    for pin in store.pins_linked_to(identity.sandbox_pin_ids()):
        _log.warning("pin %s was linked to a copy in Pinterest's sandbox", pin.id)
        store.put_pin(lifecycle.unlinked(pin))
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
            store.put_pin(lifecycle.back_to_review(pin, proposing_board=True))
    return kept
