"""Finding the app's pins on Pinterest, through its API (D4, ADR-0082): the publish check from
each pin's slot time, the seller's Check again, Monday's read-back, and every link again after a
sign-in.

Pinterest lists a scheduled pin only once it publishes, so a pin is known by its title, link,
board and time."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
from typing import Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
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
from etsy_listings.core.pinterest import auth_state, inventory_state
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.model import Pin, Readback, moved, same_words
from etsy_listings.core.pinterest.slots import EASTERN
from etsy_listings.core.pinterest.stats import DAYS, monday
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
LINK_BACK: Final = timedelta(days=DAYS)
"""How far back pins are looked for after a sign-in: as far as their stats go."""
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
UNSURE: Final = (
    "The app can't tell whether it posted: Pinterest lists a pin like it that may be a test copy, "
    "and the sandbox can't be read"
)
"""It is looked for again once the sandbox can be."""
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

    def is_unsure(self, pin: Pin) -> bool:
        return any(self.may_be_a_copy(pin, found) for found in self.pins)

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
    sure = connection.may_check(Environment.SANDBOX, now=now)
    due = [p for p in store.pins_with(("scheduled",)) if _is_due(p, now, sandbox_read=sure)]
    if not due:
        return
    production = Production(workspace, connection, now=now)
    try:
        listing = _listing(store, production, due)
        with WEEK_LOCK, production.committing():
            missing = _post_found(workspace, listing, due, now)
            missed = [_missed(store, pin, listing) for pin in missing]
    except _UNREAD as exc:
        _log.warning("couldn't look for %d pins on Pinterest: %s", len(due), exc)
        return
    for pin in missed:
        _tell(workspace, pushes, pin, now)


def _tell(workspace: Workspace, pushes: PinterestPushes, pin: Pin, now: datetime) -> None:
    """Nothing of one the app is unsure of: the seller was told that the sandbox needs them."""
    if pin.error is None or pin.error == UNSURE:
        return
    body = f"{pin.title}: {pin.error.removeprefix(DIDNT_POST).lstrip(': ')}"
    pushes.send(workspace, DIDNT_POST, body, now=now, path=pin_path(pin.id))


def _is_due(pin: Pin, now: datetime, *, sandbox_read: bool) -> bool:
    if pin.error == UNSURE:
        return sandbox_read
    if pin.slot_at is None or pin.checks >= len(PUBLISH_CHECKS):
        return False
    return now >= pin.slot_at + PUBLISH_CHECKS[pin.checks]


def _missed(store: PinterestStore, pin: Pin, listing: _Listing) -> Pin:
    checks = min(pin.checks + 1, len(PUBLISH_CHECKS))
    error = _why_missing(pin, listing) if checks == len(PUBLISH_CHECKS) else None
    missed = pin.model_copy(update={"checks": checks, "error": error})
    store.put_pin(missed)
    return missed


def _why_missing(pin: Pin, listing: _Listing) -> str:
    assert pin.slot_at is not None
    if listing.is_unsure(pin):
        return UNSURE
    recent = pin.slot_at + _LATEST
    late = [
        found.created_at
        for found in listing.pins
        if found.created_at is not None
        and found.created_at > recent
        and listing.is_alike(pin, found)
    ]
    if not late:
        return NOT_POSTED
    on = min(late).astimezone(EASTERN)
    return (
        f"{DIDNT_POST}: a similar pin went up on {on:%b} {on.day}, more than a day after its time. "
        "Check on Pinterest whether it's this one"
    )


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
    production = Production(workspace, connection, now=now)
    try:
        listing = _listing(store, production, [pin])
        with WEEK_LOCK, production.committing():
            for missing in _post_found(workspace, listing, [pin], now):
                error = missing.error and _why_missing(missing, listing)
                store.put_pin(missing.model_copy(update={"checked_again_at": now, "error": error}))
    except _UNREAD as exc:
        raise RefusedError(str(exc)) from exc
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
    wanted = _unlinked(store, now, READ_BACK)
    try:
        boards = production.boards()
        listing = _listing(store, production, wanted, boards) if wanted else None
        with WEEK_LOCK, production.committing():
            save_boards_locked(workspace, boards, now=now)
            if listing is not None:
                _post_found(workspace, listing, wanted, now)
            done = Readback(on=on, sent_at=now, done_at=now)
            week = existing_week(store, weeks[0].id)
            store.put_week(week.model_copy(update={"readback": done}))
    except _UNREAD as exc:
        _log.warning("Monday's read of Pinterest waits: %s", exc)


def links_due(workspace: Workspace, *, now: datetime) -> bool:
    """A pin's id may be missing though the pin is on Pinterest."""
    return _is_new_sign_in(workspace) or bool(_deferred(workspace, now))


def can_look_for_links(
    workspace: Workspace, connection: PinterestConnection, *, now: datetime
) -> bool:
    """A look could find more than the last one did."""
    if _is_new_sign_in(workspace):
        return True
    copying = _copying(workspace)
    settled = any(pin.id not in copying for pin in _deferred(workspace, now))
    return settled and connection.may_check(Environment.SANDBOX, now=now)


def _is_new_sign_in(workspace: Workspace) -> bool:
    return inventory_state.read(workspace).linked != _sign_in(workspace)


def _deferred(workspace: Workspace, now: datetime) -> list[Pin]:
    ids = frozenset(inventory_state.read(workspace).deferred)
    return [pin for pin in _unlinked(PinterestStore(workspace), now, LINK_BACK) if pin.id in ids]


def recover_links(workspace: Workspace, connection: PinterestConnection, *, now: datetime) -> None:
    """Once for each sign-in: the ids and links of the last 90 days' pins that have none, which a
    disconnect clears. A pin without its id has no stats, so until this is done no read of them
    is whole. A pin that couldn't be told is owed another look; one that isn't there is not."""
    sign_in = _sign_in(workspace)
    if not can_look_for_links(workspace, connection, now=now):
        return
    store = PinterestStore(workspace)
    production = Production(workspace, connection, now=now)
    wanted = _unlinked(store, now, LINK_BACK)
    listing = _listing(store, production, wanted) if wanted else None
    with WEEK_LOCK, production.committing():
        deferred: set[str] = set()
        if listing is not None:
            missing = _post_found(workspace, listing, wanted, now)
            deferred = {pin.id for pin in missing if listing.is_unsure(pin)}
            deferred |= _copying(workspace) & {pin.id for pin in wanted}
        inventory_state.set_linked(workspace, sign_in, deferred=sorted(deferred))


def _sign_in(workspace: Workspace) -> int:
    return auth_state.read(workspace, Environment.PRODUCTION).generation


def keep_to_own(workspace: Workspace, connection: PinterestConnection, *, now: datetime) -> None:
    """Undoes what was saved from the sandbox by mistake, and reads the account's boards again
    when one of them was: before any upload is made from them."""
    if connection.may_check(Environment.SANDBOX, now=now):
        try:
            refresh_sandbox(workspace, connection, now=now)
        except _UNREAD as exc:
            _log.warning("couldn't list the sandbox: %s", exc)
    with WEEK_LOCK:
        repair_locked(workspace)
    if not boards_are_due(workspace):
        return
    if not all(connection.may_check(environment, now=now) for environment in Environment):
        return  # they couldn't be told from the sandbox's
    production = Production(workspace, connection, now=now)
    try:
        boards = production.boards()
        with WEEK_LOCK, production.committing():
            save_boards_locked(workspace, boards, now=now)
    except _UNREAD as exc:
        _log.warning("couldn't read the account's boards: %s", exc)


def _unlinked(store: PinterestStore, now: datetime, back: timedelta) -> list[Pin]:
    return [
        pin
        for pin in store.pins_with(PINNED)
        if _wanted(pin) and pin.went_up_at is not None and now - back <= pin.went_up_at <= now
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
    since = min(pin.went_up_at for pin in pins if pin.went_up_at is not None) - _LIST_BACK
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
    if pin.went_up_at is None or found.created_at is None:
        return False
    return pin.went_up_at - _EARLY <= found.created_at <= pin.went_up_at + _LATEST


def _post_found(
    workspace: Workspace, listing: _Listing, sought: Sequence[Pin], now: datetime
) -> list[Pin]:
    """Records each of the ``sought`` pins that is in the listing, and its board; the others, as
    they are now. The listing was read without the lock, so a pin may have changed since, or one
    in the listing be known as the sandbox's by now. A pin whose own copy may be in the sandbox,
    unanswered, waits until that is known."""
    copying = _copying(workspace)
    store = PinterestStore(workspace)
    listing = replace(listing, pins=own_pins(store, listing.pins))
    pins = [
        pin
        for each in sought
        if each.id not in copying and (pin := store.pin(each.id)) is not None and _wanted(pin)
    ]
    matches = _matches(pins, listing, store.pinterest_ids())
    for pin in pins:
        if (found := matches.get(pin.id)) is not None:
            store.put_pin(_posted(pin, found))
    if matches:
        _record_boards(store, listing, matches.values(), now)
        settle_new_boards(store)
    return [pin for pin in pins if pin.id not in matches]


def _copying(workspace: Workspace) -> frozenset[str]:
    """The pins whose copy may be in the sandbox, unanswered."""
    claims = PostingLedger(workspace).claims(Environment.SANDBOX)
    return frozenset(claim.pin.id for claim in claims)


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
    if pin.went_up_at is None or found.created_at is None:
        return timedelta.max
    return abs(found.created_at - pin.went_up_at)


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
