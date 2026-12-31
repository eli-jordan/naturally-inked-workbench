"""Finding the app's pins on Pinterest, through its API (D4, ADR-0082): the publish check from
each pin's slot time, the seller's Check again, Monday's read-back, and every link again after a
sign-in. What Pinterest has comes from the run's one :class:`Lookup`."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime, time, timedelta
from typing import Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.inventory import (
    repair_locked,
    save_boards_locked,
    settle_new_boards_locked,
)
from etsy_listings.core.application.pinterest.locks import WEEK_LOCK
from etsy_listings.core.application.pinterest.lookup import Lookup, Snapshot, starts_at
from etsy_listings.core.application.pinterest.weeks import (
    PinterestPushes,
    existing_pin,
    existing_week,
    pin_path,
)
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    ApiPin,
    Environment,
    PinterestAuthError,
    PinterestError,
)
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest import auth_state, inventory_state, lifecycle
from etsy_listings.core.pinterest.identity import AccountBoards, AccountIdentity
from etsy_listings.core.pinterest.lifecycle import DIDNT_POST, Look, SignedIn
from etsy_listings.core.pinterest.matching import Found, Match, Missing, Several, Sought
from etsy_listings.core.pinterest.model import Pin, PinWeek, Readback
from etsy_listings.core.pinterest.stats import DAYS, monday
from etsy_listings.core.pinterest.store import PINNED, PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

READ_BACK: Final = timedelta(weeks=4)
"""How far back Monday's read-back looks."""
LINK_BACK: Final = timedelta(days=DAYS)
"""How far back pins are looked for after a sign-in: as far as their stats go."""
READ_BACK_AT: Final = time(9)
"""On the PC's clock each Monday."""
CHECK_PIN: Final = "Check a Pinterest pin"
"""The push about a pin only the seller can tell."""
_SIGN_IN: Final = "Pinterest needs you: run `naturally-inked-workbench pinterest auth` on the PC."
_UNREAD: Final = (PinterestError, PinterestAuthError)


def listed_back_to(
    workspace: Workspace, connection: PinterestConnection, *, now: datetime
) -> datetime | None:
    """The earliest day that the publish check and Monday's read-back need of the account's list,
    or ``None`` when neither looks."""
    if not connection.may_check(now=now):
        return None
    wanted = _checks_due(workspace, _signed_in(workspace, connection, now), now)
    if _read_back_for(workspace, now) is not None:
        wanted += _unlinked(workspace, now, READ_BACK)
    return starts_at(wanted) if wanted else None


# ---------------------------------------------------------------------------
# The publish check


def check_published(lookup: Lookup, pushes: PinterestPushes) -> None:
    """One look for every scheduled pin whose next check has come. A look that can't be made
    doesn't count, so a pin never fails for want of a sign-in, and neither does one begun before the
    check's time."""
    workspace, now = lookup.workspace, lookup.clock()
    if not lookup.connection.may_check(now=now):
        return
    signed_in = _signed_in(workspace, lookup.connection, now)
    due = _checks_due(workspace, signed_in, now)
    if not due:
        return
    missed = []
    try:
        listed = lookup.look_for(due)
        with WEEK_LOCK, listed.committing():
            for pin, answer in _save_found_locked(workspace, listed, due, now):
                if lifecycle.is_check_due(pin, at=listed.looked_at, signed_in=signed_in):
                    missed.append(lifecycle.not_found(pin, _look(lookup, answer, now)))
            for pin in missed:
                PinterestStore(workspace).put_pin(pin)
    except _UNREAD as exc:
        _log.warning("couldn't look for %d pins on Pinterest: %s", len(due), exc)
        return
    for pin in missed:
        _tell(workspace, pushes, pin, now)


def _checks_due(workspace: Workspace, signed_in: SignedIn, now: datetime) -> list[Pin]:
    scheduled = PinterestStore(workspace).pins_with(("scheduled",))
    return [pin for pin in scheduled if lifecycle.is_check_due(pin, at=now, signed_in=signed_in)]


def _tell(workspace: Workspace, pushes: PinterestPushes, pin: Pin, now: datetime) -> None:
    """Nothing of one the app looks for again by itself."""
    if pin.look_again is not None and pin.look_again.reason == "went_up_late":
        body = f"{pin.title}: {lifecycle.cant_tell(pin)}"
        pushes.send(workspace, CHECK_PIN, body, now=now, path=pin_path(pin.id))
    if pin.error is None:
        return
    body = f"{pin.title}: {pin.error.removeprefix(DIDNT_POST).lstrip(': ')}"
    pushes.send(workspace, DIDNT_POST, body, now=now, path=pin_path(pin.id))


def check_again(lookup: Lookup, pin_id: str) -> Pin:
    """One more look, now, for a pin whose time has passed."""
    workspace, now = lookup.workspace, lookup.clock()
    store = PinterestStore(workspace)
    pin = existing_pin(store, pin_id)
    if pin.status != "scheduled" or pin.slot_at is None or now < pin.slot_at:
        raise RefusedError(f"pin {pin_id} isn't one to look for on Pinterest")
    if not lookup.connection.can_read(Environment.PRODUCTION):
        raise RefusedError(_SIGN_IN)
    try:
        listed = lookup.look_for([pin])
        with WEEK_LOCK, listed.committing():
            for missing, answer in _save_found_locked(workspace, listed, [pin], now):
                look = _look(lookup, answer, now)
                store.put_pin(lifecycle.not_found(missing, look, by_seller=True))
    except _UNREAD as exc:
        raise RefusedError(str(exc)) from exc
    return existing_pin(store, pin_id)


# ---------------------------------------------------------------------------
# Monday's read-back


def read_back(lookup: Lookup) -> None:
    """From Monday 9 am, once: the account's boards, and the last 4 weeks' pins that are missing
    their id or link, or were late."""
    workspace, now = lookup.workspace, lookup.clock()
    latest = _read_back_for(workspace, now)
    if latest is None or not lookup.connection.may_check(now=now):
        return
    store, wanted = PinterestStore(workspace), _unlinked(workspace, now, READ_BACK)
    try:
        boards = lookup.boards()
        listed = lookup.look_for(wanted) if wanted else None
        with WEEK_LOCK, lookup.client(Environment.PRODUCTION).committing():
            save_boards_locked(workspace, boards, now=now)
            if listed is not None:
                _save_found_locked(workspace, listed, wanted, now)
            done = Readback(on=monday(now.astimezone().date()), sent_at=now, done_at=now)
            week = existing_week(store, latest.id)
            store.put_week(week.model_copy(update={"readback": done}))
    except _UNREAD as exc:
        _log.warning("Monday's read of Pinterest waits: %s", exc)


def _read_back_for(workspace: Workspace, now: datetime) -> PinWeek | None:
    """The latest week, which holds the record of this Monday's read-back, while it is due."""
    on = monday(now.astimezone().date())
    if now < datetime.combine(on, READ_BACK_AT).astimezone():
        return None
    weeks = PinterestStore(workspace).weeks()
    if not weeks or any(w.readback and w.readback.done_at and w.readback.on == on for w in weeks):
        return None
    return weeks[0]


# ---------------------------------------------------------------------------
# Every link again after a sign-in


def links_due(workspace: Workspace, *, now: datetime) -> bool:
    """A pin's id may be missing, or be another pin's, though the pin is on Pinterest."""
    return _is_new_sign_in(workspace) or any(
        lifecycle.may_have_link(pin) for pin in _unlinked(workspace, now, LINK_BACK)
    )


def can_look_for_links(
    workspace: Workspace, connection: PinterestConnection, *, now: datetime
) -> bool:
    """A look could find more than the last one did."""
    return _is_new_sign_in(workspace) or bool(_links_to_find(workspace, connection, now))


def recover_links(lookup: Lookup) -> None:
    """Finds and verifies the ids and links of the last 90 days' pins: of all without one once
    for each sign-in, and then of those posted since and those whose next look has come. A pin
    without a verified id has no stats, so until each is found, or known not to be there, no read
    of them is whole."""
    workspace, now = lookup.workspace, lookup.clock()
    due = _links_to_find(workspace, lookup.connection, now)
    if not due and not _is_new_sign_in(workspace):
        return
    listed = lookup.look_for(due) if due else None
    with WEEK_LOCK, lookup.client(Environment.PRODUCTION).committing():
        if listed is not None:
            for pin, answer in _save_found_locked(workspace, listed, due, now):
                look = _look(lookup, answer, now)
                PinterestStore(workspace).put_pin(lifecycle.not_linked(pin, look))
        inventory_state.set_linked(workspace, _sign_in(workspace))


def _links_to_find(
    workspace: Workspace, connection: PinterestConnection, now: datetime
) -> list[Pin]:
    signed_in, new_sign_in = _signed_in(workspace, connection, now), _is_new_sign_in(workspace)
    return [
        pin
        for pin in _unlinked(workspace, now, LINK_BACK)
        if lifecycle.is_link_due(pin, at=now, signed_in=signed_in, new_sign_in=new_sign_in)
    ]


def _is_new_sign_in(workspace: Workspace) -> bool:
    """No pin's link has been looked for under it yet."""
    return inventory_state.read(workspace).linked != _sign_in(workspace)


# ---------------------------------------------------------------------------
# The account's boards


def keep_to_own(lookup: Lookup) -> None:
    """Undoes what was saved from the sandbox by mistake, and reads the account's boards again
    when one of them was: before any upload is made from them."""
    workspace = lookup.workspace
    # Before the sandbox, which can place only the boards it is listed after.
    _boards_if_due(lookup)
    if lookup.connection.may_check(Environment.SANDBOX, now=lookup.clock()):
        try:
            lookup.fresh_sandbox()
        except _UNREAD as exc:
            _log.warning("couldn't list the sandbox: %s", exc)
    with WEEK_LOCK:
        repair_locked(workspace)
    boards = _boards_if_due(lookup)
    if boards is None:
        return
    try:
        with WEEK_LOCK, lookup.client(Environment.PRODUCTION).committing():
            save_boards_locked(workspace, boards, now=lookup.clock())
    except _UNREAD as exc:
        _log.warning("couldn't save the account's boards: %s", exc)


def _boards_if_due(lookup: Lookup) -> AccountBoards | None:
    now, connection = lookup.clock(), lookup.connection
    sandbox = connection.may_check(Environment.SANDBOX, now=now)
    due = AccountIdentity(lookup.workspace).boards_are_due(sandbox_readable=sandbox, now=now)
    if not due or not connection.may_check(now=now):
        return None
    try:
        return lookup.boards()
    except _UNREAD as exc:
        _log.warning("couldn't read the account's boards: %s", exc)
        return None


# ---------------------------------------------------------------------------
# What a look needs and what it saves


def _sign_in(workspace: Workspace) -> int:
    return auth_state.read(workspace, Environment.PRODUCTION).generation


def _signed_in(workspace: Workspace, connection: PinterestConnection, now: datetime) -> SignedIn:
    sandbox = connection.may_check(Environment.SANDBOX, now=now)
    return SignedIn(production=_sign_in(workspace), sandbox=sandbox)


def _look(lookup: Lookup, answer: Missing, now: datetime) -> Look:
    return Look(
        at=now,
        sign_in=_sign_in(lookup.workspace),
        sandbox_signed_in=lookup.connection.can_read(Environment.SANDBOX),
        answer=answer,
    )


def _unlinked(workspace: Workspace, now: datetime, back: timedelta) -> list[Pin]:
    return [
        pin
        for pin in PinterestStore(workspace).pins_with(PINNED)
        if _is_wanted(pin) and pin.went_up_at is not None and now - back <= pin.went_up_at <= now
    ]


def _is_wanted(pin: Pin) -> bool:
    if pin.status == "posted":
        return pin.verified_id is None or pin.url is None
    return pin.status == "scheduled"


def _save_found_locked(
    workspace: Workspace, listed: Snapshot, sought: Iterable[Pin], now: datetime
) -> list[tuple[Pin, Missing]]:
    """Records each of the ``sought`` pins that is in the listing, and its board, and the pins the
    seller has to pick one of. The others, as they are after that, each with what the listing says
    of it."""
    store = PinterestStore(workspace)
    pins = _as_now(store, sought)
    answers = listed.match_locked([Sought(pin) for pin in pins])
    for pin in pins:
        store.put_pin(_answered(pin, answers[pin.id]))
    made = [answer.pin for answer in answers.values() if isinstance(answer, Found)]
    if made:
        _record_boards(AccountIdentity(workspace), made, now)
        settle_new_boards_locked(workspace)
    missing = [(of, answer) for of, answer in answers.items() if not isinstance(answer, Found)]
    return [(existing_pin(store, pin_id), answer) for pin_id, answer in missing]


def _as_now(store: PinterestStore, pins: Iterable[Pin]) -> list[Pin]:
    """``pins`` as they are now, those still looked for."""
    current = (store.pin(pin.id) for pin in pins)
    return [pin for pin in current if pin is not None and _is_wanted(pin)]


def _answered(pin: Pin, answer: Match) -> Pin:
    if isinstance(answer, Found):
        return lifecycle.found(pin, answer.pin)
    return lifecycle.several(pin, answer.candidates) if isinstance(answer, Several) else pin


def _record_boards(identity: AccountIdentity, found: Iterable[ApiPin], now: datetime) -> None:
    names = identity.own_board_names()
    for board_id in {pin.board_id for pin in found}:
        if board_id is not None and (name := names.get(board_id)) is not None:
            identity.made_board(ApiBoard(id=board_id, name=name), now=now)
