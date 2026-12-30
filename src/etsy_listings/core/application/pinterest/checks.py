"""Confirming on Pinterest, through its API, the pins a CSV upload scheduled (D4, ADR-0082): the
publish check from each pin's slot time, the seller's Check again and Monday's read-back.

Pinterest lists a scheduled pin only once it publishes, and its production list has the pins the
app made in the sandbox too, so every reader of that list goes through :class:`ProductionOnly`."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Final, Self

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.weeks import (
    DIDNT_POST,
    WEEK_LOCK,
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
    PinterestClient,
    PinterestError,
)
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest.model import Board, Pin, Readback, moved, same_words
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
_LIST_BACK: Final = timedelta(days=1)
_NOT_THERE: Final = "not on Pinterest 2 hours after its time"
NOT_POSTED: Final = f"{DIDNT_POST}: {_NOT_THERE}"
_SIGN_IN: Final = "Pinterest needs you: run `etsy-listings pinterest auth` on the PC."
_UNREAD: Final = (PinterestError, PinterestAuthError)


@dataclass(frozen=True)
class ProductionOnly:
    """The account's own pins and boards, without those the app made in the sandbox."""

    sandbox_pins: frozenset[str]
    sandbox_boards: frozenset[str]

    @classmethod
    def of(cls, store: PinterestStore) -> Self:
        return cls(store.sandbox_pin_ids(), store.sandbox_board_ids())

    def pins(self, listed: Iterable[ApiPin]) -> list[ApiPin]:
        return [
            pin
            for pin in listed
            if pin.id not in self.sandbox_pins and pin.board_id not in self.sandbox_boards
        ]

    def boards(self, listed: Iterable[ApiBoard]) -> list[ApiBoard]:
        return [board for board in listed if board.id not in self.sandbox_boards]


@dataclass(frozen=True)
class _Listing:
    pins: Sequence[ApiPin]
    boards: Mapping[str, str]
    """Names by Pinterest's id."""


# ---------------------------------------------------------------------------
# The publish check


def check_published(
    workspace: Workspace, connection: PinterestConnection, pushes: PinterestPushes, *, now: datetime
) -> None:
    """One look, at one listing, for every scheduled pin whose next check has come. A look that
    can't be made doesn't count, so a pin never fails for want of a sign-in."""
    store = PinterestStore(workspace)
    due = [pin for pin in store.pins_with(("scheduled",)) if _is_due(pin, now)]
    if not due or not connection.may_check(now=now):
        return
    try:
        listing = _listing(store, connection.client(Environment.PRODUCTION), due)
    except _UNREAD as exc:
        _hold_after(connection, exc, now)
        _log.warning("couldn't look for %d pins on Pinterest: %s", len(due), exc)
        return
    with WEEK_LOCK:
        missing = _post_found(store, listing, due, now)
        failed = [pin for pin in missing if _missed(store, pin).error is not None]
    for pin in failed:
        body = f"{pin.title}: {_NOT_THERE}"
        pushes.send(workspace, DIDNT_POST, body, now=now, path=pin_path(pin.id))


def _hold_after(connection: PinterestConnection, exc: Exception, now: datetime) -> None:
    """A refused sign-in needs no hold: nothing is read until the seller signs in."""
    if isinstance(exc, PinterestError):
        connection.hold(now=now)


def _is_due(pin: Pin, now: datetime) -> bool:
    if pin.slot_at is None or pin.checks >= len(PUBLISH_CHECKS):
        return False
    return now >= pin.slot_at + PUBLISH_CHECKS[pin.checks]


def _missed(store: PinterestStore, pin: Pin) -> Pin:
    checks = pin.checks + 1
    error = NOT_POSTED if checks == len(PUBLISH_CHECKS) else None
    missed = pin.model_copy(update={"checks": checks, "error": error})
    store.put_pin(missed)
    return missed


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
        listing = _listing(store, connection.client(Environment.PRODUCTION), [pin])
    except _UNREAD as exc:
        _hold_after(connection, exc, now)
        raise RefusedError(str(exc)) from exc
    with WEEK_LOCK:
        for missing in _post_found(store, listing, [pin], now):
            store.put_pin(missing.model_copy(update={"checked_again_at": now}))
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
    client = connection.client(Environment.PRODUCTION)
    wanted = _unlinked(store, now)
    try:
        boards = _production_boards(store, client)
        listing = _listing(store, client, wanted, boards) if wanted else None
    except _UNREAD as exc:
        _hold_after(connection, exc, now)
        _log.warning("Monday's read of Pinterest waits: %s", exc)
        return
    with WEEK_LOCK:
        held = store.boards()
        store.replace_boards([_seen(held, board.id, board.name, now) for board in boards])
        if listing is not None:
            _post_found(store, listing, wanted, now)
        settle_new_boards(store)
        done = Readback(on=on, sent_at=now, done_at=now)
        week = existing_week(store, weeks[0].id)
        store.put_week(week.model_copy(update={"readback": done}))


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
    client: PinterestClient,
    pins: Sequence[Pin],
    boards: Sequence[ApiBoard] | None = None,
) -> _Listing:
    """The pins made since a day before the oldest of ``pins``, and the boards by id: read only
    when a pin that may be one of ``pins`` is on a board the app doesn't know."""
    since = min(pin.slot_at for pin in pins if pin.slot_at is not None) - _LIST_BACK
    found_there = client.pins(since=since)
    # Looked up after the listing: a copy made meanwhile is on record by now, or its board is.
    listed = ProductionOnly.of(store).pins(found_there)
    names = {board.id: board.name for board in store.boards() if board.id is not None}
    unknown = any(
        found.board_id not in names and _alike(pin, found) for pin in pins for found in listed
    )
    if boards is None and unknown:
        boards = _production_boards(store, client)
    names |= {board.id: board.name for board in boards or ()}
    return _Listing(listed, names)


def _production_boards(store: PinterestStore, client: PinterestClient) -> list[ApiBoard]:
    listed = client.boards()
    return ProductionOnly.of(store).boards(listed)


def _alike(pin: Pin, found: ApiPin) -> bool:
    """The same but for its board."""
    if pin.slot_at is None or found.created_at is None or found.title is None:
        return False
    in_time = found.created_at >= pin.slot_at - _EARLY
    return in_time and found.link == pin.link and same_words(found.title, pin.title)


def _post_found(
    store: PinterestStore, listing: _Listing, sought: Sequence[Pin], now: datetime
) -> list[Pin]:
    """Records each of the ``sought`` pins that is in the listing, and its board; the others, as
    they are now. The listing was read without the lock, so a pin may have changed since."""
    pins = [pin for each in sought if (pin := store.pin(each.id)) is not None and _wanted(pin)]
    matches = _matches(pins, listing, store.pinterest_ids())
    for pin in pins:
        if (found := matches.get(pin.id)) is not None:
            store.put_pin(_posted(pin, found))
    if matches:
        _record_boards(store, listing, matches.values(), now)
        settle_new_boards(store)
    return [pin for pin in pins if pin.id not in matches]


def _record_boards(
    store: PinterestStore, listing: _Listing, found: Iterable[ApiPin], now: datetime
) -> None:
    known = store.boards()
    for board_id in {pin.board_id for pin in found}:
        if board_id is not None and (name := listing.boards.get(board_id)) is not None:
            store.put_board(_seen(known, board_id, name, now))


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
    board = listing.boards.get(found.board_id or "")
    return board is not None and same_words(board, pin.board) and _alike(pin, found)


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
            "checked_again_at": None,
        }
    )


def _seen(known: Sequence[Board], board_id: str, name: str, now: datetime) -> Board:
    held = next((board for board in known if board.name == name), Board(name=name))
    return held.model_copy(update={"id": board_id, "seen_at": now})


def settle_new_boards(store: PinterestStore) -> None:
    """Pins proposing a board that exists now no longer propose it."""
    names = {board.name for board in store.boards()}
    for week in store.weeks():
        for pin in store.pins(week.id):
            if pin.new_board and pin.board in names:
                store.put_pin(pin.model_copy(update={"new_board": False}))
