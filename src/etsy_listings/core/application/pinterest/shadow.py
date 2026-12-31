"""Shadow posting (D5, ADR-0082; technical design, *Shadow posting*): for the days
``pinterest.yaml`` gives, the app also makes each approved pin in Pinterest's sandbox at its slot
time, which shows whether it could post by itself.

Each copy is owed from the pin's approval, in ``pinterest_shadow``, until it is made or refused:
a slot the app missed is caught up on, and stays on record as late."""

from __future__ import annotations

import logging
from datetime import datetime
from functools import partial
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
            _note_missed(workspace, clock(), _NO_SIGN_IN)
        return
    try:
        settle_copies(workspace, connection, clock=clock)
        refresh_sandbox(workspace, connection, now=clock())
        _keep_owed(workspace, shadow)
        if shadow.start is not None:
            _make_due(workspace, connection, shadow, clock)
            refresh_sandbox(workspace, connection, now=clock())
    except (PinterestError, PinterestAuthError) as exc:
        why = _NO_SIGN_IN
        if isinstance(exc, PinterestError):
            connection.hold(Environment.SANDBOX, now=clock())
            why = str(exc)
        _log.warning("shadow posting waits: %s", exc)
        _keep_owed(workspace, shadow)
        _note_missed(workspace, clock(), why)


def _keep_owed(workspace: Workspace, shadow: ShadowSettings) -> None:
    """The copies owed, as the pins and the copies made are now: one whose pin lost its approval
    or its day is cancelled. The seller's own copy stands for one until the pin changes again,
    and stays on record as theirs, also when nobody could tell whether it was made. The window's end
    cancels none, as its last slots may still be caught up on; without a window none is owed, but
    nothing is forgotten."""
    if shadow.start is None:
        return
    store, ledger = PinterestStore(workspace), PostingLedger(workspace)
    copies = ledger.copies()
    settled = {copy.pin.id for copy in copies if copy.state != "waiting" and not copy.by_hand}
    held = {copy.pin.id: copy for copy in copies if copy.pin.id not in settled}
    owed = {pin.id: pin for pin in store.pins_with(_OWED) if _is_owed(pin, shadow)}
    for pin_id in held.keys() - owed.keys():
        ledger.cancel_copy(pin_id)
    for pin_id in owed.keys() - settled:
        _owe(store, ledger, owed[pin_id], held.get(pin_id))


def _owe(store: PinterestStore, ledger: PostingLedger, pin: Pin, held: ShadowCopy | None) -> None:
    copy = _current(store, pin, held)
    if copy != held:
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
    # One that may have been made stands too: another could be its second.
    done = [test for test in tests if test.status in ("made", "uncertain")]
    by_hand = [test for test in done if test.revision == pin.revision]
    if (made := min(by_hand, key=lambda test: test.status != "made", default=None)) is not None:
        return _finished(copy, made)
    if held is not None and held.by_hand and held.pin.revision == pin.revision:
        # Its record went with a disconnect.
        return held.model_copy(update={"pin": copy.pin, "slot_at": copy.slot_at})
    return copy


def _finished(copy: ShadowCopy, test: SandboxTest) -> ShadowCopy:
    update: dict[str, object] = {
        "state": test.status,
        "finished_at": test.created_at,
        "by_hand": test.kind == "post_now",
    }
    if test.status in ("failed", "uncertain"):
        update["missed"] = copy.missed or test.error
    return copy.model_copy(update=update)


def _note_missed(workspace: Workspace, now: datetime, why: str) -> None:
    """Every slot that has come, whose copy the app couldn't make at the first try."""
    ledger = PostingLedger(workspace)
    for copy in _waiting(ledger):
        if copy.missed is None and copy.slot_at <= now:
            ledger.put_copy(copy.model_copy(update={"missed": why}))


def _waiting(ledger: PostingLedger) -> list[ShadowCopy]:
    return [copy for copy in ledger.copies() if copy.state == "waiting"]


def _still_owed(
    workspace: Workspace, shadow: ShadowSettings, pin_id: str, now: datetime
) -> Pin | None:
    """The pin as it is now, unless its copy was made by hand, moved or cancelled meanwhile."""
    _keep_owed(workspace, shadow)
    owed = (copy for copy in _waiting(PostingLedger(workspace)) if copy.pin.id == pin_id)
    return next((copy.pin for copy in owed if copy.slot_at <= now), None)


def _make_due(
    workspace: Workspace, connection: PinterestConnection, shadow: ShadowSettings, clock: Clock
) -> None:
    """The slots just come, then those missed, the oldest first. A failure that may pass leaves
    the rest for a later run."""
    ledger, now = PostingLedger(workspace), clock()
    due = [copy for copy in _waiting(ledger) if copy.slot_at <= now]
    due.sort(key=lambda copy: (now > copy.is_due_by, copy.slot_at))
    client = connection.client(Environment.SANDBOX)
    for copy in due[:BATCH]:
        current = partial(_still_owed, workspace, shadow, copy.pin.id, now)
        try:
            made = make_copy(workspace, client, copy.pin, "shadow", clock=clock, current=current)
        except ClaimedError:
            continue
        if made is not None:
            ledger.put_copy(_finished(_held(ledger, copy), made))


def _held(ledger: PostingLedger, copy: ShadowCopy) -> ShadowCopy:
    """``copy`` as it is on record now."""
    return next((each for each in ledger.copies() if each.pin.id == copy.pin.id), copy)
