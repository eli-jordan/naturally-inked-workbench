"""Which of the pins Pinterest listed is one of the app's: the only matcher there is
(pinterest-architecture technical design, *PR 5: one lookup*)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final, Literal

from etsy_listings.core.clients.pinterest import ApiPin
from etsy_listings.core.pinterest.model import Candidate, Dispatch, Pin, same_words

SETTLE: Final = timedelta(minutes=5)
"""How long after a create left its pin may have been made. An attempt older than this without an
outcome is one the app stopped in the middle of."""
CLOCKS_APART: Final = timedelta(seconds=10)
"""How far Pinterest's clock may be behind this PC's."""
_EARLY: Final = timedelta(hours=1)
"""How long before its slot a pin may have been made and still be the one looked for."""
_LATEST: Final = timedelta(hours=24)
"""How long after its slot. The same listing is pinned again with the same words weeks later, so a
pin made after this is the seller's to look at, not the app's to take for this one."""


@dataclass(frozen=True)
class Sought:
    """A pin and how to tell it: by its id, by what was known when it was sent, or by its slot."""

    pin: Pin
    sent: Dispatch | None = None
    """Of a create whose outcome isn't known yet. The pin's own ``dispatch`` is of one that is."""

    @property
    def dispatch(self) -> Dispatch | None:
        return self.sent or self.pin.dispatch

    @property
    def about(self) -> datetime | None:
        """When it should have been made."""
        return self.pin.went_up_at if self.sent is None else self.sent.sent_at


@dataclass(frozen=True)
class Found:
    pin: ApiPin


@dataclass(frozen=True)
class Absent:
    pass


@dataclass(frozen=True)
class Several:
    """Nothing tells which of ``pins`` it is."""

    pins: tuple[ApiPin, ...]

    @property
    def candidates(self) -> tuple[Candidate, ...]:
        return tuple(Candidate(id=pin.id, created_at=pin.created_at) for pin in self.pins)


@dataclass(frozen=True)
class Unsure:
    """``alike`` may be the pin, but the app can't take it for it."""

    reason: Literal["sandbox_unread", "board_unknown", "went_up_late"]
    alike: ApiPin


type Missing = Absent | Several | Unsure
type Match = Found | Missing


@dataclass(frozen=True)
class Listing:
    """What one environment listed, and what is on record of it now."""

    pins: Sequence[ApiPin]
    recorded: frozenset[str]
    """The ids some pin of this environment is already known by."""
    boards: Mapping[str, str] = field(default_factory=dict)
    """The account's own: names by Pinterest's id."""
    unplaced: Mapping[str, str] = field(default_factory=dict)
    """Those that may be the sandbox's."""

    def match(self, sought: Sequence[Sought]) -> dict[str, Match]:
        """Each pin's answer, by the pin's id. No listed pin is two pins' answer."""
        could_be = {each.pin.id: self._could_be(each) for each in sought}
        # The closest in time may as well be another: the seller picks.
        sent = {each.pin.id for each in sought if each.dispatch is not None}
        answers: dict[str, Match] = {
            of: Several(pins) for of, pins in could_be.items() if of in sent and len(pins) > 1
        }
        rest = [each for each in sought if each.pin.id not in answers]
        answers |= _nearest(rest, could_be)
        return {each.pin.id: answers.get(each.pin.id) or self._missing(each) for each in sought}

    def _could_be(self, sought: Sought) -> tuple[ApiPin, ...]:
        return tuple(found for found in self.pins if self._is_it(sought, found))

    def _is_it(self, sought: Sought, found: ApiPin) -> bool:
        pin = sought.pin
        if sought.sent is not None:
            on_board = found.board_id is not None and found.board_id == sought.sent.board_id
            return (
                on_board
                and found.id not in self.recorded
                and is_alike(pin, found)
                and _is_in_time(sought, found)
            )
        if found.board_id not in self.boards:
            return False
        if (chosen := _chosen(pin)) is not None:
            return found.id == chosen
        if found.id in self.recorded:
            return found.id == pin.pinterest_id
        return self._is_on_its_board(pin, found) and _is_in_time(sought, found)

    def _is_on_its_board(self, pin: Pin, found: ApiPin) -> bool:
        """With the same title and link."""
        board = self.boards.get(found.board_id or "")
        return board is not None and same_words(board, pin.board) and is_alike(pin, found)

    def _missing(self, sought: Sought) -> Missing:
        if sought.sent is not None:
            return Absent()
        copies = [found for found in self.pins if self._may_be_a_copy(sought, found)]
        if copies:
            unread = next((found for found in copies if found.board_id in self.unplaced), None)
            if unread is not None:
                return Unsure("sandbox_unread", unread)
            return Unsure("board_unknown", copies[0])
        late = self._late_twin(sought.pin)
        return Absent() if late is None else Unsure("went_up_late", late)

    def _may_be_a_copy(self, sought: Sought, found: ApiPin) -> bool:
        """Like the pin, or under the id it has, on a board the app can't tell from the sandbox's:
        neither taken for it nor proof that it isn't there."""
        pin = sought.pin
        if found.board_id in self.boards:
            return False
        if found.id == pin.pinterest_id:
            return True
        if found.board_id is None or _chosen(pin) is not None:
            return False
        board = self.unplaced.get(found.board_id, pin.board)
        return same_words(board, pin.board) and is_alike(pin, found) and _is_in_time(sought, found)

    def _late_twin(self, pin: Pin) -> ApiPin | None:
        """The first pin just like a scheduled one that went up too long after its time to be taken
        for it."""
        if pin.status != "scheduled" or pin.slot_at is None:
            return None
        recent = pin.slot_at + _LATEST
        late = [
            (found.created_at, found.id, found)
            for found in self.pins
            if found.created_at is not None
            and found.created_at > recent
            and self._is_on_its_board(pin, found)
        ]
        return min(late, key=lambda each: each[:2])[2] if late else None


def is_alike(pin: Pin, found: ApiPin) -> bool:
    """The same title and link."""
    return found.link == pin.link and same_words(found.title or "", pin.title)


def _chosen(pin: Pin) -> str | None:
    """The one id the seller said it has, whatever else looks like it."""
    return None if pin.dispatch is None else pin.dispatch.chosen


def _is_in_time(sought: Sought, found: ApiPin) -> bool:
    if (sent := sought.dispatch) is not None:
        return _was_made_by(sent, found)
    at = sought.pin.went_up_at
    if at is None or found.created_at is None:
        return False
    return at - _EARLY <= found.created_at <= at + _LATEST


def _was_made_by(sent: Dispatch, found: ApiPin) -> bool:
    """Whether ``found``, if it has the same words, may be what a create without an answer made."""
    if found.created_at is None or found.id in sent.before:
        return False
    if sent.board_id is not None and found.board_id != sent.board_id:
        return False
    return sent.sent_at - CLOCKS_APART <= found.created_at <= sent.sent_at + SETTLE


def _nearest(
    sought: Sequence[Sought], could_be: Mapping[str, Sequence[ApiPin]]
) -> dict[str, Found]:
    """Where several could be a pin's own, the one whose id it has goes first, then the pair
    closest in time."""
    pairs = sorted(
        (
            (found.id != each.pin.pinterest_id, _apart(each, found), each.pin.id, found)
            for each in sought
            for found in could_be[each.pin.id]
        ),
        key=lambda pair: pair[:3],
    )
    matches: dict[str, Found] = {}
    taken: set[str] = set()
    for *_order, pin_id, found in pairs:
        if pin_id not in matches and found.id not in taken:
            matches[pin_id] = Found(found)
            taken.add(found.id)
    return matches


def _apart(sought: Sought, found: ApiPin) -> timedelta:
    if sought.about is None or found.created_at is None:
        return timedelta.max
    return abs(found.created_at - sought.about)
