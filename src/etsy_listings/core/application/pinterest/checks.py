"""Confirming on Pinterest, through its API, the pins a CSV upload scheduled (D4, ADR-0082): the
publish check from each pin's slot time, the seller's Check again and Monday's read-back.

Pinterest lists a scheduled pin only once it publishes, so a pin is known by its title, link,
board and time."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
from typing import Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.creating import candidates_of, may_have_made
from etsy_listings.core.application.pinterest.inventory import (
    Boards,
    Production,
    boards_are_due,
    own_pins,
    refresh_sandbox,
    repair_locked,
    save_boards_locked,
    seen_board,
    settle_new_boards,
)
from etsy_listings.core.application.pinterest.weeks import (
    DIDNT_POST,
    WEEK_LOCK,
    PinterestPushes,
    existing_pin,
    existing_week,
    pin_path,
)
from etsy_listings.core.clients.pinterest import (
    ApiPin,
    Environment,
    PinterestAuthError,
    PinterestError,
)
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest.model import (
    Pin,
    Readback,
    Unsure,
    UnsureReason,
    moved,
    same_words,
)
from etsy_listings.core.pinterest.slots import EASTERN
from etsy_listings.core.pinterest.stats import monday
from etsy_listings.core.pinterest.store import PINNED, PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

PUBLISH_CHECKS: Final = (
    timedelta(seconds=20),
    timedelta(minutes=1),
    timedelta(minutes=10),
    timedelta(minutes=30),
    timedelta(hours=1),
    timedelta(hours=2),
)
"""When a pin is looked for, from its slot time; one still missing at the last didn't post."""
READ_BACK: Final = timedelta(weeks=4)
"""How far back Monday's read-back looks."""
READ_BACK_AT: Final = time(9)
"""On the PC's clock each Monday."""
_EARLY: Final = timedelta(hours=1)
"""How long before its slot a pin may have been made and still be the one looked for."""
_LATEST: Final = timedelta(hours=24)
"""How long after its slot. The same listing is pinned again with the same words weeks later, so a
pin made after this is the seller's to look at, not the app's to take for this one."""
_LIST_BACK: Final = timedelta(days=1)
_NOT_THERE: Final = "not on Pinterest 2 hours after its time"
NOT_POSTED: Final = f"{DIDNT_POST}: {_NOT_THERE}"
_MAY_BE_A_COPY: Final = (
    "The app can't tell whether it posted: Pinterest lists a pin like it that may be a test copy, "
    "and the sandbox can't be read. Run etsy-listings pinterest auth --sandbox-only on the PC"
)
_BOARD_UNKNOWN: Final = (
    "The app can't tell whether it posted: Pinterest lists a pin like it, but not the board it is "
    "on. The app keeps looking"
)
_WENT_UP_LATE: Final = (
    "The app can't tell whether it posted: a similar pin went up on {on:%b} {on.day}, more than a "
    "day after its time. Check on Pinterest whether it's this one"
)
CHECK_PIN: Final = "Check a Pinterest pin"
"""The push about a pin only the seller can tell."""
_LOOK_AGAIN: Final = timedelta(minutes=10)
"""After the first look that couldn't tell; each wait after that is twice as long."""
_LOOK_DAILY: Final = timedelta(days=1)
_GIVE_UP: Final = timedelta(days=7)
"""How long after its slot a pin nobody can tell is looked for, but for Monday's read-back."""
_SIGN_IN: Final = "Pinterest needs you: run `etsy-listings pinterest auth` on the PC."
_UNREAD: Final = (PinterestError, PinterestAuthError)


@dataclass(frozen=True)
class _Listing:
    pins: Sequence[ApiPin]
    boards: Mapping[str, str]
    """The account's own: names by Pinterest's id."""
    unsure: Mapping[str, str] = field(default_factory=dict)
    """Those that may be the sandbox's."""

    def may_be_a_copy(self, pin: Pin, found: ApiPin) -> bool:
        """Like ``pin``, on a board the app can't tell from the sandbox's: neither taken for it nor
        proof that it didn't post."""
        if found.board_id is None or found.board_id in self.boards:
            return False
        board = self.unsure.get(found.board_id, pin.board)
        return same_words(board, pin.board) and _same_words(pin, found) and _in_time(pin, found)

    def is_alike(self, pin: Pin, found: ApiPin) -> bool:
        """The same title, link and board."""
        board = self.boards.get(found.board_id or "")
        return board is not None and same_words(board, pin.board) and _same_words(pin, found)


# ---------------------------------------------------------------------------
# The publish check


def check_published(
    workspace: Workspace, connection: PinterestConnection, pushes: PinterestPushes, *, now: datetime
) -> None:
    """One look, at one listing, for every scheduled pin whose next check has come. A look that
    can't be made doesn't count, so a pin never fails for want of a sign-in."""
    store = PinterestStore(workspace)
    if not connection.may_check(now=now):
        return
    signed_in = connection.may_check(Environment.SANDBOX, now=now)
    due = [p for p in store.pins_with(("scheduled",)) if _is_due(p, now, sandbox=signed_in)]
    if not due:
        return
    try:
        listing = _listing(store, Production(workspace, connection, now=now), due)
    except _UNREAD as exc:
        _hold_after(connection, exc, now)
        _log.warning("couldn't look for %d pins on Pinterest: %s", len(due), exc)
        return
    with WEEK_LOCK:
        missing = _post_found(workspace, listing, due, now)
        looked = _Look(listing, now, sandbox=connection.can_read(Environment.SANDBOX))
        missed = [_missed(store, pin, looked) for pin in missing]
    for pin in missed:
        _tell(workspace, pushes, pin, now)


def _tell(workspace: Workspace, pushes: PinterestPushes, pin: Pin, now: datetime) -> None:
    """Nothing of one the app looks for again by itself."""
    if pin.unsure is not None and pin.unsure.reason == "went_up_late":
        body = f"{pin.title}: {pin.unsure.text}"
        pushes.send(workspace, CHECK_PIN, body, now=now, path=pin_path(pin.id))
    if pin.error is None:
        return
    body = f"{pin.title}: {pin.error.removeprefix(DIDNT_POST).lstrip(': ')}"
    pushes.send(workspace, DIDNT_POST, body, now=now, path=pin_path(pin.id))


def _hold_after(
    connection: PinterestConnection,
    exc: Exception,
    now: datetime,
    environment: Environment = Environment.PRODUCTION,
) -> None:
    """A refused sign-in needs no hold: nothing is read until the seller signs in."""
    if isinstance(exc, PinterestError):
        connection.hold(environment, now=now)


def _is_due(pin: Pin, now: datetime, *, sandbox: bool) -> bool:
    """``sandbox``: it can be read now. One the app couldn't tell waits its time, unless a sign-in
    since may settle it."""
    if pin.unsure is not None:
        if pin.unsure.reason == "sandbox_unread" and sandbox and not pin.unsure.sandbox_signed_in:
            return True
        return pin.unsure.retry_at is not None and now >= pin.unsure.retry_at
    if pin.slot_at is None or pin.checks >= len(PUBLISH_CHECKS):
        return False
    return now >= pin.slot_at + PUBLISH_CHECKS[pin.checks]


@dataclass(frozen=True)
class _Look:
    listing: _Listing
    at: datetime
    sandbox: bool
    """The sandbox was signed in."""

    def outcome(self, pin: Pin) -> dict[str, object]:
        """Why a pin whose time is up wasn't found: known to be missing, or unsure."""
        if copies := [
            found for found in self.listing.pins if self.listing.may_be_a_copy(pin, found)
        ]:
            if any(found.board_id in self.listing.unsure for found in copies):
                return self._unsure(pin, "sandbox_unread", _MAY_BE_A_COPY)
            return self._unsure(pin, "board_unknown", _BOARD_UNKNOWN)
        if (late := _late_twin(pin, self.listing)) is not None:
            text = _WENT_UP_LATE.format(on=late.astimezone(EASTERN))
            return {"error": None, "unsure": Unsure(reason="went_up_late", text=text)}
        return {"error": NOT_POSTED, "unsure": None}

    def _unsure(self, pin: Pin, reason: UnsureReason, text: str) -> dict[str, object]:
        assert pin.slot_at is not None
        looks = 1 if pin.unsure is None else pin.unsure.looks + 1
        wait = min(_LOOK_AGAIN * 2 ** min(looks - 1, 10), _LOOK_DAILY)
        over = self.at + wait > pin.slot_at + _GIVE_UP
        unsure = Unsure(
            reason=reason,
            text=text,
            looks=looks,
            retry_at=None if over else self.at + wait,
            sandbox_signed_in=self.sandbox,
        )
        return {"error": None, "unsure": unsure}


def _missed(store: PinterestStore, pin: Pin, look: _Look) -> Pin:
    checks = min(pin.checks + 1, len(PUBLISH_CHECKS))
    missed = pin.model_copy(update={"checks": checks})
    if checks == len(PUBLISH_CHECKS):
        missed = missed.model_copy(update=look.outcome(pin))
    store.put_pin(missed)
    return missed


def _late_twin(pin: Pin, listing: _Listing) -> datetime | None:
    """When a pin just like ``pin`` went up too long after its time to be taken for it."""
    assert pin.slot_at is not None
    recent = pin.slot_at + _LATEST
    alike = (found.created_at for found in listing.pins if listing.is_alike(pin, found))
    return min((at for at in alike if at is not None and at > recent), default=None)


def check_again(
    workspace: Workspace, connection: PinterestConnection, pin_id: str, *, now: datetime
) -> Pin:
    """One more look, now, for a pin whose time has passed."""
    store = PinterestStore(workspace)
    pin = existing_pin(store, pin_id)
    if pin.status != "scheduled" or pin.slot_at is None or now < pin.slot_at:
        raise RefusedError(f"pin {pin_id} isn't one to look for on Pinterest")
    if not connection.can_read(Environment.PRODUCTION):
        raise RefusedError(_SIGN_IN)
    try:
        listing = _listing(store, Production(workspace, connection, now=now), [pin])
    except _UNREAD as exc:
        _hold_after(connection, exc, now)
        raise RefusedError(str(exc)) from exc
    with WEEK_LOCK:
        look = _Look(listing, now, sandbox=connection.can_read(Environment.SANDBOX))
        for missing in _post_found(workspace, listing, [pin], now):
            over = missing.error is not None or missing.unsure is not None
            update = look.outcome(missing) if over else {}
            store.put_pin(missing.model_copy(update={**update, "checked_again_at": now}))
    return existing_pin(store, pin_id)


# ---------------------------------------------------------------------------
# Monday's read-back


def read_back(workspace: Workspace, connection: PinterestConnection, *, now: datetime) -> None:
    """From Monday 9 am, once: the account's boards, and the last 4 weeks' pins that are missing
    their id or link, or were late."""
    on = monday(now.astimezone().date())
    if now < datetime.combine(on, READ_BACK_AT).astimezone():
        return
    store = PinterestStore(workspace)
    weeks = store.weeks()
    if not weeks or any(w.readback and w.readback.done_at and w.readback.on == on for w in weeks):
        return
    if not connection.may_check(now=now):
        return
    production = Production(workspace, connection, now=now)
    wanted = _unlinked(store, now)
    try:
        boards = production.boards()
        listing = _listing(store, production, wanted, boards) if wanted else None
    except _UNREAD as exc:
        _hold_after(connection, exc, now)
        _log.warning("Monday's read of Pinterest waits: %s", exc)
        return
    with WEEK_LOCK:
        save_boards_locked(workspace, boards, now=now)
        if listing is not None:
            _post_found(workspace, listing, wanted, now)
        done = Readback(on=on, sent_at=now, done_at=now)
        week = existing_week(store, weeks[0].id)
        store.put_week(week.model_copy(update={"readback": done}))


def keep_to_own(workspace: Workspace, connection: PinterestConnection, *, now: datetime) -> None:
    """Undoes what was saved from the sandbox by mistake, and reads the account's boards again
    when one of them was: before any upload is made from them."""
    if connection.may_check(Environment.SANDBOX, now=now):
        try:
            refresh_sandbox(workspace, connection, now=now)
        except _UNREAD as exc:
            _hold_after(connection, exc, now, Environment.SANDBOX)
            _log.warning("couldn't list the sandbox: %s", exc)
    with WEEK_LOCK:
        repair_locked(workspace)
    sandbox = connection.may_check(Environment.SANDBOX, now=now)
    if not boards_are_due(workspace, sandbox_read=sandbox, now=now):
        return
    if not connection.may_check(now=now):
        return
    try:
        boards = Production(workspace, connection, now=now).boards()
    except _UNREAD as exc:
        _hold_after(connection, exc, now)
        _log.warning("couldn't read the account's boards: %s", exc)
        return
    with WEEK_LOCK:
        save_boards_locked(workspace, boards, now=now)


def _unlinked(store: PinterestStore, now: datetime) -> list[Pin]:
    return [
        pin
        for pin in store.pins_with(PINNED)
        if _wanted(pin) and pin.slot_at is not None and now - READ_BACK <= pin.slot_at <= now
    ]


def _wanted(pin: Pin) -> bool:
    if pin.status == "posted":
        return pin.pinterest_id is None or pin.url is None
    return pin.status == "scheduled"


# ---------------------------------------------------------------------------
# Finding pins in the account's list


def _listing(
    store: PinterestStore,
    production: Production,
    pins: Sequence[Pin],
    boards: Boards | None = None,
) -> _Listing:
    """The pins made since a day before the oldest of ``pins``, and the account's own boards by
    id: read only when a pin that may be one of ``pins`` is on a board the app doesn't know."""
    since = min(pin.slot_at for pin in pins if pin.slot_at is not None) - _LIST_BACK
    listed = production.pins(since=since)
    names = store.own_boards()
    unknown = any(
        found.board_id not in names and _same_words(pin, found) for pin in pins for found in listed
    )
    if boards is None and unknown:
        boards = production.boards()
    unsure = () if boards is None else boards.unsure
    return _Listing(
        own_pins(store, listed), store.own_boards(), {board.id: board.name for board in unsure}
    )


def _same_words(pin: Pin, found: ApiPin) -> bool:
    """The same title and link."""
    return found.link == pin.link and same_words(found.title or "", pin.title)


def _in_time(pin: Pin, found: ApiPin) -> bool:
    if pin.dispatch is not None:
        return may_have_made(pin.dispatch, found)
    if pin.slot_at is None or found.created_at is None:
        return False
    return pin.slot_at - _EARLY <= found.created_at <= pin.slot_at + _LATEST


def _post_found(
    workspace: Workspace, listing: _Listing, sought: Sequence[Pin], now: datetime
) -> list[Pin]:
    """Records each of the ``sought`` pins that is in the listing, and its board; the others, as
    they are now. The listing was read without the lock, so a pin may have changed since, or one
    in the listing be known as the sandbox's by now. Only what is on one of the account's own
    boards is taken, so a copy the sandbox may hold can't be, answered or not."""
    store = PinterestStore(workspace)
    listing = replace(listing, pins=own_pins(store, listing.pins))
    pins = _as_now(store, sought)
    recorded = store.pinterest_ids()
    several = _ask_which(store, pins, listing, recorded)
    matches = _matches([p for p in pins if p.id not in several], listing, recorded)
    missing = [pin for pin in pins if pin.id not in matches]
    for pin in pins:
        if pin.id in matches:
            store.put_pin(_posted(pin, matches[pin.id]))
    if matches:
        _record_boards(store, listing, matches.values(), now)
        settle_new_boards(store)
    return missing


def _as_now(store: PinterestStore, pins: Iterable[Pin]) -> list[Pin]:
    """``pins`` as they are now, those still looked for."""
    current = (store.pin(pin.id) for pin in pins)
    return [pin for pin in current if pin is not None and _wanted(pin)]


def _ask_which(
    store: PinterestStore, pins: Sequence[Pin], listing: _Listing, recorded: frozenset[str]
) -> set[str]:
    """The posts without an answer that several pins could be, by the pin's id: the seller picks,
    as the closest in time may as well be another."""
    asked = set()
    for pin in pins:
        if pin.dispatch is None:
            continue
        found = [each for each in listing.pins if _is_same(pin, each, listing, recorded)]
        if len(found) > 1:
            asked.add(pin.id)
            dispatch = pin.dispatch.model_copy(update={"candidates": candidates_of(found)})
            store.put_pin(pin.model_copy(update={"dispatch": dispatch}))
    return asked


def _record_boards(
    store: PinterestStore, listing: _Listing, found: Iterable[ApiPin], now: datetime
) -> None:
    known = store.boards()
    for board_id in {pin.board_id for pin in found}:
        if board_id is not None and (name := listing.boards.get(board_id)) is not None:
            store.put_board(seen_board(known, board_id, name, now))


def _matches(pins: Sequence[Pin], listing: _Listing, recorded: frozenset[str]) -> dict[str, ApiPin]:
    """Each pin's own in the listing, by the pin's id. Where several could be, the pair closest
    in time goes first, and nothing in the listing is two pins'."""
    pairs = sorted(
        (
            (_apart(pin, found), pin.id, found)
            for pin in pins
            for found in listing.pins
            if _is_same(pin, found, listing, recorded)
        ),
        key=lambda pair: pair[:2],
    )
    matches: dict[str, ApiPin] = {}
    taken: set[str] = set()
    for _apart_by, pin_id, found in pairs:
        if pin_id not in matches and found.id not in taken:
            matches[pin_id] = found
            taken.add(found.id)
    return matches


def _is_same(pin: Pin, found: ApiPin, listing: _Listing, recorded: frozenset[str]) -> bool:
    if found.id in recorded:
        return found.id == pin.pinterest_id
    return _in_time(pin, found) and listing.is_alike(pin, found)


def _apart(pin: Pin, found: ApiPin) -> timedelta:
    if pin.slot_at is None or found.created_at is None:
        return timedelta.max
    return abs(found.created_at - pin.slot_at)


def _posted(pin: Pin, found: ApiPin) -> Pin:
    posted = pin if pin.status == "posted" else moved(pin, "posted")
    return posted.model_copy(
        update={
            "pinterest_id": found.id,
            "url": f"https://www.pinterest.com/pin/{found.id}/",
            "new_board": False,
            "error": None,
            "unsure": None,
            "dispatch": None,
            "checked_again_at": None,
        }
    )
