"""Pins made in Pinterest's sandbox (D5, ADR-0082; technical design, *Sandbox posting*), whose
records are apart from the real pins: nothing here changes one."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.creating import (
    MAKING,
    Attempt,
    Clock,
    is_settled,
    is_unanswered,
    made_by,
    pin_body,
)
from etsy_listings.core.application.pinterest.inventory import read_sandbox
from etsy_listings.core.clients.pinterest import (
    ApiPin,
    Environment,
    NewBoard,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
    PinterestRateLimitedError,
    PinterestSignedOutError,
)
from etsy_listings.core.errors import MissingError
from etsy_listings.core.pinterest import inventory_state
from etsy_listings.core.pinterest.ledger import Claim, PostingLedger
from etsy_listings.core.pinterest.model import Pin, SandboxKind, SandboxTest
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

NO_VIDEO: Final = "Videos can't go in the sandbox"
_NOT_MADE: Final = "Pinterest didn't answer, and the copy isn't in the sandbox"


def make_copy(
    workspace: Workspace, client: PinterestClient, pin: Pin, kind: SandboxKind, *, clock: Clock
) -> SandboxTest:
    """Makes ``pin``, its board first when the sandbox hasn't one of that name, and records how
    it went. A refused sign-in is raised with nothing recorded, and so is a shadow copy's failure
    that may pass. When no answer came, the claim stays for :func:`settle_copies` and it is
    raised too."""
    if client.environment is not Environment.SANDBOX:
        raise ValueError("test copies are made in the sandbox only")
    ledger = PostingLedger(workspace)
    claim = Claim(environment=Environment.SANDBOX, kind=kind, pin=pin, claimed_at=clock())
    with MAKING:
        attempt = Attempt(ledger, claim, clock)
        try:
            result = _made(workspace, client, pin, attempt)
        except PinterestAuthError:
            attempt.release()
            raise
        except (PinterestError, MissingError) as exc:
            if _is_unknown(exc):
                attempt.unanswered(str(exc))
                raise
            if kind == "shadow" and _may_pass(exc):
                attempt.release()
                raise
            result = {"status": "failed", "error": str(exc)}
        try:
            with client.committing():
                return _record(workspace, attempt.claim, clock(), result)
        except PinterestSignedOutError as exc:
            attempt.unanswered(str(exc))
            raise


def _is_unknown(exc: Exception) -> bool:
    return isinstance(exc, PinterestError) and exc.may_have_worked


def _may_pass(exc: Exception) -> bool:
    """Pinterest was busy or out of reach, and has made nothing."""
    if not isinstance(exc, PinterestError):
        return False
    return isinstance(exc, PinterestRateLimitedError) or not exc.sent


def _made(
    workspace: Workspace, client: PinterestClient, pin: Pin, attempt: Attempt
) -> dict[str, Any]:
    if pin.pattern == "video":
        return {"status": "skipped", "error": NO_VIDEO}
    body = pin_body(workspace, pin)
    board_id = PinterestStore(workspace).sandbox_board(pin.board)
    if board_id is None:
        attempt.sending()
        inventory_state.sandbox_written(workspace)
        board_id = client.create_board(NewBoard(name=pin.board)).id
        PinterestStore(workspace).put_sandbox_board(
            pin.board, board_id, now=attempt.claim.claimed_at
        )
    sent = body(board_id)
    attempt.sending(board_id)
    inventory_state.sandbox_written(workspace)
    made = client.create_pin(sent)
    details = sent.model_dump(exclude={"media_source"})
    return {"status": "made", "sandbox_pin_id": made.id, "sent": details}


def _record(
    workspace: Workspace, claim: Claim, now: datetime, result: dict[str, Any]
) -> SandboxTest:
    assert claim.kind != "csv"
    pin = claim.pin
    test = SandboxTest(
        id=f"{pin.id}-{len(PinterestStore(workspace).sandbox_kinds(pin.id)) + 1}",
        pin_id=pin.id,
        kind=claim.kind,
        created_at=now,
        board=pin.board,
        slot_at=pin.slot_at,
        revision=pin.revision,
        **result,
    )
    PostingLedger(workspace).finish_copy(claim, test)
    if test.status == "failed":
        _log.warning("pin %s wasn't made in the sandbox: %s", pin.id, test.error)
    return test


def settle_copies(workspace: Workspace, connection: PinterestConnection, *, clock: Clock) -> None:
    """Finds out, from a new listing of the sandbox, what became of each create that had no
    answer. One that made nothing is given up, so a shadow copy is tried again."""
    ledger = PostingLedger(workspace)
    with MAKING:
        waiting = [c for c in ledger.claims(Environment.SANDBOX) if is_unanswered(c, clock())]
        if not waiting:
            return
        client = connection.client(Environment.SANDBOX)
        listed = read_sandbox(workspace, client, now=clock())
        with client.committing():
            for claim in waiting:
                _settle(workspace, claim, listed, clock())


def _settle(workspace: Workspace, claim: Claim, listed: list[ApiPin], now: datetime) -> None:
    store = PinterestStore(workspace)
    found = made_by(claim, listed, store.sandbox_copy_ids())
    if found is not None:
        at = found.created_at or now
        _record(workspace, claim, at, {"status": "made", "sandbox_pin_id": found.id})
        return
    # Only its board was sent, and the listing has put that on record.
    board_made = claim.board_id is None and store.sandbox_board(claim.pin.board) is not None
    if not (board_made or is_settled(claim, now)):
        return
    if claim.kind == "shadow":
        PostingLedger(workspace).release(claim)
    else:
        _record(workspace, claim, now, {"status": "failed", "error": _NOT_MADE})


def shown_test(tests: Iterable[SandboxTest], *, shadowing: bool) -> SandboxTest | None:
    """What Pin details show of a pin's copies: the latest, while shadow posting runs or once the
    seller has made one."""
    made = list(tests)
    if not made or not (shadowing or any(test.kind == "post_now" for test in made)):
        return None
    return made[-1]
