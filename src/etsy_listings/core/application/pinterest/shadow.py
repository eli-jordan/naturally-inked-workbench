"""Shadow posting (D5, ADR-0082; technical design, *Shadow posting*): for the days
``pinterest.yaml`` gives, the app also makes each approved pin in Pinterest's sandbox at its slot
time, which shows whether it could post by itself.

Each copy is owed from the pin's approval, in ``pinterest_shadow``, until it is made or refused:
a slot the app missed is caught up on, and stays on record as late."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Final

from etsy_listings.core.application.pinterest.config import read_shadow
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.creating import ClaimedError, Clock
from etsy_listings.core.application.pinterest.inventory import refresh_sandbox
from etsy_listings.core.application.pinterest.posting import TOO_LATE
from etsy_listings.core.application.pinterest.sandbox import make_copy, settle_copies
from etsy_listings.core.clients.pinterest import (
    Environment,
    PinterestAuthError,
    PinterestError,
)
from etsy_listings.core.config.pinterest import ShadowSettings
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.model import Pin, PinStatus, SandboxTest, ShadowCopy
from etsy_listings.core.pinterest.slots import eastern_day
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

BATCH: Final = 5
"""Copies made in one run at most, so catching up leaves calls and time for the next slot."""
_NO_SIGN_IN: Final = "The sandbox needed a sign-in"
_BEFORE_DISCONNECT: Final = "Pinterest was disconnected"
_OWED: Final[tuple[PinStatus, ...]] = ("approved", "uploading", "scheduled", "posted", "dropped")


def run_shadow(workspace: Workspace, connection: PinterestConnection, *, clock: Clock) -> None:
    """Settles the creates that had no answer, then makes the copies whose time has come."""
    shadow = read_shadow(workspace)
    if not connection.may_check(Environment.SANDBOX, now=clock()):
        _keep_owed(workspace, shadow)
        if not connection.can_read(Environment.SANDBOX):
            _note_overdue(workspace, clock())
        return
    try:
        settle_copies(workspace, connection, clock=clock)
        refresh_sandbox(workspace, connection, now=clock())
        _keep_owed(workspace, shadow)
        if shadow.start is not None:
            _make_due(workspace, connection, clock)
            refresh_sandbox(workspace, connection, now=clock())
    except PinterestAuthError as exc:
        _log.warning("shadow posting waits for a sign-in: %s", exc)
    except PinterestError as exc:
        connection.hold(Environment.SANDBOX, now=clock())
        _log.warning("shadow posting waits: %s", exc)


def _keep_owed(workspace: Workspace, shadow: ShadowSettings) -> None:
    """The copies owed, as the pins and the copies made are now: one whose pin lost its approval
    or its day is cancelled. The window's end cancels none, as its last slots may still be caught
    up on; without a window none is owed, but nothing is forgotten."""
    if shadow.start is None:
        return
    store, ledger = PinterestStore(workspace), PostingLedger(workspace)
    held = {copy.pin.id: copy for copy in ledger.copies()}
    owed = {pin.id: pin for pin in store.pins_with(_OWED) if _is_owed(pin, shadow)}
    waiting = {pin_id: copy for pin_id, copy in held.items() if copy.state == "waiting"}
    for pin_id in waiting.keys() | (owed.keys() - held.keys()):
        if (pin := owed.get(pin_id)) is None:
            ledger.cancel_copy(pin_id)
        elif (copy := _current(store, pin, waiting.get(pin_id))) != waiting.get(pin_id):
            ledger.put_copy(copy)


def _is_owed(pin: Pin, shadow: ShadowSettings) -> bool:
    if pin.slot_at is None or pin.posted_early or not shadow.covers(eastern_day(pin.slot_at)):
        return False
    return pin.status != "dropped" or pin.error == TOO_LATE


def _current(store: PinterestStore, pin: Pin, held: ShadowCopy | None) -> ShadowCopy:
    assert pin.slot_at is not None
    missed = None if held is None else held.missed
    copy = ShadowCopy(pin=pin, slot_at=pin.slot_at, missed=missed)
    tests = store.sandbox_tests(pin.id)
    if (made := next((test for test in tests if test.kind == "shadow"), None)) is not None:
        return _finished(copy, made)
    if "shadow" in store.sandbox_kinds(pin.id):
        return copy.model_copy(update={"state": "made", "missed": _BEFORE_DISCONNECT})
    by_hand = (test for test in tests if test.status == "made" and test.revision == pin.revision)
    if (made := next(by_hand, None)) is not None:
        return _finished(copy, made)
    return copy


def _finished(copy: ShadowCopy, test: SandboxTest) -> ShadowCopy:
    update = {
        "state": test.status,
        "finished_at": test.created_at,
        "by_hand": test.kind == "post_now",
    }
    return copy.model_copy(update=update)


def _note_overdue(workspace: Workspace, now: datetime) -> None:
    ledger = PostingLedger(workspace)
    for copy in _waiting(ledger):
        if copy.missed is None and now > copy.is_due_by:
            ledger.put_copy(copy.model_copy(update={"missed": _NO_SIGN_IN}))


def _waiting(ledger: PostingLedger) -> list[ShadowCopy]:
    return [copy for copy in ledger.copies() if copy.state == "waiting"]


def _make_due(workspace: Workspace, connection: PinterestConnection, clock: Clock) -> None:
    """The slots just come, then those missed, the oldest first. A failure that may pass leaves
    the rest for a later run."""
    ledger, now = PostingLedger(workspace), clock()
    due = [copy for copy in _waiting(ledger) if copy.slot_at <= now]
    due.sort(key=lambda copy: (now > copy.is_due_by, copy.slot_at))
    client = connection.client(Environment.SANDBOX)
    for copy in due[:BATCH]:
        try:
            test = make_copy(workspace, client, copy.pin, "shadow", clock=clock)
        except ClaimedError:
            continue
        except PinterestError as exc:
            ledger.put_copy(copy.model_copy(update={"missed": copy.missed or str(exc)}))
            raise
        ledger.put_copy(_finished(copy, test))
