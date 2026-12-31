"""Pins made in Pinterest's sandbox (D5, ADR-0082; technical design, *Sandbox posting*), whose
records are apart from the real pins: nothing here changes one."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any, Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.creating import (
    Body,
    Clock,
    Failed,
    Outcome,
    create,
    pin_body,
    settle,
)
from etsy_listings.core.application.pinterest.inventory import read_sandbox
from etsy_listings.core.clients.pinterest import (
    ApiPin,
    Environment,
    NewBoard,
    NewPin,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
    PinterestRateLimitedError,
    sandbox_board_name,
)
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest import inventory_state
from etsy_listings.core.pinterest.identity import AccountIdentity
from etsy_listings.core.pinterest.ledger import (
    Attempt,
    Made,
    NotMade,
    NotYet,
    PostingLedger,
    Several,
)
from etsy_listings.core.pinterest.model import Pin, SandboxKind, SandboxTest
from etsy_listings.core.pinterest.store import PinterestStore, write_sandbox_test
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

NO_VIDEO: Final = "Videos can't go in the sandbox"
_NOT_MADE: Final = "Pinterest didn't answer, and the copy isn't in the sandbox"
_SEVERAL: Final = "Pinterest didn't answer, and several pins in the sandbox could be the copy"


class SandboxCreate:
    """A copy of a pin in the sandbox. Two listings without it tell that it wasn't made."""

    environment: Final = Environment.SANDBOX
    may_repeat: Final = True

    def __init__(
        self,
        workspace: Workspace,
        client: PinterestClient,
        kind: SandboxKind = "shadow",
        *,
        clock: Clock,
    ) -> None:
        if client.environment is not Environment.SANDBOX:
            raise ValueError("test copies are made in the sandbox only")
        self.workspace = workspace
        self.kind = kind
        self.recorded: SandboxTest | None = None
        """The copy, once its outcome is saved."""
        self._client = client
        self._clock = clock
        self._sent: dict[str, Any] | None = None

    def body(self, pin: Pin) -> Body:
        if pin.pattern == "video":
            raise RefusedError(NO_VIDEO)
        return pin_body(self.workspace, pin)

    def list_pins(self, *, since: datetime) -> list[ApiPin]:  # noqa: ARG002 -- it is listed whole
        return read_sandbox(self.workspace, self._client, now=self._clock())

    def taken(self) -> frozenset[str]:
        return PinterestStore(self.workspace).sandbox_copy_ids()

    def board_id(self, name: str, *, sending: Callable[[], None]) -> str:
        """Its sandbox twin's."""
        identity = AccountIdentity(self.workspace)
        if (twin := identity.twin(name)) is not None:
            return twin
        sending()
        inventory_state.sandbox_written(self.workspace)
        named = sandbox_board_name(name)
        made = self._client.create_board(NewBoard(name=named))
        identity.made_sandbox_board(named, made.id, now=self._clock())
        return made.id

    def create(self, new: NewPin) -> ApiPin:
        self._sent = new.model_dump(exclude={"media_source"})
        inventory_state.sandbox_written(self.workspace)
        return self._client.create_pin(new)

    def committing(self) -> AbstractContextManager[None]:
        return self._client.committing()

    def is_recorded(self, attempt: Attempt, exc: Exception) -> bool:
        """A failure that may pass isn't: nothing was sent, or the service was busy for a shadow
        copy, which a later run makes."""
        if isinstance(exc, PinterestAuthError):
            return False
        if not isinstance(exc, PinterestError):
            return True
        busy = isinstance(exc, PinterestRateLimitedError) or not exc.sent
        return attempt.sent_at is not None and not (attempt.kind == "shadow" and busy)

    def record_locked(self, ledger: PostingLedger, attempt: Attempt, outcome: Outcome) -> None:
        """A row for the copy, and never a change to the pin."""
        if self._is_owed_again(attempt, outcome):
            ledger.release(attempt)
        elif not isinstance(outcome, NotYet):
            test = self._test(attempt, outcome)
            if ledger.finish(
                attempt, lambda conn: write_sandbox_test(conn, test, forgotten=attempt.forgotten)
            ):
                self.recorded = test
            if test.status == "failed":
                _log.warning("pin %s wasn't made in the sandbox: %s", test.pin_id, test.error)

    def _is_owed_again(self, attempt: Attempt, outcome: Outcome) -> bool:
        if not isinstance(outcome, NotMade | NotYet):
            return False
        # Only its board was sent, and the listing has put that on record.
        twin = AccountIdentity(self.workspace).twin(attempt.pin.board)
        if attempt.sent_at is None or (attempt.board_id is None and twin is not None):
            return True
        return isinstance(outcome, NotMade) and (attempt.kind == "shadow" or attempt.forgotten)

    def _test(self, attempt: Attempt, outcome: Outcome) -> SandboxTest:
        assert attempt.kind != "csv"
        pin, at = attempt.pin, self._clock()
        result: dict[str, Any] = {"status": "failed", "error": _NOT_MADE}
        if isinstance(outcome, Made):
            result = {"status": "made", "sandbox_pin_id": outcome.pin.id, "sent": self._sent}
            if self._sent is None:  # found later
                at = outcome.pin.created_at or at
        elif isinstance(outcome, Several):
            result = {"status": "uncertain", "error": _SEVERAL}
        elif isinstance(outcome, Failed):
            status = "skipped" if pin.pattern == "video" else "failed"
            result = {"status": status, "error": outcome.why}
        return SandboxTest(
            id=f"{pin.id}-{len(PinterestStore(self.workspace).sandbox_kinds(pin.id)) + 1}",
            pin_id=pin.id,
            kind=attempt.kind,
            created_at=at,
            board=pin.board,
            slot_at=pin.slot_at,
            revision=pin.revision,
            **result,
        )


def make_copy(  # noqa: PLR0913 -- the copy, the clock and what may have changed
    workspace: Workspace,
    client: PinterestClient,
    pin: Pin,
    kind: SandboxKind,
    *,
    clock: Clock,
    current: Callable[[], Pin | None] | None = None,
) -> SandboxTest | None:
    """Makes ``pin``, its board's sandbox twin first when there is none, and records how it
    went. ``current`` gives the pin as it is once no other copy is being made: it may have
    changed, or been made, while this waited, and ``None`` makes nothing. A refused sign-in is
    raised with nothing recorded, and so are a shadow copy's failure that may pass and any before
    something was sent. When no answer came, the attempt stays for :func:`settle_copies` and it is
    raised too."""
    route = SandboxCreate(workspace, client, kind, clock=clock)
    create(route, current or (lambda: pin), clock=clock)
    return route.recorded


def settle_copies(workspace: Workspace, connection: PinterestConnection, *, clock: Clock) -> None:
    """Finds out, from a new listing of the sandbox, what became of each create that had no
    answer. Once one is known to have made nothing it is given up, so a shadow copy is tried
    again."""
    if PostingLedger(workspace).open(Environment.SANDBOX):
        client = connection.client(Environment.SANDBOX)
        settle(SandboxCreate(workspace, client, clock=clock), clock=clock)


def shown_test(tests: Iterable[SandboxTest], *, shadowing: bool) -> SandboxTest | None:
    """What Pin details show of a pin's copies: the latest, while shadow posting runs or once the
    seller has made one, and at any time one that was late or went wrong."""
    made = list(tests)
    if not made:
        return None
    by_seller = any(test.kind == "post_now" for test in made)
    return made[-1] if shadowing or by_seller or _went_wrong(made[-1]) else None


def _went_wrong(test: SandboxTest) -> bool:
    return test.status in ("failed", "uncertain") or test.late_by is not None
