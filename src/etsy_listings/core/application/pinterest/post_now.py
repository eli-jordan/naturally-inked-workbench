"""Post now (D6, ADR-0082; technical design, *Post now*): an approved pin into the sandbox during
Trial, or to Pinterest once Standard access is on."""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Final

from etsy_listings.core.application.pinterest import connection as pinterest_connection
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.creating import (
    CLOCKS_APART,
    MAKING,
    Attempt,
    ClaimedError,
    Clock,
    candidates_of,
    dispatch_of,
    is_unanswered,
    made_by,
    pin_body,
)
from etsy_listings.core.application.pinterest.inventory import (
    Production,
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
    PinterestPausedError,
)
from etsy_listings.core.errors import MissingError, RefusedError
from etsy_listings.core.pinterest.identity import (
    KEPT_NAME,
    NOT_TOLD_APART,
    AccountIdentity,
    is_reserved,
)
from etsy_listings.core.pinterest.ledger import Claim, PostingLedger
from etsy_listings.core.pinterest.model import Candidate, Pin, moved, same_words
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_LOOK_BACK: Final = timedelta(hours=1)
"""Pins like the one about to be posted that are older can't be taken for it."""

_log = logging.getLogger(__name__)

NO_VIDEO_POST_NOW: Final = "Videos can't be tested in the sandbox."
NO_VIDEO_LIVE: Final = "Videos aren't posted through the API yet."
_NOT_POSTED: Final = "Pinterest didn't answer when its board was made, so it wasn't posted"
_GONE: Final = (
    "Pinterest didn't answer when this was posted, and the app can't find it there. "
    "Look on Pinterest"
)
_SEVERAL: Final = (
    "Pinterest didn't answer when this was posted, and has more than one pin it could be. "
    "Look on Pinterest"
)
_ADDRESS: Final = re.compile(r"(?:https?://)?(?:[\w-]+\.)*pinterest\.[a-z.]+/pin/(\d+)(?:[/?#].*)?")
_NO_ADDRESS: Final = (
    "Paste the pin's address on Pinterest: https://www.pinterest.com/pin/ and a number"
)
_OTHER_PIN: Final = "That pin on Pinterest is another one, not this one"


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
    except PinterestPausedError as exc:
        raise RefusedError(str(exc)) from exc  # it says until when
    except PinterestError as exc:
        env = Environment.PRODUCTION if live else Environment.SANDBOX
        if PostingLedger(workspace).claim_on(env, pin_id) is not None:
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
        except (PinterestError, PinterestAuthError, MissingError, RefusedError) as exc:
            sent = attempt.claim.sent_at is not None
            if sent and isinstance(exc, PinterestError) and exc.may_have_worked:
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
    if is_reserved(pin.board):
        raise RefusedError(f"{KEPT_NAME.format(name=pin.board)}.")
    body = pin_body(workspace, pin)
    production = Production(workspace, connection, now=clock())
    boards = production.boards()
    # Not `upload_check()`: this create names its board by id, not by a name two may have.
    board = next((board for board in boards.own if same_words(board.name, pin.board)), None)
    if board is None and any(same_words(board.name, pin.board) for board in boards.unplaced):
        raise RefusedError(f"{NOT_TOLD_APART.format(name=pin.board)}, then try again.")
    attempt.listed(production.pins(since=clock() - _LOOK_BACK))
    if board is None:
        attempt.sending()
        board = client.create_board(NewBoard(name=pin.board))
    with client.committing():
        AccountIdentity(workspace).made_board(board, now=clock())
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
            "id_verified": True,
            "url": f"https://www.pinterest.com/pin/{made.id}/",
            "new_board": False,
            "error": None,
            "checked_again_at": None,
        }
    )
    PostingLedger(workspace).finish_post(claim, posted)
    settle_new_boards(workspace)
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
    """Finds out, from the account's own pins, what became of each post that had no answer. When
    one listing doesn't tell, only the seller can: the app never posts such a pin again itself."""
    ledger = PostingLedger(workspace)
    with MAKING:
        claims = ledger.claims(Environment.PRODUCTION)
        waiting = [
            claim
            for claim in claims
            if claim.kind == "post_now" and claim.review is None and is_unanswered(claim, clock())
        ]
        if not waiting:
            return
        since = min(claim.sent_at or claim.claimed_at for claim in waiting) - CLOCKS_APART
        production = Production(workspace, connection, now=clock())
        listed = production.pins(since=since)
        with WEEK_LOCK, production.committing():
            for claim in waiting:
                _settle_locked(workspace, claim, listed, clock)


def _settle_locked(workspace: Workspace, claim: Claim, listed: list[ApiPin], clock: Clock) -> None:
    ledger = PostingLedger(workspace)
    found = made_by(claim, listed, PinterestStore(workspace).pinterest_ids())
    if len(found) == 1:
        _finish_locked(workspace, claim, found[0], clock)
    elif found:
        review = {"review": _SEVERAL, "candidates": candidates_of(found)}
        ledger.update(claim.model_copy(update=review))
    elif claim.sent_at is None:
        ledger.release(claim)
    else:
        _not_found_locked(ledger, claim)


def _not_found_locked(ledger: PostingLedger, claim: Claim) -> None:
    """The pin itself never left while its board had no answer, so then it is free again."""
    if claim.board_id is not None:
        ledger.update(claim.model_copy(update={"review": _GONE}))
        return
    _log.warning("pin %s wasn't posted: %s", claim.pin.id, claim.unanswered)
    ledger.finish_post(claim, claim.pin.model_copy(update={"error": _NOT_POSTED}))


def asked_about(claim: Claim | None, pin: Pin) -> tuple[str | None, tuple[Candidate, ...]]:
    """What the seller is asked of a post without an answer, and the pins on Pinterest to pick
    from. ``claim`` is the pin's for a real post."""
    if claim is not None:
        return claim.review, claim.candidates
    if pin.dispatch is not None and pin.pinterest_id is None and pin.dispatch.candidates:
        return _SEVERAL, pin.dispatch.candidates
    return None, ()


def say_posted(
    workspace: Workspace, pin_id: str, *, posted: bool, address: str | None = None, clock: Clock
) -> Pin:
    """The seller looked on Pinterest for a pin the app couldn't settle. One that isn't there may
    be posted again. For one that is, ``address`` says which it is; without it the app keeps what
    it knew of the post until a read-back finds the pin."""
    store, ledger = PinterestStore(workspace), PostingLedger(workspace)
    with MAKING, WEEK_LOCK:
        pin = existing_pin(store, pin_id)
        claim = ledger.claim_on(Environment.PRODUCTION, pin_id)
        if asked_about(claim, pin)[0] is None or (claim is None and not posted):
            raise RefusedError(f"nobody is asking whether pin {pin_id} is on Pinterest")
        if claim is None:
            if address is None:
                raise RefusedError(_NO_ADDRESS)
            there = _addressed(workspace, pin, address)
            store.put_pin(there)
            return there
        if not posted:
            ledger.release(claim)
            return pin
        there = moved(claim.pin, "posted").model_copy(
            update={
                "posted_early": True,
                "published_at": claim.sent_at,
                "error": None,
                "dispatch": dispatch_of(claim),
            }
        )
        if address is not None:
            there = _addressed(workspace, there, address)
        ledger.finish_post(claim, there)
        use_variant(store, there, clock())
    return there


def _addressed(workspace: Workspace, pin: Pin, address: str) -> Pin:
    """``pin`` as the one at ``address``, which the seller picked or pasted."""
    if (found := _ADDRESS.fullmatch(address.strip())) is None:
        raise RefusedError(_NO_ADDRESS)
    made = found[1]
    before = () if pin.dispatch is None else pin.dispatch.before
    known = PinterestStore(workspace).pinterest_ids()
    if made in {*before, *known, *AccountIdentity(workspace).sandbox_pin_ids()}:
        raise RefusedError(_OTHER_PIN)
    link = f"https://www.pinterest.com/pin/{made}/"
    return pin.model_copy(
        update={"pinterest_id": made, "id_verified": False, "url": link, "dispatch": None}
    )
