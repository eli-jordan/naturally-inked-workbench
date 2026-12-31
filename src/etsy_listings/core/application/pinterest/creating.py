"""Making a pin through Pinterest's API, in the sandbox or for real, and finding out what became of
one that had no answer (technical design, *Making a pin*; ADR-0083)."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Protocol

from etsy_listings.core.application.pinterest.config import shop_listings
from etsy_listings.core.application.pinterest.locks import MAKING_LOCK, WEEK_LOCK
from etsy_listings.core.application.pinterest.lookup import Clock, Snapshot
from etsy_listings.core.clients.pinterest import (
    ApiPin,
    Environment,
    NewPin,
    PinterestAuthError,
    PinterestError,
    PinterestSignedOutError,
)
from etsy_listings.core.errors import MissingError, RefusedError
from etsy_listings.core.pinterest.ledger import (
    Attempt,
    AttemptKind,
    Made,
    PostingLedger,
    Verdict,
)
from etsy_listings.core.pinterest.matching import CLOCKS_APART, Sought
from etsy_listings.core.pinterest.model import Pin
from etsy_listings.core.pinterest.pin_payload import new_pin
from etsy_listings.core.workspace.workspace import Workspace

_LOOK_BACK: Final = timedelta(hours=1)
"""Pins like the one about to be posted that are older can't be taken for it."""

type Body = Callable[[str], NewPin]


@dataclass(frozen=True)
class Failed:
    """It wasn't made, for a reason that lasts."""

    why: str


type Outcome = Verdict | Failed


class CreateRoute(Protocol):
    """Where a pin is created: what differs between the sandbox and the account."""

    @property
    def workspace(self) -> Workspace: ...
    @property
    def environment(self) -> Environment: ...
    @property
    def kind(self) -> AttemptKind: ...
    @property
    def may_repeat(self) -> bool:
        """The app may decide by itself that a create made nothing."""
        ...

    def body(self, pin: Pin) -> Body:
        """The pin as it is sent once its board's id is known, or raises when it can't be."""
        ...

    def look(self, *, since: datetime) -> Snapshot:
        """The run's one listing of the environment's pins."""
        ...

    def board_id(self, name: str, *, sending: Callable[[], None]) -> str:
        """The board's id, made first when there is none. ``sending`` is called before that."""
        ...

    def create(self, new: NewPin) -> ApiPin: ...
    def committing(self) -> AbstractContextManager[None]: ...
    def is_recorded(self, attempt: Attempt, exc: Exception) -> bool:
        """Whether a failure that made nothing is the pin's outcome. Otherwise the pin is free
        again and the caller hears of it."""
        ...

    def record_locked(self, ledger: PostingLedger, attempt: Attempt, outcome: Outcome) -> None:
        """Saves the outcome through ``ledger.finish``."""
        ...


def create(
    route: CreateRoute, current: Callable[[], Pin | None], *, clock: Clock
) -> Outcome | None:
    """One pin: attempt, list, board, create, record. ``None`` when ``current`` has no pin once no
    other is being made. Raises when no answer came, with the attempt left for :func:`settle`, and
    when it failed without an outcome to record."""
    ledger = PostingLedger(route.workspace)
    with MAKING_LOCK:
        with WEEK_LOCK:
            if (pin := current()) is None:
                return None
            attempt = ledger.attempt(route.kind, route.environment, pin, now=clock())
        making = _Making(route, ledger, attempt, clock)
        outcome = making.run()
        try:
            with WEEK_LOCK, route.committing():
                route.record_locked(ledger, making.attempt, outcome)
        except PinterestSignedOutError as exc:
            ledger.unanswered(making.attempt, str(exc))
            raise
    return outcome


class _Making:
    def __init__(
        self, route: CreateRoute, ledger: PostingLedger, attempt: Attempt, clock: Clock
    ) -> None:
        self._route = route
        self._ledger = ledger
        self._clock = clock
        self.attempt = attempt

    def run(self) -> Made | Failed:
        try:
            return Made(self._sent())
        except (PinterestError, PinterestAuthError, MissingError, RefusedError) as exc:
            if self._may_have_worked(exc):
                self._ledger.unanswered(self.attempt, str(exc))
                raise
            if not self._route.is_recorded(self.attempt, exc):
                self._ledger.release(self.attempt)
                raise
            return Failed(str(exc))

    def _sent(self) -> ApiPin:
        pin, route = self.attempt.pin, self._route
        body = route.body(pin)
        there = route.look(since=self._clock() - _LOOK_BACK)
        self.attempt = self._ledger.listed(self.attempt, there.like(pin))
        board_id = route.board_id(pin.board, sending=self._sending)
        new = body(board_id)
        self._sending(board_id)
        return route.create(new)

    def _sending(self, board_id: str | None = None) -> None:
        self.attempt = self._ledger.sending(self.attempt, now=self._clock(), board_id=board_id)

    def _may_have_worked(self, exc: Exception) -> bool:
        sent = self.attempt.sent_at is not None
        return sent and isinstance(exc, PinterestError) and exc.may_have_worked


def settle(route: CreateRoute, *, clock: Clock) -> None:
    """What became of each create in the route's environment that had no answer, from one listing
    begun after it left."""
    ledger = PostingLedger(route.workspace)
    with MAKING_LOCK:
        now = clock()
        waiting = [each for each in ledger.open(route.environment) if each.is_unsettled(now)]
        if not waiting:
            return
        since = min(attempt.dispatch.sent_at for attempt in waiting) - CLOCKS_APART
        look = route.look(since=since)
        with WEEK_LOCK, look.committing():
            answers = look.match_locked([Sought(each.pin, each.dispatch) for each in waiting])
            for attempt in waiting:
                if attempt.dispatch.sent_at > look.looked_at:
                    continue
                verdict = ledger.judge(
                    attempt,
                    answers[attempt.pin.id],
                    looked_at=look.looked_at,
                    may_repeat=route.may_repeat,
                )
                route.record_locked(ledger, attempt, verdict)


def pin_body(workspace: Workspace, pin: Pin) -> Body:
    """The pin as Pinterest takes it, once its board's id is known."""
    try:
        jpeg = workspace.resolve(pin.media.file or "", workspace.root).read_bytes()
    except (OSError, ValueError) as exc:
        raise MissingError("the pin's picture isn't on this PC") from exc
    titles = (each.title for each in shop_listings(workspace) if each.name == pin.listing_name)
    etsy_title = next(titles, "") or pin.title
    return lambda board_id: new_pin(pin, board_id=board_id, etsy_title=etsy_title, jpeg=jpeg)
