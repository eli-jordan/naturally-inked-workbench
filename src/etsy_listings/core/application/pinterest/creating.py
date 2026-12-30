"""What making a pin through Pinterest's API takes, in the sandbox or for real (technical design,
*Making a pin*; ADR-0082)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Final

from etsy_listings.core.application.pinterest.config import shop_listings
from etsy_listings.core.clients.pinterest import ApiPin, NewPin
from etsy_listings.core.errors import MissingError, RefusedError
from etsy_listings.core.pinterest.ledger import Claim, PostingLedger
from etsy_listings.core.pinterest.model import Pin, same_words
from etsy_listings.core.pinterest.pin_payload import new_pin
from etsy_listings.core.workspace.workspace import Workspace

MAKING: Final = threading.Lock()
"""One pin at a time, so two on the same new board don't both make it."""
SETTLE: Final = timedelta(minutes=5)
"""How long after an unanswered create its pin may still turn up in Pinterest's list."""
CLOCKS_APART: Final = timedelta(minutes=2)
"""How far Pinterest's clock may be behind this PC's."""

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

    def sending(self, board_id: str | None = None) -> None:
        """Called before each create: the board's, then with ``board_id`` the pin's."""
        self._update(sent_at=self._clock(), board_id=board_id)

    def unanswered(self, why: str) -> None:
        self._update(unanswered=why)

    def release(self) -> None:
        self._ledger.release(self.claim)

    def _update(self, **changes: object) -> None:
        self.claim = self.claim.model_copy(update=changes)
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


def made_by(claim: Claim, listed: Sequence[ApiPin], taken: frozenset[str]) -> ApiPin | None:
    """The pin that the claim's unanswered create made: the first on its board since with its
    title and link that isn't ``taken``. None when only its board was sent."""
    if claim.board_id is None or claim.sent_at is None:
        return None
    since = claim.sent_at - CLOCKS_APART
    found = [
        (pin.created_at, pin.id, pin)
        for pin in listed
        if pin.id not in taken and pin.created_at is not None and pin.created_at >= since
        if (pin.board_id, pin.link) == (claim.board_id, claim.pin.link)
        if same_words(pin.title or "", claim.pin.title)
    ]
    return min(found, key=lambda each: each[:2])[2] if found else None


def is_unanswered(claim: Claim, now: datetime) -> bool:
    """Its poster has gone, whether it heard no answer or the app stopped before one came."""
    if claim.unanswered is not None:
        return True
    return now >= (claim.sent_at or claim.claimed_at) + SETTLE


def is_settled(claim: Claim, now: datetime) -> bool:
    """A pin it made would be listed by now."""
    return claim.sent_at is None or now >= claim.sent_at + SETTLE
