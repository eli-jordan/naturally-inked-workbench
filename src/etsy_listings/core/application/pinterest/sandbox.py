"""Pins made in Pinterest's sandbox (D5, ADR-0082; technical design, *Sandbox posting*), whose
records are apart from the real pins: nothing here changes one."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.creating import (
    MAKING,
    Attempt,
    Clock,
    is_absent,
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
    sandbox_board_name,
)
from etsy_listings.core.errors import MissingError
from etsy_listings.core.pinterest import inventory_state
from etsy_listings.core.pinterest.identity import AccountIdentity
from etsy_listings.core.pinterest.ledger import Claim, PostingLedger
from etsy_listings.core.pinterest.model import Pin, SandboxKind, SandboxTest
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

NO_VIDEO: Final = "Videos can't go in the sandbox"
_NOT_MADE: Final = "Pinterest didn't answer, and the copy isn't in the sandbox"
_SEVERAL: Final = "Pinterest didn't answer, and several pins in the sandbox could be the copy"


def make_copy(  # noqa: PLR0913 -- the copy, the clock and what may have changed
    workspace: Workspace,
    client: PinterestClient,
    pin: Pin | None,
    kind: SandboxKind,
    *,
    clock: Clock,
    current: Callable[[], Pin | None] | None = None,
) -> SandboxTest | None:
    """Makes ``pin``, its board's sandbox twin first when there is none, and records how it
    went. ``current`` gives the pin as it is once no other copy is being made: it may have
    changed, or been made, while this waited, and ``None`` makes nothing. A refused sign-in is
    raised with nothing recorded, and so are a shadow copy's failure that may pass and any before
    something was sent. When no answer came, the claim stays for :func:`settle_copies` and it is
    raised too."""
    if client.environment is not Environment.SANDBOX:
        raise ValueError("test copies are made in the sandbox only")
    ledger = PostingLedger(workspace)
    with MAKING:
        if current is not None:
            pin = current()
        if pin is None:
            return None
        claim = Claim(environment=Environment.SANDBOX, kind=kind, pin=pin, claimed_at=clock())
        attempt = Attempt(ledger, claim, clock)
        try:
            result = _made(workspace, client, pin, attempt)
        except PinterestAuthError:
            attempt.release()
            raise
        except (PinterestError, MissingError) as exc:
            if not _is_final(attempt, exc):
                raise
            result = {"status": "failed", "error": str(exc)}
        try:
            with client.committing():
                return _record(workspace, attempt.claim, clock(), result)
        except PinterestSignedOutError as exc:
            attempt.unanswered(str(exc))
            raise


def _is_final(attempt: Attempt, exc: Exception) -> bool:
    """Whether the copy failed for good. Otherwise its claim is kept while it may have been made,
    and given up when it wasn't."""
    if not isinstance(exc, PinterestError):
        return True
    if attempt.claim.sent_at is not None and exc.may_have_worked:
        attempt.unanswered(str(exc))
        return False
    busy = isinstance(exc, PinterestRateLimitedError) or not exc.sent
    if attempt.claim.sent_at is None or (attempt.claim.kind == "shadow" and busy):
        attempt.release()
        return False
    return True


def _made(
    workspace: Workspace, client: PinterestClient, pin: Pin, attempt: Attempt
) -> dict[str, Any]:
    if pin.pattern == "video":
        return {"status": "skipped", "error": NO_VIDEO}
    body = pin_body(workspace, pin)
    attempt.listed(read_sandbox(workspace, client, now=attempt.claim.claimed_at))
    identity = AccountIdentity(workspace)
    board_id = identity.twin(pin.board)
    if board_id is None:
        attempt.sending()
        inventory_state.sandbox_written(workspace)
        name = sandbox_board_name(pin.board)
        board_id = client.create_board(NewBoard(name=name)).id
        identity.made_sandbox_board(name, board_id, now=attempt.claim.claimed_at)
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
    answer. Once one is known to have made nothing it is given up, so a shadow copy is tried
    again."""
    ledger = PostingLedger(workspace)
    with MAKING:
        waiting = [c for c in ledger.claims(Environment.SANDBOX) if is_unanswered(c, clock())]
        if not waiting:
            return
        client = connection.client(Environment.SANDBOX)
        looked_at = clock()
        listed = read_sandbox(workspace, client, now=looked_at)
        with client.committing():
            for claim in waiting:
                _settle(workspace, claim, listed, looked_at)


def _settle(workspace: Workspace, claim: Claim, listed: list[ApiPin], now: datetime) -> None:
    store, ledger = PinterestStore(workspace), PostingLedger(workspace)
    found = made_by(claim, listed, store.sandbox_copy_ids())
    if len(found) > 1:
        _record(workspace, claim, now, {"status": "uncertain", "error": _SEVERAL})
        return
    if found:
        at = found[0].created_at or now
        _record(workspace, claim, at, {"status": "made", "sandbox_pin_id": found[0].id})
        return
    # Only its board was sent, and the listing has put that on record.
    twin = AccountIdentity(workspace).twin(claim.pin.board)
    board_made = claim.board_id is None and twin is not None
    if claim.sent_at is None or board_made:
        ledger.release(claim)
        return
    if not is_absent(ledger, claim, now):
        return
    if claim.kind == "shadow" or claim.forgotten:
        ledger.release(claim)
    else:
        _record(workspace, claim, now, {"status": "failed", "error": _NOT_MADE})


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
