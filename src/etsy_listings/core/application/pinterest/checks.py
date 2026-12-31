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
from typing import Final, Literal

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.inventory import (
    Production,
    refresh_sandbox,
    repair_locked,
    save_boards_locked,
    settle_new_boards_locked,
)
from etsy_listings.core.application.pinterest.locks import WEEK_LOCK
from etsy_listings.core.application.pinterest.weeks import (
    DIDNT_POST,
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
from etsy_listings.core.pinterest import auth_state, inventory_state
from etsy_listings.core.pinterest.identity import AccountBoards, AccountIdentity
from etsy_listings.core.pinterest.inventory_state import LinkLook, LinkReason
from etsy_listings.core.pinterest.ledger import candidates_of, may_have_made
from etsy_listings.core.pinterest.model import (
    Pin,
    Readback,
    Unsure,
    UnsureReason,
    moved,
    same_words,
)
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
        """Like ``pin``, or under the id it has, on a board the app can't tell from the sandbox's:
        neither taken for it nor proof that it didn't post."""
        if found.board_id in self.boards:
            return False
        if found.id == pin.pinterest_id:
            return True
        if found.board_id is None or _chosen(pin) is not None:
            return False
        board = self.unsure.get(found.board_id, pin.board)
        return same_words(board, pin.board) and _same_words(pin, found) and _in_time(pin, found)

    def why_unsure(self, pin: Pin) -> Literal["sandbox_unread", "board_unknown"] | None:
        copies = [found for found in self.pins if self.may_be_a_copy(pin, found)]
        if not copies:
            return None
        unread = any(found.board_id in self.unsure for found in copies)
        return "sandbox_unread" if unread else "board_unknown"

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
    production = Production(workspace, connection, now=now)
    try:
        listing = _listing(workspace, production, due)
        with WEEK_LOCK, production.committing():
            missing = _post_found_locked(workspace, listing, due, now)
            look = _Look(listing, now, sandbox=connection.can_read(Environment.SANDBOX))
            missed = [_missed(store, pin, look) for pin in missing]
    except _UNREAD as exc:
        _log.warning("couldn't look for %d pins on Pinterest: %s", len(due), exc)
        return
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
        if (reason := self.listing.why_unsure(pin)) is not None:
            text = _MAY_BE_A_COPY if reason == "sandbox_unread" else _BOARD_UNKNOWN
            return self._unsure(pin, reason, text)
        if (late := _late_twin(pin, self.listing)) is not None:
            text = _WENT_UP_LATE.format(on=late.astimezone(EASTERN))
            return {"error": None, "unsure": Unsure(reason="went_up_late", text=text)}
        return {"error": NOT_POSTED, "unsure": None}

    def _unsure(self, pin: Pin, reason: UnsureReason, text: str) -> dict[str, object]:
        assert pin.slot_at is not None
        looks = 1 if pin.unsure is None else pin.unsure.looks + 1
        wait = _wait(looks)
        over = self.at + wait > pin.slot_at + _GIVE_UP
        unsure = Unsure(
            reason=reason,
            text=text,
            looks=looks,
            retry_at=None if over else self.at + wait,
            sandbox_signed_in=self.sandbox,
        )
        return {"error": None, "unsure": unsure}


def _wait(looks: int) -> timedelta:
    doubled: int = 2 ** min(looks - 1, 10)
    return min(_LOOK_AGAIN * doubled, _LOOK_DAILY)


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
    production = Production(workspace, connection, now=now)
    try:
        listing = _listing(workspace, production, [pin])
        with WEEK_LOCK, production.committing():
            look = _Look(listing, now, sandbox=connection.can_read(Environment.SANDBOX))
            for missing in _post_found_locked(workspace, listing, [pin], now):
                over = missing.error is not None or missing.unsure is not None
                update = look.outcome(missing) if over else {}
                store.put_pin(missing.model_copy(update={**update, "checked_again_at": now}))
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
        listing = _listing(workspace, production, wanted, boards) if wanted else None
        with WEEK_LOCK, production.committing():
            save_boards_locked(workspace, boards, now=now)
            if listing is not None:
                _post_found_locked(workspace, listing, wanted, now)
            done = Readback(on=on, sent_at=now, done_at=now)
            week = existing_week(store, weeks[0].id)
            store.put_week(week.model_copy(update={"readback": done}))
    except _UNREAD as exc:
        _log.warning("Monday's read of Pinterest waits: %s", exc)


def links_due(workspace: Workspace, *, now: datetime) -> bool:
    """A pin's id may be missing, or be another pin's, though the pin is on Pinterest."""
    links = _Links(workspace, now)
    return links.new_sign_in or any(links.is_unresolved(pin) for pin in links.wanted)


def can_look_for_links(
    workspace: Workspace, connection: PinterestConnection, *, now: datetime
) -> bool:
    """A look could find more than the last one did."""
    links = _Links(workspace, now)
    sandbox = connection.may_check(Environment.SANDBOX, now=now)
    return links.new_sign_in or bool(links.due(now, sandbox=sandbox))


def recover_links(workspace: Workspace, connection: PinterestConnection, *, now: datetime) -> None:
    """Finds and verifies the ids and links of the last 90 days' pins: of all without one once
    for each sign-in, and then of those posted since and those whose next look has come. A pin
    without a verified id has no stats, so until each is found, or known not to be there, no read
    of them is whole."""
    links = _Links(workspace, now)
    due = links.due(now, sandbox=connection.may_check(Environment.SANDBOX, now=now))
    if not due and not links.new_sign_in:
        return
    store = PinterestStore(workspace)
    production = Production(workspace, connection, now=now)
    listing = _listing(workspace, production, due) if due else None
    with WEEK_LOCK, production.committing():
        looks = links.others(due)
        if listing is not None:
            missing = _post_found_locked(workspace, listing, due, now)
            signed_in = connection.can_read(Environment.SANDBOX)
            for pin in _as_now(store, missing):
                looks.append(links.missed(pin, listing, now, sandbox=signed_in))
        inventory_state.set_linked(workspace, links.sign_in, looks)


class _Links:
    """The last 90 days' pins without a verified id and a link, and how the last look for each
    went."""

    def __init__(self, workspace: Workspace, now: datetime) -> None:
        state = inventory_state.read(workspace)
        self.sign_in = auth_state.read(workspace, Environment.PRODUCTION).generation
        self.new_sign_in = state.linked != self.sign_in
        self.wanted = _unlinked(PinterestStore(workspace), now, LINK_BACK)
        self._looks = {} if self.new_sign_in else {look.pin_id: look for look in state.looks}

    def is_unresolved(self, pin: Pin) -> bool:
        look = self._last(pin)
        if look is None:
            return pin.status == "posted" and pin.verified_id is None
        return look.reason != "absent"

    def due(self, now: datetime, *, sandbox: bool) -> list[Pin]:
        """``sandbox``: it can be listed now."""
        if self.new_sign_in:
            return self.wanted
        return [pin for pin in self.wanted if self._is_due(pin, now, sandbox=sandbox)]

    def others(self, due: Sequence[Pin]) -> list[LinkLook]:
        """What stands of the pins not looked for this time."""
        looked = {pin.id for pin in due}
        kept = (self._last(pin) for pin in self.wanted if pin.id not in looked)
        return [look for look in kept if look is not None]

    def missed(self, pin: Pin, listing: _Listing, now: datetime, *, sandbox: bool) -> LinkLook:
        last, reason = self._last(pin), _why_unlinked(pin, listing)
        looks = 1 if last is None or last.reason != reason else last.looks + 1
        return LinkLook(
            pin_id=pin.id,
            pinterest_id=pin.pinterest_id,
            reason=reason,
            looks=looks,
            retry_at=None if reason in ("absent", "asked") else now + _wait(looks),
            sandbox_signed_in=sandbox,
        )

    def _last(self, pin: Pin) -> LinkLook | None:
        """``None`` too once the pin has got another id, which nobody has looked for."""
        look = self._looks.get(pin.id)
        return look if look is not None and look.pinterest_id == pin.pinterest_id else None

    def _is_due(self, pin: Pin, now: datetime, *, sandbox: bool) -> bool:
        look = self._last(pin)
        if look is None:
            return self.is_unresolved(pin)
        if look.reason == "sandbox_unread" and sandbox and not look.sandbox_signed_in:
            return True
        return look.retry_at is not None and now >= look.retry_at


def _why_unlinked(pin: Pin, listing: _Listing) -> LinkReason:
    if (reason := listing.why_unsure(pin)) is not None:
        return reason
    if pin.dispatch is None:
        return "absent"
    return "asked" if pin.dispatch.candidates else "unlisted"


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
    sandbox = connection.may_check(Environment.SANDBOX, now=now)
    if not AccountIdentity(workspace).boards_are_due(sandbox_readable=sandbox, now=now):
        return
    if not connection.may_check(now=now):
        return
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
        return pin.verified_id is None or pin.url is None
    return pin.status == "scheduled"


# ---------------------------------------------------------------------------
# Finding pins in the account's list


def _listing(
    workspace: Workspace,
    production: Production,
    pins: Sequence[Pin],
    boards: AccountBoards | None = None,
) -> _Listing:
    """The pins made since a day before the oldest of ``pins``, and the account's own boards by
    id: read only when a pin that may be one of ``pins`` is on a board the app doesn't know."""
    since = min(pin.went_up_at for pin in pins if pin.went_up_at is not None) - _LIST_BACK
    listed = production.pins(since=since)
    identity = AccountIdentity(workspace)
    names = identity.own_board_names()
    unknown = any(
        found.board_id not in names and (_same_words(pin, found) or found.id == pin.pinterest_id)
        for pin in pins
        for found in listed
    )
    if boards is None and unknown:
        boards = production.boards()
    unplaced = () if boards is None else boards.unplaced
    return _Listing(
        identity.own_pins(listed),
        identity.own_board_names(),
        {board.id: board.name for board in unplaced},
    )


def _same_words(pin: Pin, found: ApiPin) -> bool:
    """The same title and link."""
    return found.link == pin.link and same_words(found.title or "", pin.title)


def _in_time(pin: Pin, found: ApiPin) -> bool:
    if pin.dispatch is not None:
        return may_have_made(pin.dispatch, found)
    if pin.went_up_at is None or found.created_at is None:
        return False
    return pin.went_up_at - _EARLY <= found.created_at <= pin.went_up_at + _LATEST


def _post_found_locked(
    workspace: Workspace, listing: _Listing, sought: Sequence[Pin], now: datetime
) -> list[Pin]:
    """Records each of the ``sought`` pins that is in the listing, and its board; the others, as
    they are now. The listing was read without the lock, so a pin may have changed since, or one
    in the listing be known as the sandbox's by now. Only what is on one of the account's own
    boards is taken, so a copy the sandbox may hold can't be, answered or not."""
    store, identity = PinterestStore(workspace), AccountIdentity(workspace)
    listing = replace(listing, pins=identity.own_pins(listing.pins))
    pins = _as_now(store, sought)
    recorded = store.pinterest_ids()
    several = _ask_which(store, pins, listing, recorded)
    matches = _matches([p for p in pins if p.id not in several], listing, recorded)
    missing = [pin for pin in pins if pin.id not in matches]
    for pin in pins:
        if pin.id in matches:
            store.put_pin(_posted(pin, matches[pin.id]))
    if matches:
        _record_boards(identity, listing, matches.values(), now)
        settle_new_boards_locked(workspace)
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
    identity: AccountIdentity, listing: _Listing, found: Iterable[ApiPin], now: datetime
) -> None:
    for board_id in {pin.board_id for pin in found}:
        if board_id is not None and (name := listing.boards.get(board_id)) is not None:
            identity.made_board(ApiBoard(id=board_id, name=name), now=now)


def _matches(pins: Sequence[Pin], listing: _Listing, recorded: frozenset[str]) -> dict[str, ApiPin]:
    """Each pin's own in the listing, by the pin's id. Where several could be, the one whose id
    it has goes first, then the pair closest in time, and nothing in the listing is two pins'."""
    pairs = sorted(
        (
            (found.id != pin.pinterest_id, _apart(pin, found), pin.id, found)
            for pin in pins
            for found in listing.pins
            if _is_same(pin, found, listing, recorded)
        ),
        key=lambda pair: pair[:3],
    )
    matches: dict[str, ApiPin] = {}
    taken: set[str] = set()
    for *_order, pin_id, found in pairs:
        if pin_id not in matches and found.id not in taken:
            matches[pin_id] = found
            taken.add(found.id)
    return matches


def _is_same(pin: Pin, found: ApiPin, listing: _Listing, recorded: frozenset[str]) -> bool:
    if (chosen := _chosen(pin)) is not None:
        return found.id == chosen and found.board_id in listing.boards
    if found.id in recorded:
        return found.id == pin.pinterest_id and found.board_id in listing.boards
    return _in_time(pin, found) and listing.is_alike(pin, found)


def _chosen(pin: Pin) -> str | None:
    """The one id the seller said it has, whatever else looks like it."""
    return None if pin.dispatch is None else pin.dispatch.chosen


def _apart(pin: Pin, found: ApiPin) -> timedelta:
    if pin.went_up_at is None or found.created_at is None:
        return timedelta.max
    return abs(found.created_at - pin.went_up_at)


def _posted(pin: Pin, found: ApiPin) -> Pin:
    posted = pin if pin.status == "posted" else moved(pin, "posted")
    return posted.model_copy(
        update={
            "pinterest_id": found.id,
            "id_verified": True,
            "url": f"https://www.pinterest.com/pin/{found.id}/",
            "new_board": False,
            "error": None,
            "unsure": None,
            "dispatch": None,
            "checked_again_at": None,
        }
    )
