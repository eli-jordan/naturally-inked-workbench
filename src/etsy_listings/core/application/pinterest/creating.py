"""What making a pin through Pinterest's API takes, in the sandbox or for real (technical design,
*Making a pin*; ADR-0082)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Final

from etsy_listings.core.application.pinterest.config import shop_listings
from etsy_listings.core.clients.pinterest import ApiPin, NewPin
from etsy_listings.core.errors import MissingError, RefusedError
from etsy_listings.core.pinterest.ledger import Claim, PostingLedger
from etsy_listings.core.pinterest.model import Candidate, Dispatch, Pin, same_words
from etsy_listings.core.pinterest.pin_payload import new_pin
from etsy_listings.core.workspace.workspace import Workspace

MAKING: Final = threading.Lock()
"""One pin at a time, so two on the same new board don't both make it."""
SETTLE: Final = timedelta(minutes=5)
"""How long after a create left its pin may have been made. A claim older than this without an
outcome is one the app stopped in the middle of."""
CLOCKS_APART: Final = timedelta(seconds=10)
"""How far Pinterest's clock may be behind this PC's."""
LOOKS_APART: Final = timedelta(seconds=30)
"""Pinterest lists a new pin within about 2 seconds, but one listing without it proves little."""

type Clock = Callable[[], datetime]


class ClaimedError(RefusedError):
    """Another poster has the pin, or nobody knows yet whether the last one posted it."""

    def __init__(self, pin_id: str) -> None:
        super().__init__(
            f"The app is still finding out whether Pinterest already has pin {pin_id}. "
            "Try again in a few minutes."
        )


class Attempt:
    """A pin claimed for posting. What is about to be sent is on record before it goes."""

    def __init__(self, ledger: PostingLedger, claim: Claim, clock: Clock) -> None:
        if not ledger.claim(claim):
            raise ClaimedError(claim.pin.id)
        self._ledger = ledger
        self._clock = clock
        self.claim = claim

    def listed(self, pins: Iterable[ApiPin]) -> None:
        """What is on Pinterest before anything is sent."""
        self._update(before=tuple(pin.id for pin in pins if _alike(self.claim, pin)))

    def sending(self, board_id: str | None = None) -> None:
        """Called before each create: the board's, then with ``board_id`` the pin's."""
        self._update(sent_at=self._clock(), board_id=board_id)

    def unanswered(self, why: str) -> None:
        self._update(unanswered=why)

    def release(self) -> None:
        self._ledger.release(self.claim)

    def _update(self, **changes: object) -> None:
        # A disconnect meanwhile may have changed what becomes of it.
        held = self._ledger.claim_on(self.claim.environment, self.claim.pin.id) or self.claim
        self.claim = held.model_copy(update=changes)
        self._ledger.update(self.claim)


def pin_body(workspace: Workspace, pin: Pin) -> Callable[[str], NewPin]:
    """The pin as Pinterest takes it, once its board's id is known."""
    try:
        jpeg = workspace.resolve(pin.media.file or "", workspace.root).read_bytes()
    except (OSError, ValueError) as exc:
        raise MissingError("the pin's picture isn't on this PC") from exc
    titles = (each.title for each in shop_listings(workspace) if each.name == pin.listing_name)
    etsy_title = next(titles, "") or pin.title
    return lambda board_id: new_pin(pin, board_id=board_id, etsy_title=etsy_title, jpeg=jpeg)


def made_by(claim: Claim, listed: Iterable[ApiPin], taken: frozenset[str]) -> list[ApiPin]:
    """The pins that the claim's unanswered create may have made: on its board, with its title and
    link, made just after it left, and neither there before nor ``taken``. None when only its
    board was sent. With several, nothing tells which it is."""
    if claim.board_id is None or claim.sent_at is None:
        return []
    sent = dispatch_of(claim)
    return [
        pin
        for pin in listed
        if pin.id not in taken and may_have_made(sent, pin) and _alike(claim, pin)
    ]


def dispatch_of(claim: Claim) -> Dispatch:
    return Dispatch(
        sent_at=claim.sent_at or claim.claimed_at, board_id=claim.board_id, before=claim.before
    )


def may_have_made(sent: Dispatch, pin: ApiPin) -> bool:
    """Whether ``pin``, if it has the same words, may be what a create without an answer made."""
    if pin.created_at is None or pin.id in sent.before:
        return False
    if sent.board_id is not None and pin.board_id != sent.board_id:
        return False
    return sent.sent_at - CLOCKS_APART <= pin.created_at <= sent.sent_at + SETTLE


def candidates_of(pins: Iterable[ApiPin]) -> tuple[Candidate, ...]:
    return tuple(Candidate(id=pin.id, created_at=pin.created_at) for pin in pins)


def _alike(claim: Claim, pin: ApiPin) -> bool:
    return pin.link == claim.pin.link and same_words(pin.title or "", claim.pin.title)


def is_unanswered(claim: Claim, now: datetime) -> bool:
    """Its poster has gone, whether it heard no answer or the app stopped before one came."""
    if claim.unanswered is not None:
        return True
    return now >= (claim.sent_at or claim.claimed_at) + SETTLE


def is_absent(ledger: PostingLedger, claim: Claim, looked_at: datetime) -> bool:
    """Whether a sandbox create made nothing, now that a listing asked for at ``looked_at`` doesn't
    have its pin: only a second one, :data:`LOOKS_APART` after the first, says so."""
    if claim.absent_at is None:
        ledger.update(claim.model_copy(update={"absent_at": looked_at}))
        return False
    return looked_at >= claim.absent_at + LOOKS_APART
