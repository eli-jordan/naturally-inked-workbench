"""Post now (D6, ADR-0082; technical design, *Post now*): an approved pin into the sandbox during
Trial, or to Pinterest once Standard access is on."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Final

from etsy_listings.core.application.pinterest import connection as pinterest_connection
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.creating import (
    Body,
    Clock,
    Outcome,
    create,
    pin_body,
    settle,
)
from etsy_listings.core.application.pinterest.inventory import (
    Production,
    settle_new_boards_locked,
)
from etsy_listings.core.application.pinterest.locks import MAKING_LOCK, WEEK_LOCK
from etsy_listings.core.application.pinterest.sandbox import make_copy, settle_copies
from etsy_listings.core.application.pinterest.weeks import existing_pin, use_variant_locked
from etsy_listings.core.clients.pinterest import (
    ApiPin,
    Environment,
    NewBoard,
    NewPin,
    PinterestAuthError,
    PinterestError,
    PinterestPausedError,
)
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest.identity import (
    KEPT_NAME,
    NOT_TOLD_APART,
    AccountIdentity,
    is_reserved,
)
from etsy_listings.core.pinterest.ledger import (
    AskSeller,
    Attempt,
    AttemptKind,
    ClaimedError,
    Made,
    NotMade,
    PostingLedger,
    Several,
    save_outcome,
)
from etsy_listings.core.pinterest.model import Candidate, Dispatch, Pin, moved, same_words
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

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
        if PostingLedger(workspace).on(env, pin_id) is not None:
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
    if (last := ledger.on(Environment.SANDBOX, pin_id)) is not None:
        copies = len(store.sandbox_tests(pin_id))
        settle_copies(workspace, connection, clock=clock)
        if last.kind == "post_now" and len(store.sandbox_tests(pin_id)) > copies:
            return existing_pin(store, pin_id)  # the last press is what the seller sees answered
    pin = _approved(existing_pin(store, pin_id))
    make_copy(workspace, connection.client(Environment.SANDBOX), pin, "post_now", clock=clock)
    return existing_pin(store, pin_id)


# ---------------------------------------------------------------------------
# For real


class ProductionCreate:
    """A pin on the account. The app never decides by itself that one it sent wasn't made."""

    environment: Final = Environment.PRODUCTION
    kind: Final[AttemptKind] = "post_now"
    may_repeat: Final = False

    def __init__(
        self, workspace: Workspace, connection: PinterestConnection, *, clock: Clock
    ) -> None:
        self.workspace = workspace
        self._clock = clock
        self._client = connection.client(Environment.PRODUCTION)
        self._production = Production(workspace, connection, now=clock())

    def body(self, pin: Pin) -> Body:
        if is_reserved(pin.board):
            raise RefusedError(f"{KEPT_NAME.format(name=pin.board)}.")
        return pin_body(self.workspace, pin)

    def list_pins(self, *, since: datetime) -> list[ApiPin]:
        return self._production.pins(since=since)

    def taken(self) -> frozenset[str]:
        sandbox = AccountIdentity(self.workspace).sandbox_pin_ids()
        return PinterestStore(self.workspace).pinterest_ids() | sandbox

    def board_id(self, name: str, *, sending: Callable[[], None]) -> str:
        """Not `upload_check()`'s to say: this create names its board by id, not by a name two may
        have."""
        boards = self._production.boards()
        board = next((board for board in boards.own if same_words(board.name, name)), None)
        if board is None and any(same_words(board.name, name) for board in boards.unplaced):
            raise RefusedError(f"{NOT_TOLD_APART.format(name=name)}, then try again.")
        if board is None:
            sending()
            board = self._client.create_board(NewBoard(name=name))
        with self.committing():
            AccountIdentity(self.workspace).made_board(board, now=self._clock())
        return board.id

    def create(self, new: NewPin) -> ApiPin:
        return self._client.create_pin(new)

    def committing(self) -> AbstractContextManager[None]:
        return self._client.committing()

    def is_recorded(self, attempt: Attempt, exc: Exception) -> bool:  # noqa: ARG002 -- none is
        """The seller hears why, and the pin stays approved."""
        return False

    def record_locked(self, ledger: PostingLedger, attempt: Attempt, outcome: Outcome) -> None:
        if isinstance(outcome, Made):
            self._post_locked(ledger, attempt, outcome.pin)
        elif isinstance(outcome, Several):
            ledger.ask_seller(attempt, _SEVERAL, outcome.pins)
        elif isinstance(outcome, AskSeller):
            ledger.ask_seller(attempt, _GONE)
        elif isinstance(outcome, NotMade):
            _free(ledger, attempt)

    def _post_locked(self, ledger: PostingLedger, attempt: Attempt, made: ApiPin) -> None:
        def posted(pin: Pin) -> Pin:
            return moved(pin, "posted").model_copy(
                update={
                    "posted_early": True,
                    "published_at": attempt.sent_at,
                    "pinterest_id": made.id,
                    "id_verified": True,
                    "url": _address_of(made.id),
                    "new_board": False,
                    "error": None,
                    "checked_again_at": None,
                }
            )

        if ledger.finish(attempt, lambda conn: save_outcome(conn, attempt, posted)):
            settle_new_boards_locked(self.workspace)
            use_variant_locked(PinterestStore(self.workspace), attempt.pin, self._clock())


def _free(ledger: PostingLedger, attempt: Attempt) -> None:
    """The pin itself never left, so it may be posted again."""
    if attempt.sent_at is None:
        ledger.release(attempt)
        return
    _log.warning("pin %s wasn't posted: %s", attempt.pin.id, attempt.unanswered)
    ledger.finish(
        attempt,
        lambda conn: save_outcome(
            conn, attempt, lambda pin: pin.model_copy(update={"error": _NOT_POSTED})
        ),
    )


def _address_of(pinterest_id: str) -> str:
    return f"https://www.pinterest.com/pin/{pinterest_id}/"


def _post_live(
    workspace: Workspace, connection: PinterestConnection, pin_id: str, clock: Clock
) -> Pin:
    store = PinterestStore(workspace)
    if PostingLedger(workspace).on(Environment.PRODUCTION, pin_id) is not None:
        settle_posts(workspace, connection, clock=clock)
        if (pin := existing_pin(store, pin_id)).status == "posted":
            return pin
    route = ProductionCreate(workspace, connection, clock=clock)
    create(route, lambda: _approved(existing_pin(store, pin_id)), clock=clock)
    return existing_pin(store, pin_id)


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
    if PostingLedger(workspace).open(Environment.PRODUCTION, "post_now"):
        settle(ProductionCreate(workspace, connection, clock=clock), clock=clock)


def asked_about(attempt: Attempt | None, pin: Pin) -> tuple[str | None, tuple[Candidate, ...]]:
    """What the seller is asked of a post without an answer, and the pins on Pinterest to pick
    from. ``attempt`` is the pin's for a real post."""
    if attempt is not None:
        return attempt.review, attempt.candidates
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
    with MAKING_LOCK, WEEK_LOCK:
        pin = existing_pin(store, pin_id)
        attempt = ledger.on(Environment.PRODUCTION, pin_id)
        if asked_about(attempt, pin)[0] is None or (attempt is None and not posted):
            raise RefusedError(f"nobody is asking whether pin {pin_id} is on Pinterest")
        if attempt is None:
            store.put_pin(_with_chosen(pin, _chosen_id(workspace, pin.dispatch, address)))
        elif posted:
            _confirm_locked(workspace, ledger, attempt, address, clock)
        else:
            ledger.release(attempt)
        return existing_pin(store, pin_id)


def _confirm_locked(
    workspace: Workspace, ledger: PostingLedger, attempt: Attempt, address: str | None, clock: Clock
) -> None:
    sent = attempt.dispatch
    chosen = None if address is None else _chosen_id(workspace, sent, address)

    def there(pin: Pin) -> Pin:
        update = {
            "posted_early": True,
            "published_at": attempt.sent_at,
            "error": None,
            "dispatch": sent,
        }
        posted = moved(pin, "posted").model_copy(update=update)
        return posted if chosen is None else _with_chosen(posted, chosen)

    if ledger.finish(attempt, lambda conn: save_outcome(conn, attempt, there)):
        use_variant_locked(PinterestStore(workspace), attempt.pin, clock())


def _chosen_id(workspace: Workspace, sent: Dispatch | None, address: str | None) -> str:
    """The id in the address the seller picked or pasted, unless it is another pin's."""
    if (found := _ADDRESS.fullmatch((address or "").strip())) is None:
        raise RefusedError(_NO_ADDRESS)
    before = () if sent is None else sent.before
    known = PinterestStore(workspace).pinterest_ids()
    if found[1] in {*before, *known, *AccountIdentity(workspace).sandbox_pin_ids()}:
        raise RefusedError(_OTHER_PIN)
    return found[1]


def _with_chosen(pin: Pin, chosen: str) -> Pin:
    """What was known when it was sent stays until Pinterest lists the pin under that id."""
    assert pin.dispatch is not None
    dispatch = pin.dispatch.model_copy(update={"chosen": chosen, "candidates": ()})
    return pin.model_copy(
        update={
            "pinterest_id": chosen,
            "id_verified": False,
            "url": _address_of(chosen),
            "dispatch": dispatch,
        }
    )
