"""Pinterest API connection state, needs-you push deduplication, sign-in helpers and local
disconnect (D1, ADR-0082)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final, Literal, Protocol, override

from pydantic import AwareDatetime, BaseModel

from etsy_listings.core import connections
from etsy_listings.core.application.pinterest.config import read_shadow
from etsy_listings.core.application.pinterest.trial import trial_clean_days
from etsy_listings.core.application.pinterest.weeks import PinterestPushes
from etsy_listings.core.clients.oauth_callback import Callback
from etsy_listings.core.clients.pinterest import (
    ApiAccount,
    ApiBoard,
    ApiPin,
    Environment,
    NewBoard,
    NewPin,
    PinDay,
    PinterestAuthError,
    PinterestClient,
    PinterestTokens,
    PinterestTokenStore,
    TokenResponse,
)
from etsy_listings.core.clients.pinterest import oauth as pinterest_oauth
from etsy_listings.core.clock import utc_now
from etsy_listings.core.config.secrets import PinterestAppKey
from etsy_listings.core.pinterest import inventory_state
from etsy_listings.core.pinterest.clean_days import DayOutcome
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.model import moved
from etsy_listings.core.pinterest.slots import eastern_day
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.sqlite import KV_PINTEREST_AUTH
from etsy_listings.core.workspace.state_kv import KvStore
from etsy_listings.core.workspace.workspace import Workspace

NEEDS_YOU_TITLE: Final = "Pinterest needs you"
NEEDS_YOU_BODY: Final = "Run etsy-listings pinterest auth on the PC."
SIGN_IN_TEXT: Final = "Pinterest needs you: run `etsy-listings pinterest auth` on the PC."
STANDARD_ACCESS: bool = False
"""Switched on in a later PR after Pinterest grants Standard access (D6, D8, ADR-0082)."""

HOLD: Final = timedelta(minutes=10)
"""The wait after Pinterest fails a read: a retry each minute would spend the day's calls."""

ConnectionState = Literal["connected", "unconnected", "needs_auth"]
AccessLevel = Literal["trial", "standard"]


class PinterestAuthIssue(BaseModel, extra="forbid", frozen=True):
    """Recorded in ``KV_PINTEREST_AUTH`` when a refresh fails in either environment (D1)."""

    environment: Environment
    reason: str
    at: AwareDatetime
    pushed_at: AwareDatetime | None = None


class ConnectionStatus(BaseModel, extra="forbid", frozen=True):
    state: ConnectionState
    production: bool
    sandbox: bool
    needs_auth: PinterestAuthIssue | None = None
    access: AccessLevel = "trial"
    sandbox_shadow_until: date | None = None
    shadow_clean_days: int | None = None
    """How many posting days in a row, up to the latest, had every test copy made on time;
    ``None`` before the trial's first is due."""
    shadow_latest_day: date | None = None
    shadow_latest: DayOutcome | None = None
    """How the latest day whose outcome is known went."""


_AUTH_STORE = KvStore(
    KV_PINTEREST_AUTH, PinterestAuthIssue, warn="ignoring the Pinterest needs-you record"
)


@dataclass(frozen=True)
class PinterestSignIn:
    url: str
    state: str


class _CodeExchange(Protocol):
    def exchange(self, code: str) -> TokenResponse: ...


def begin_pinterest_sign_in(app_key: PinterestAppKey) -> PinterestSignIn:
    state = pinterest_oauth.new_state()
    url = pinterest_oauth.authorize_url(app_id=app_key.app_id, state=state)
    return PinterestSignIn(url=url, state=state)


def complete_pinterest_sign_in(
    sign_in: PinterestSignIn,
    redirect: Callback,
    *,
    oauth_client: _CodeExchange,
    tokens: PinterestTokenStore,
) -> PinterestTokens:
    pinterest_oauth.check_state(sent=sign_in.state, received=redirect.state)
    response = oauth_client.exchange(redirect.code)
    # Persist before the new token is used (ADR-0027).
    return tokens.record(response)


def clear_auth_issue(workspace: Workspace) -> None:
    if workspace.state_db_file().is_file():
        _AUTH_STORE.delete(workspace)


def write_auth_issue(workspace: Workspace, issue: PinterestAuthIssue) -> None:
    _AUTH_STORE.write(workspace, issue, updated_at=issue.at)


def disconnect_workspace(workspace: Workspace) -> None:
    """Delete both token files, the one-day stats cache, any needs-you record, and Pinterest ids
    and URLs, keeping pins' board names and statuses, and of the sandbox records only the ids that
    tell its pins and boards apart (D1, ADR-0082)."""
    for environment in (Environment.PRODUCTION, Environment.SANDBOX):
        connections.pinterest_tokens_file(workspace.root, environment).unlink(missing_ok=True)
    workspace.pinterest_stats_file().unlink(missing_ok=True)
    if workspace.state_db_file().is_file():
        _AUTH_STORE.delete(workspace)
        inventory_state.forget_reading(workspace)
        _send_back(workspace)
        PinterestStore(workspace).forget_pinterest()


def _send_back(workspace: Workspace) -> None:
    """The pins approved for a board that goes with the disconnect, as it was never told apart
    from the sandbox's, wait for review again and propose it as a new one."""
    store = PinterestStore(workspace)
    own = store.own_boards()
    boards = store.boards()
    kept = {board.name for board in boards if board.id is None or board.id in own}
    gone = {board.name for board in boards} - kept
    sent = {claim.pin.id for claim in PostingLedger(workspace).claims(Environment.PRODUCTION)}
    for pin in store.pins_with(("approved",)):
        if pin.board in gone and pin.id not in sent:
            store.put_pin(moved(pin, "pending").model_copy(update={"new_board": True}))


class PinterestConnection:
    """Tracks which Pinterest tokens exist, records refresh failures with one push, and hands out
    clients whose calls maintain ``KV_PINTEREST_AUTH``."""

    def __init__(  # noqa: PLR0913 -- optional clock, push and lifecycle hooks
        self,
        workspace: Workspace,
        client_factory: Callable[[Workspace, Environment], PinterestClient],
        *,
        pushes: PinterestPushes | None = None,
        now: Callable[[], datetime] = utc_now,
        on_refresh: Callable[[], None] | None = None,
        on_forget: Callable[[], None] | None = None,
    ) -> None:
        self._workspace = workspace
        self._client_factory = client_factory
        self._pushes = pushes
        self._now = now
        self._on_refresh = on_refresh
        self._on_forget = on_forget
        self._lock = threading.Lock()
        self._held_until: dict[Environment, datetime] = {}

    def has_token(self, environment: Environment) -> bool:
        """Reads the token file without refreshing it (ADR-0027)."""
        found = PinterestTokens.read(
            connections.pinterest_tokens_file(self._workspace.root, environment)
        )
        return found is not None and found.environment is environment

    def needs_auth(self, environment: Environment | None = None) -> PinterestAuthIssue | None:
        issue = _AUTH_STORE.read_or_none(self._workspace)
        if issue is None or (environment is not None and issue.environment is not environment):
            return None
        return issue

    def can_read(self, environment: Environment) -> bool:
        """Signed in, and Pinterest hasn't refused the sign-in."""
        return self.has_token(environment) and self.needs_auth(environment) is None

    def hold(self, environment: Environment = Environment.PRODUCTION, *, now: datetime) -> None:
        """Pinterest failed a timed call: the timed jobs wait :data:`HOLD` before the next."""
        self._held_until[environment] = now + HOLD

    def may_check(
        self, environment: Environment = Environment.PRODUCTION, *, now: datetime
    ) -> bool:
        """Whether a timed job may call Pinterest now."""
        until = self._held_until.get(environment)
        return (until is None or now >= until) and self.can_read(environment)

    def status(self) -> ConnectionStatus:
        production = self.has_token(Environment.PRODUCTION)
        sandbox = self.has_token(Environment.SANDBOX)
        issue = self.needs_auth()
        if issue is not None:
            state: ConnectionState = "needs_auth"
        elif production and sandbox:
            state = "connected"
        else:
            state = "unconnected"
        until = read_shadow(self._workspace).last_day
        over = until is None or eastern_day(self._now()) > until
        shown = trial_clean_days(self._workspace, self._now())
        return ConnectionStatus(
            state=state,
            production=production,
            sandbox=sandbox,
            needs_auth=issue,
            access="standard" if STANDARD_ACCESS else "trial",
            sandbox_shadow_until=None if over else until,
            shadow_clean_days=None if shown is None else shown.count,
            shadow_latest_day=None if shown is None else shown.latest,
            shadow_latest=None if shown is None else shown.outcome,
        )

    def record_auth_failure(self, environment: Environment, reason: str) -> PinterestAuthIssue:
        """Write ``KV_PINTEREST_AUTH`` and push once until a success or refresh clears it."""
        with self._lock:
            existing = _AUTH_STORE.read_or_none(self._workspace)
            at = self._now()
            prior_push = None if existing is None else existing.pushed_at
            should_push = prior_push is None
            pushed_at = at if should_push else prior_push
            issue = PinterestAuthIssue(
                environment=environment, reason=reason, at=at, pushed_at=pushed_at
            )
            _AUTH_STORE.write(self._workspace, issue, updated_at=at)
            if should_push and self._pushes is not None:
                self._pushes.send(self._workspace, NEEDS_YOU_TITLE, NEEDS_YOU_BODY, now=at)
            return issue

    def clear_auth_failure(self, environment: Environment) -> None:
        with self._lock:
            existing = _AUTH_STORE.read_or_none(self._workspace)
            if existing is not None and existing.environment is environment:
                _AUTH_STORE.delete(self._workspace)

    def refresh(self) -> ConnectionStatus:
        with self._lock:
            _AUTH_STORE.delete(self._workspace)
            inventory_state.forget_reading(self._workspace)
        if self._on_refresh is not None:
            self._on_refresh()
        return self.status()

    def forget(self) -> ConnectionStatus:
        with self._lock:
            _AUTH_STORE.delete(self._workspace)
            self._workspace.pinterest_stats_file().unlink(missing_ok=True)
        if self._on_forget is not None:
            self._on_forget()
        return self.status()

    def client(self, environment: Environment) -> PinterestClient:
        inner = self._client_factory(self._workspace, environment)
        return _TrackedPinterestClient(inner, self, environment)


class _TrackedPinterestClient(PinterestClient):
    """Forwards calls to ``inner``, recording refresh failures and clearing them on success."""

    def __init__(
        self,
        inner: PinterestClient,
        connection: PinterestConnection,
        environment: Environment,
    ) -> None:
        self._inner = inner
        self._connection = connection
        self._environment = environment

    @property
    @override
    def environment(self) -> Environment:
        return self._environment

    @override
    def user_account(self) -> ApiAccount:
        return self._call(self._inner.user_account)

    @override
    def boards(self) -> list[ApiBoard]:
        return self._call(self._inner.boards)

    @override
    def pins(self, *, since: datetime | None = None) -> list[ApiPin]:
        return self._call(lambda: self._inner.pins(since=since))

    @override
    def pin_analytics(self, pin_id: str, start: date, end: date) -> list[PinDay]:
        return self._call(lambda: self._inner.pin_analytics(pin_id, start, end))

    @override
    def create_board(self, board: NewBoard) -> ApiBoard:
        return self._call(lambda: self._inner.create_board(board))

    @override
    def create_pin(self, pin: NewPin) -> ApiPin:
        return self._call(lambda: self._inner.create_pin(pin))

    def _call[T](self, call: Callable[[], T]) -> T:
        try:
            answer = call()
        except PinterestAuthError as exc:
            self._connection.record_auth_failure(self._environment, str(exc))
            raise
        self._connection.clear_auth_failure(self._environment)
        return answer
