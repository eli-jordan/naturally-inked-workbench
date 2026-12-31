"""Where a pin is on its way to Pinterest, and every change to it (pinterest-architecture technical
design, *PR 4*): the only writer of its status and of what links it to the real pin."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

from etsy_listings.core.clients.pinterest import ApiPin
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest.matching import Missing, Several, Unsure
from etsy_listings.core.pinterest.model import (
    Candidate,
    Dispatch,
    LookAgain,
    LookReason,
    Pin,
    PinStatus,
)
from etsy_listings.core.pinterest.slots import EASTERN

PinState = Literal[
    "pending",
    "approved",
    "held",
    "sending",
    "uncertain",
    "didnt_post",
    "scheduled",
    "posted",
    "skipped",
    "missed",
    "removed",
]
LEAD: Final = timedelta(hours=3)
"""Pinterest can take about 2 hours to process a bulk CSV (spikes, S3), so a pin goes in an
upload only while its slot is more than 3 hours away."""
PUBLISH_CHECKS: Final = (
    timedelta(seconds=20),
    timedelta(minutes=1),
    timedelta(minutes=10),
    timedelta(minutes=30),
    timedelta(hours=1),
    timedelta(hours=2),
)
"""When a pin is looked for, from its slot time; one still missing at the last didn't post."""
UPLOADING: Final = "It's being uploaded to Pinterest"
UNANSWERED: Final = "It may be on Pinterest already"
DIDNT_POST: Final = "Didn't post"
NOT_POSTED: Final = f"{DIDNT_POST}: not on Pinterest 2 hours after its time"

_CANT_TELL: Final[dict[LookReason, str]] = {
    "sandbox_unread": (
        "The app can't tell whether it posted: Pinterest lists a pin like it that may be a test "
        "copy, and the sandbox can't be read. Run naturally-inked-workbench pinterest auth "
        "--sandbox-only on "
        "the PC"
    ),
    "board_unknown": (
        "The app can't tell whether it posted: Pinterest lists a pin like it, but not the board it "
        "is on. The app keeps looking"
    ),
    "went_up_late": (
        "The app can't tell whether it posted: a similar pin went up on {on}, more "
        "than a day after its time. Check on Pinterest whether it's this one"
    ),
}
_SHOWN_AFTER: Final = timedelta(days=7)
"""How long after its slot a pin not found on Pinterest keeps its week on the page."""
_WAITS: Final[frozenset[LookReason]] = frozenset({"sandbox_unread", "board_unknown", "unlisted"})
"""Another look may tell."""
_LOOK_AGAIN: Final = timedelta(minutes=10)
"""After the first look that couldn't tell; each wait after that is twice as long."""
_LOOK_DAILY: Final = timedelta(days=1)
_GIVE_UP: Final = timedelta(days=7)
"""How long after its slot the publish check looks for a pin nobody can tell. The look for links
goes on."""
_EDITABLE: Final[frozenset[PinStatus]] = frozenset({"pending", "approved", "skipped"})
"""One uploading, scheduled or posted has gone to Pinterest; a missed or removed one has no time
left."""

_MOVES: Final[dict[str, dict[PinStatus, PinStatus]]] = {
    "approve": {"pending": "approved"},
    "skip": {"pending": "skipped"},
    "review again": {"approved": "pending", "skipped": "pending"},
    "remove": {"pending": "removed", "approved": "removed"},
    "miss": {"pending": "dropped", "approved": "dropped"},
    "schedule": {"approved": "scheduled", "uploading": "scheduled"},
    "refuse": {"approved": "approved"},
    "retry": {"approved": "approved"},
    "post": {"approved": "posted"},
    "ask which": {"scheduled": "scheduled", "posted": "posted"},
    "choose": {"scheduled": "scheduled", "posted": "posted"},
    "find": {"scheduled": "posted", "posted": "posted"},
    "not find": {"scheduled": "scheduled"},
    "not link": {"scheduled": "scheduled", "posted": "posted"},
    "unlink": {"scheduled": "scheduled", "posted": "scheduled"},
}
"""The technical design's status diagram: where each move may start, and where it ends."""


class IllegalPinMoveError(RefusedError):
    def __init__(self, pin_id: str, start: PinStatus, end: PinStatus) -> None:
        super().__init__(f"pin {pin_id} can't move from {start} to {end}")


def _moved(pin: Pin, move: str, **changes: object) -> Pin:
    ends = _MOVES[move]
    if pin.status not in ends:
        raise IllegalPinMoveError(pin.id, pin.status, next(iter(ends.values())))
    return pin.model_copy(update={**changes, "status": ends[pin.status]})


# ---------------------------------------------------------------------------
# The seller's review, and the clock


def approved(pin: Pin, *, now: datetime) -> Pin:
    """The post turn waits 10 minutes after the week's last approval."""
    return _moved(pin, "approve", approved_at=now)


def skipped(pin: Pin) -> Pin:
    return _moved(pin, "skip")


def back_to_review(pin: Pin, *, proposing_board: bool = False) -> Pin:
    return _moved(pin, "review again", new_board=pin.new_board or proposing_board)


def removed(pin: Pin) -> Pin:
    return _moved(pin, "remove")


def missed(pin: Pin, why: str) -> Pin:
    """Its time came before it could go up."""
    return _moved(pin, "miss", error=why)


# ---------------------------------------------------------------------------
# Posting it


def scheduled(pin: Pin) -> Pin:
    """It is on Pinterest's schedule, so an earlier refusal doesn't stand."""
    return _moved(pin, "schedule", error=None)


def refused(pin: Pin, why: str) -> Pin:
    """Pinterest didn't take it. It stays approved, to go up again."""
    return _moved(pin, "refuse", error=why)


def retried(pin: Pin) -> Pin:
    return _moved(pin, "retry", error=None)


def posted_now(pin: Pin, made: ApiPin, *, at: datetime) -> Pin:
    """Post now's create, answered."""
    return _moved(pin, "post", posted_early=True, published_at=at, **_linked_to(made))


def said_posted(pin: Pin, sent: Dispatch) -> Pin:
    """The seller saw Post now's pin there. ``sent`` tells it from others until it is found."""
    return _moved(
        pin, "post", posted_early=True, published_at=sent.sent_at, error=None, dispatch=sent
    )


def several(pin: Pin, candidates: tuple[Candidate, ...]) -> Pin:
    """Several pins there could be it: the seller picks."""
    return _moved(pin, "ask which", dispatch=_sent(pin, candidates=candidates))


def chosen(pin: Pin, pinterest_id: str) -> Pin:
    """The one the seller picked or pasted. What was known when the pin was sent stays until
    Pinterest lists the pin under that id."""
    return _moved(
        pin,
        "choose",
        pinterest_id=pinterest_id,
        id_verified=False,
        url=_address_of(pinterest_id),
        look_again=None,
        dispatch=_sent(pin, chosen=pinterest_id, candidates=()),
    )


# ---------------------------------------------------------------------------
# Looking for it


@dataclass(frozen=True)
class Look:
    """A search of the account's pins that didn't find this one."""

    at: datetime
    sign_in: int
    """The production sign-in it was made under."""
    sandbox_signed_in: bool
    answer: Missing


def found(pin: Pin, made: ApiPin) -> Pin:
    return _moved(pin, "find", **_linked_to(made))


def not_found(pin: Pin, look: Look, *, by_seller: bool = False) -> Pin:
    """The publish check's look, or Check again's ``by_seller``, which uses up none of the
    checks."""
    if by_seller:
        over = pin.error is not None or pin.look_again is not None
        looked = _moved(pin, "not find", checked_again_at=look.at)
    else:
        checks = min(pin.checks + 1, len(PUBLISH_CHECKS))
        over = checks == len(PUBLISH_CHECKS)
        looked = _moved(pin, "not find", checks=checks)
    if not over:
        return looked
    again = _to_look_again(pin, look)
    if again.reason == "absent":
        return looked.model_copy(update={"error": NOT_POSTED, "look_again": None})
    return looked.model_copy(update={"error": None, "look_again": again})


def not_linked(pin: Pin, look: Look) -> Pin:
    """The look for links after a sign-in. Of a pin the publish check still looks for it only puts
    the next look off: what became of it is that check's to say, and to tell the seller."""
    again = _to_look_again(pin, look)
    if next_check_at(pin) is not None:
        waits = pin.look_again is not None and again.reason in _WAITS
        return _moved(pin, "not link", look_again=again) if waits else pin
    if pin.status == "scheduled" and again.reason == "absent":
        return _moved(pin, "not link", error=pin.error or NOT_POSTED, look_again=None)
    return _moved(pin, "not link", look_again=again)


def unlinked(pin: Pin) -> Pin:
    """Its id was a sandbox copy's: it is looked for again."""
    return _moved(
        pin,
        "unlink",
        pinterest_id=None,
        id_verified=False,
        url=None,
        checks=0,
        look_again=None,
        dispatch=None if pin.dispatch is None else _sent(pin, chosen=None),
    )


def _to_look_again(pin: Pin, look: Look) -> LookAgain:
    last, reason = pin.look_again, _why_not_found(pin, look.answer)
    in_a_row = last is not None and last.retry_at is not None and last.sign_in == look.sign_in
    looks = last.looks + 1 if last is not None and in_a_row else 1
    return LookAgain(
        reason=reason,
        looks=looks,
        retry_at=look.at + _look_wait(looks) if reason in _WAITS else None,
        sandbox_signed_in=look.sandbox_signed_in,
        sign_in=look.sign_in,
        went_up_on=_day_of(look.answer) if reason == "went_up_late" else None,
    )


def _why_not_found(pin: Pin, answer: Missing) -> LookReason:
    if isinstance(answer, Several):
        return "asked"
    if isinstance(answer, Unsure):
        return answer.reason
    if pin.status == "scheduled" or pin.dispatch is None:
        return "absent"
    return "asked" if pin.dispatch.candidates else "unlisted"


def _day_of(answer: Missing) -> str | None:
    if not isinstance(answer, Unsure) or answer.alike.created_at is None:
        return None
    on = answer.alike.created_at.astimezone(EASTERN)
    return f"{on:%b} {on.day}"


def _look_wait(looks: int) -> timedelta:
    """How long after the ``looks``-th look that couldn't tell the next one is."""
    doubled: int = 2 ** min(looks - 1, 10)
    return min(_LOOK_AGAIN * doubled, _LOOK_DAILY)


def _linked_to(made: ApiPin) -> dict[str, object]:
    return {
        "pinterest_id": made.id,
        "id_verified": True,
        "url": _address_of(made.id),
        "new_board": False,
        "error": None,
        "look_again": None,
        "dispatch": None,
        "checked_again_at": None,
    }


def _sent(pin: Pin, **changes: object) -> Dispatch:
    assert pin.dispatch is not None
    return pin.dispatch.model_copy(update=changes)


def _address_of(pinterest_id: str) -> str:
    return f"https://www.pinterest.com/pin/{pinterest_id}/"


# ---------------------------------------------------------------------------
# When it is looked for


@dataclass(frozen=True)
class SignedIn:
    """What a look could use now."""

    production: int
    """The sign-in, by its ``generation``."""
    sandbox: bool
    """It can be listed."""


def next_check_at(pin: Pin) -> datetime | None:
    """The publish check's next look, or ``None`` when it looks no more."""
    if pin.status != "scheduled" or pin.slot_at is None:
        return None
    if pin.look_again is not None and pin.error is None:
        again = pin.look_again.retry_at
        return None if again is None or again > pin.slot_at + _GIVE_UP else again
    if pin.checks < len(PUBLISH_CHECKS):
        return pin.slot_at + PUBLISH_CHECKS[pin.checks]
    # The seller chose another pin for it since the last check.
    return pin.slot_at + PUBLISH_CHECKS[-1] if pin.error is None else None


def is_check_due(pin: Pin, *, at: datetime, signed_in: SignedIn) -> bool:
    if pin.look_again is not None and pin.error is None and _may_tell(pin.look_again, signed_in):
        return pin.status == "scheduled"
    due = next_check_at(pin)
    return due is not None and at >= due


def is_link_due(pin: Pin, *, at: datetime, signed_in: SignedIn, new_sign_in: bool) -> bool:
    """``new_sign_in``: no pin has been looked for under this one yet."""
    last = pin.look_again
    if new_sign_in and (last is None or last.sign_in != signed_in.production):
        return True
    if next_check_at(pin) is not None:
        return False
    if last is None:
        return may_have_link(pin)
    return _may_tell(last, signed_in) or (last.retry_at is not None and at >= last.retry_at)


def may_have_link(pin: Pin) -> bool:
    """Its id is missing, or may be another pin's, though the pin may be on Pinterest. One the
    publish check still looks for isn't said to have gone up."""
    last = pin.look_again
    if last is None:
        return pin.status == "posted" and pin.verified_id is None
    if next_check_at(pin) is not None:
        return False
    return last.retry_at is not None or last.reason == "asked"


def _may_tell(last: LookAgain, signed_in: SignedIn) -> bool:
    """A sign-in since ``last`` is worth a look at once."""
    if last.retry_at is None:
        return False
    if last.sign_in != signed_in.production:
        return True
    return last.reason == "sandbox_unread" and signed_in.sandbox and not last.sandbox_signed_in


# ---------------------------------------------------------------------------
# Asking


@dataclass(frozen=True)
class Shown:
    state: PinState
    why: str | None = None
    due_at: datetime | None = None
    """When the app next changes the pin by itself."""


_PLAIN: Final[dict[PinStatus, PinState]] = {
    "pending": "pending",
    "approved": "approved",
    "skipped": "skipped",
    "uploading": "sending",
    "scheduled": "scheduled",
    "posted": "posted",
    "dropped": "missed",
    "removed": "removed",
}


def shown(pin: Pin, *, locked: str | None, asked: str | None, held: str | None) -> Shown:
    """``locked``: why a pin being posted can't change. ``asked``: what only the seller can say of
    it. ``held``: why an approved pin can't go up yet."""
    state, why = _state(pin, locked, asked, held)
    return Shown(state, why, _due_at(pin, locked=locked))


def _state(
    pin: Pin, locked: str | None, asked: str | None, held: str | None
) -> tuple[PinState, str | None]:
    if unsettled := asked or _unsettled(pin, locked):
        return "uncertain", unsettled
    if pin.status == "approved" and (locked or held):
        return ("sending", locked) if locked else ("held", held)
    if pin.status in ("approved", "scheduled") and pin.error is not None:
        return "didnt_post", pin.error
    state = _PLAIN[pin.status]
    return state, pin.error if state == "missed" else None


def _unsettled(pin: Pin, locked: str | None) -> str | None:
    return cant_tell(pin) or (locked if locked == UNANSWERED else None)


def cant_tell(pin: Pin) -> str | None:
    """What the seller reads of a pin that may be on Pinterest or not. A posted pin is there, and
    one with an error isn't, whatever the look for links made of it."""
    last = pin.look_again
    if last is None or pin.status != "scheduled" or pin.error is not None:
        return None
    text = _CANT_TELL.get(last.reason)
    return None if text is None else text.format(on=last.went_up_on)


def _due_at(pin: Pin, *, locked: str | None) -> datetime | None:
    if pin.slot_at is None:
        return None
    if pin.status == "approved" and locked is None:
        return pin.slot_at - LEAD
    given_up = pin.status == "scheduled" and pin.error is not None
    waits = pin.status in ("pending", "approved", "uploading", "scheduled")
    return pin.slot_at if waits and not given_up else None


def may_edit(pin: Pin, *, locked: str | None) -> bool:
    """The seller can still change its wording, board, image and day."""
    return locked is None and pin.status in _EDITABLE


def counts_as_pinned(status: PinStatus) -> bool:
    """Such a pin keeps its listing from another for 4 weeks (spec, *Which listings get
    pinned*)."""
    return status in ("scheduled", "posted")


def may_turn_up(pin: Pin, *, now: datetime) -> bool:
    """The app may still find it on Pinterest, so its week goes on."""
    if pin.status != "scheduled" or pin.slot_at is None:
        return False
    return now < pin.slot_at + _SHOWN_AFTER
