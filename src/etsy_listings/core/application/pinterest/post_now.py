"""Post now (D6, ADR-0082; technical design, *Post now*): an approved pin into the sandbox during
Trial, or to Pinterest once Standard access is on."""

from __future__ import annotations

import logging
from typing import Final

from etsy_listings.core.application.pinterest import connection as pinterest_connection
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.creating import (
    CLOCKS_APART,
    MAKING,
    Attempt,
    ClaimedError,
    Clock,
    is_settled,
    is_unanswered,
    made_by,
    pin_body,
)
from etsy_listings.core.application.pinterest.inventory import (
    Production,
    refresh_sandbox,
    settle_new_boards,
)
from etsy_listings.core.application.pinterest.sandbox import make_copy, settle_copies
from etsy_listings.core.application.pinterest.weeks import WEEK_LOCK, existing_pin, use_variant
from etsy_listings.core.clients.pinterest import (
    ApiPin,
    Environment,
    NewBoard,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
)
from etsy_listings.core.errors import MissingError, RefusedError
from etsy_listings.core.pinterest.ledger import Claim, PostingLedger
from etsy_listings.core.pinterest.model import Board, Pin, moved, same_words
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

NO_VIDEO_POST_NOW: Final = "Videos can't be tested in the sandbox."
NO_VIDEO_LIVE: Final = "Videos aren't posted through the API yet."
_NOT_POSTED: Final = "Pinterest didn't answer when it was posted, and it isn't there"


def post_now(
    workspace: Workspace, connection: PinterestConnection, pin_id: str, *, clock: Clock
) -> Pin:
    """Posts an approved pin now: into the sandbox during Trial, leaving it approved, or to
    production once Standard access is switched on."""
    live = pinterest_connection.STANDARD_ACCESS
    _check_post_now(existing_pin(PinterestStore(workspace), pin_id), connection, live=live)
    post = _post_live if live else _post_copy
    try:
        return post(workspace, connection, pin_id, clock)
    except PinterestAuthError as exc:
        raise RefusedError(pinterest_connection.SIGN_IN_TEXT) from exc
    except PinterestError as exc:
        if exc.may_have_worked:
            raise ClaimedError(pin_id) from exc
        raise RefusedError(str(exc)) from exc


def _check_post_now(pin: Pin, connection: PinterestConnection, *, live: bool) -> None:
    _approved(pin)
    if pin.pattern == "video":
        raise RefusedError(NO_VIDEO_LIVE if live else NO_VIDEO_POST_NOW)
    env = Environment.PRODUCTION if live else Environment.SANDBOX
    if not connection.can_read(env):
        raise RefusedError(pinterest_connection.SIGN_IN_TEXT)


def _approved(pin: Pin) -> Pin:
    if pin.status != "approved":
        raise RefusedError(f"pin {pin.id} isn't approved")
    return pin


def _post_copy(
    workspace: Workspace, connection: PinterestConnection, pin_id: str, clock: Clock
) -> Pin:
    store, ledger = PinterestStore(workspace), PostingLedger(workspace)
    if (last := ledger.claim_on(Environment.SANDBOX, pin_id)) is not None:
        copies = len(store.sandbox_tests(pin_id))
        settle_copies(workspace, connection, clock=clock)
        if last.kind == "post_now" and len(store.sandbox_tests(pin_id)) > copies:
            return existing_pin(store, pin_id)  # the last press is what the seller sees answered
    refresh_sandbox(workspace, connection, now=clock())
    pin = _approved(existing_pin(store, pin_id))
    make_copy(workspace, connection.client(Environment.SANDBOX), pin, "post_now", clock=clock)
    return existing_pin(store, pin_id)


# ---------------------------------------------------------------------------
# For real


def _post_live(
    workspace: Workspace, connection: PinterestConnection, pin_id: str, clock: Clock
) -> Pin:
    store, ledger = PinterestStore(workspace), PostingLedger(workspace)
    if ledger.claim_on(Environment.PRODUCTION, pin_id) is not None:
        settle_posts(workspace, connection, clock=clock)
        if (pin := existing_pin(store, pin_id)).status == "posted":
            return pin
    with MAKING:
        with WEEK_LOCK:
            pin = _approved(existing_pin(store, pin_id))
            env = Environment.PRODUCTION
            claim = Claim(environment=env, kind="post_now", pin=pin, claimed_at=clock())
            attempt = Attempt(ledger, claim, clock)
        client = connection.client(Environment.PRODUCTION)
        try:
            made = _made(workspace, connection, client, attempt, clock)
            with WEEK_LOCK, client.committing():
                return _finish_locked(workspace, attempt.claim, made, clock)
        except (PinterestError, PinterestAuthError, MissingError) as exc:
            if isinstance(exc, PinterestError) and exc.may_have_worked:
                attempt.unanswered(str(exc))
            else:
                attempt.release()
            raise


def _made(
    workspace: Workspace,
    connection: PinterestConnection,
    client: PinterestClient,
    attempt: Attempt,
    clock: Clock,
) -> ApiPin:
    pin = attempt.claim.pin
    body = pin_body(workspace, pin)
    boards = Production(workspace, connection, now=clock()).boards()
    board = next((board for board in boards if same_words(board.name, pin.board)), None)
    if board is None:
        attempt.sending()
        board = client.create_board(NewBoard(name=pin.board))
    saved = Board(name=board.name, id=board.id, seen_at=clock())
    PinterestStore(workspace).put_board(saved)
    sent = body(board.id)
    attempt.sending(board.id)
    return client.create_pin(sent)


def _finish_locked(workspace: Workspace, claim: Claim, made: ApiPin, clock: Clock) -> Pin:
    """Pinterest has the pin: what is posted is what was claimed."""
    store = PinterestStore(workspace)
    posted = moved(claim.pin, "posted").model_copy(
        update={
            "posted_early": True,
            "published_at": claim.sent_at,
            "pinterest_id": made.id,
            "url": f"https://www.pinterest.com/pin/{made.id}/",
            "new_board": False,
            "error": None,
            "checked_again_at": None,
        }
    )
    PostingLedger(workspace).finish_post(claim, posted)
    settle_new_boards(store)
    use_variant(store, posted, clock())
    return posted


def settle_posts_if_due(
    workspace: Workspace, connection: PinterestConnection, *, clock: Clock
) -> None:
    """:func:`settle_posts` for the timed job, which leaves a failure for a later run."""
    if not connection.may_check(now=clock()):
        return
    try:
        settle_posts(workspace, connection, clock=clock)
    except PinterestAuthError as exc:
        _log.warning("unanswered posts wait for a sign-in: %s", exc)
    except PinterestError as exc:
        _log.warning("couldn't look for unanswered posts: %s", exc)


def settle_posts(workspace: Workspace, connection: PinterestConnection, *, clock: Clock) -> None:
    """Finds out, from the account's own pins, what became of each post that had no answer. One
    that posted nothing is given up with the reason on its pin."""
    store, ledger = PinterestStore(workspace), PostingLedger(workspace)
    with MAKING:
        claims = ledger.claims(Environment.PRODUCTION)
        waiting = [c for c in claims if c.kind == "post_now" and is_unanswered(c, clock())]
        if not waiting:
            return
        since = min(claim.sent_at or claim.claimed_at for claim in waiting) - CLOCKS_APART
        production = Production(workspace, connection, now=clock())
        listed = production.pins(since=since)
        with WEEK_LOCK, production.committing():
            for claim in waiting:
                if (found := made_by(claim, listed, store.pinterest_ids())) is not None:
                    _finish_locked(workspace, claim, found, clock)
                elif is_settled(claim, clock()):
                    _give_up_locked(workspace, claim)


def _give_up_locked(workspace: Workspace, claim: Claim) -> None:
    _log.warning("pin %s wasn't posted: %s", claim.pin.id, claim.unanswered)
    failed = claim.pin.model_copy(update={"error": _NOT_POSTED})
    PostingLedger(workspace).finish_post(claim, failed)
