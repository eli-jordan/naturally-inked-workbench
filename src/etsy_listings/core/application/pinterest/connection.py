"""Pinterest's two sign-ins as the app uses them: whether each works, when it may call, and
that nothing outlives the sign-in it was read with (technical design, *Credentials*; ADR-0082)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final, Literal, Protocol, override

from pydantic import BaseModel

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
    PinterestBudgetSpentError,
    PinterestClient,
    PinterestError,
    PinterestPausedError,
    PinterestRateLimitedError,
    PinterestSignedOutError,
    PinterestTokens,
    PinterestTokenStore,
    TokenResponse,
)
from etsy_listings.core.clients.pinterest import oauth as pinterest_oauth
from etsy_listings.core.clients.pinterest.tokens import rotation_lock
from etsy_listings.core.clock import utc_now
from etsy_listings.core.config.secrets import PinterestAppKey
from etsy_listings.core.pinterest import auth_state, inventory_state, lifecycle
from etsy_listings.core.pinterest.auth_state import EnvironmentAuth, PinterestAuthIssue
from etsy_listings.core.pinterest.clean_days import DayOutcome
from etsy_listings.core.pinterest.forgetting import forget_pinterest
from etsy_listings.core.pinterest.identity import AccountIdentity
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.retention import delete_stats
from etsy_listings.core.pinterest.slots import eastern_day
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.process_lock import process_lock
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

NEEDS_YOU_TITLE: Final = "Pinterest needs you"
NEEDS_YOU_BODY: Final = "Run naturally-inked-workbench pinterest auth on the PC."
NEEDS_YOU_SANDBOX_BODY: Final = (
    "Run naturally-inked-workbench pinterest auth --sandbox-only on the PC."
)
SIGN_IN_TEXT: Final = (
    "Pinterest needs you: run `naturally-inked-workbench pinterest auth` on the PC."
)
STANDARD_ACCESS: bool = False
"""Switched on in a later PR after Pinterest grants Standard access (D6, D8, ADR-0082)."""

HOLD: Final = timedelta(minutes=10)
"""The wait after Pinterest fails a call without saying for how long: a retry each minute would
spend the day's calls."""
_COMMIT_WAIT_SECONDS: Final = 60.0
"""Only a few records are saved under this lock, never a call to Pinterest."""

ConnectionState = Literal["connected", "unconnected", "needs_auth"]
AccessLevel = Literal["trial", "standard"]


SignInState = Literal["working", "missing", "refused"]


class SignInStatus(BaseModel, extra="forbid", frozen=True):
    state: SignInState
    reason: str | None = None
    """Why Pinterest refused it."""
    paused_until: datetime | None = None
    """No call is made before this, the seller's included."""


class ConnectionStatus(BaseModel, extra="forbid", frozen=True):
    state: ConnectionState
    production: SignInStatus
    sandbox: SignInStatus
    access: AccessLevel = "trial"
    sandbox_shadow_until: date | None = None
    shadow_clean_days: int | None = None
    """How many posting days in a row, up to the latest, had every test copy made on time;
    ``None`` before the trial's first is due."""
    shadow_latest_day: date | None = None
    shadow_latest: DayOutcome | None = None
    """How the latest day whose outcome is known went."""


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


@contextmanager
def _commit_lock(workspace: Workspace) -> Iterator[None]:
    """Between the server, saving what a sign-in was used for, and the CLI, ending that sign-in.
    Taken last: inside it are only writes."""
    path = workspace.root / layout.AUTH_DIR / layout.PINTEREST_COMMIT_LOCK
    with process_lock(path, wait=_COMMIT_WAIT_SECONDS):
        yield


def needed_environments() -> tuple[Environment, ...]:
    """The sandbox is for Trial only."""
    if STANDARD_ACCESS:
        return (Environment.PRODUCTION,)
    return (Environment.PRODUCTION, Environment.SANDBOX)


def disconnect_workspace(workspace: Workspace, *, now: datetime) -> None:
    """Deletes both token files, the one-day stats cache, and Pinterest ids and URLs, keeping
    pins' board names and statuses, and of the sandbox records only the ids that tell its pins and
    boards apart (D1, ADR-0082). A refresh under way is waited for, and what an earlier call still
    answers is dropped."""
    production = connections.pinterest_tokens_file(workspace.root, Environment.PRODUCTION)
    sandbox = connections.pinterest_tokens_file(workspace.root, Environment.SANDBOX)
    with rotation_lock(production), rotation_lock(sandbox), _commit_lock(workspace):
        production.unlink(missing_ok=True)
        sandbox.unlink(missing_ok=True)
        delete_stats(workspace)
        if workspace.state_db_file().is_file():
            for environment in Environment:
                auth_state.signed_out(workspace, environment, now=now)
            inventory_state.forget_reading(workspace)
            _send_back(workspace)
            forget_pinterest(workspace)


def _send_back(workspace: Workspace) -> None:
    """The pins approved for a board that goes with the disconnect, as it was never told apart
    from the sandbox's, wait for review again and propose it as a new one."""
    store, identity = PinterestStore(workspace), AccountIdentity(workspace)
    kept = {board.name for board in identity.lasting()}
    gone = identity.fleeting_names()
    attempts = PostingLedger(workspace).open(Environment.PRODUCTION)
    sent = {attempt.pin.id for attempt in attempts}
    for pin in store.pins_with(("approved",)):
        astray = pin.board in gone or not (pin.new_board or pin.board in kept)
        if astray and pin.id not in sent:
            store.put_pin(lifecycle.back_to_review(pin, proposing_board=True))


class PinterestConnection:
    """Hands out clients that keep to the rules here, and says how each sign-in is doing."""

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
        self.clock = now
        self._on_refresh = on_refresh
        self._on_forget = on_forget

    def has_token(self, environment: Environment) -> bool:
        """Reads the token file without refreshing it (ADR-0027)."""
        found = PinterestTokens.read(
            connections.pinterest_tokens_file(self._workspace.root, environment)
        )
        return found is not None and found.environment is environment

    def needs_auth(self, environment: Environment) -> PinterestAuthIssue | None:
        return auth_state.read(self._workspace, environment).issue

    def can_read(self, environment: Environment) -> bool:
        """Signed in, and Pinterest hasn't refused the sign-in."""
        return self.has_token(environment) and self.needs_auth(environment) is None

    def may_check(
        self, environment: Environment = Environment.PRODUCTION, *, now: datetime
    ) -> bool:
        """Whether a timed job may call Pinterest now."""
        return self.paused_until(environment, now) is None and self.can_read(environment)

    def paused_until(self, environment: Environment, now: datetime) -> datetime | None:
        until = auth_state.read(self._workspace, environment).paused_until
        return until if until is not None and now < until else None

    def status(self) -> ConnectionStatus:
        production = self._sign_in_status(Environment.PRODUCTION)
        sandbox = self._sign_in_status(Environment.SANDBOX)
        states = {self._sign_in_status(each).state for each in needed_environments()}
        state: ConnectionState = "connected"
        if "refused" in states:
            state = "needs_auth"
        elif "missing" in states:
            state = "unconnected"
        until = read_shadow(self._workspace).last_day
        over = until is None or eastern_day(self.clock()) > until
        shown = trial_clean_days(self._workspace, self.clock())
        return ConnectionStatus(
            state=state,
            production=production,
            sandbox=sandbox,
            access="standard" if STANDARD_ACCESS else "trial",
            sandbox_shadow_until=None if over else until,
            shadow_clean_days=None if shown is None else shown.count,
            shadow_latest_day=None if shown is None else shown.latest,
            shadow_latest=None if shown is None else shown.outcome,
        )

    def _sign_in_status(self, environment: Environment) -> SignInStatus:
        issue = self.needs_auth(environment)
        if not self.has_token(environment):
            return SignInStatus(state="missing")
        return SignInStatus(
            state="working" if issue is None else "refused",
            reason=None if issue is None else issue.reason,
            paused_until=self.paused_until(environment, self.clock()),
        )

    def keep_signed_in(self) -> None:
        """Daily: renews each sign-in before it runs out unused, and tells the seller once of one
        that is missing, unless they never began to set Pinterest up."""
        if not self._set_up():
            return
        for environment in needed_environments():
            if not self.has_token(environment):
                self._tell(environment)
            elif self.may_check(environment, now=self.clock()):
                try:
                    self.client(environment).keep_signed_in()
                except (PinterestError, PinterestAuthError) as exc:
                    _log.warning("couldn't renew the %s sign-in: %s", environment, exc)

    def _set_up(self) -> bool:
        """The app key is stored, or there was a sign-in."""
        return connections.pinterest_app_key(self._workspace.root) is not None or any(
            self.has_token(each) or auth_state.read(self._workspace, each).generation > 0
            for each in Environment
        )

    def refresh(self) -> ConnectionStatus:
        """The seller signed in, which the CLI has recorded."""
        inventory_state.forget_reading(self._workspace)
        if self._on_refresh is not None:
            self._on_refresh()
        return self.status()

    def forget(self) -> ConnectionStatus:
        """The seller disconnected, which the CLI has recorded."""
        with _commit_lock(self._workspace):
            delete_stats(self._workspace)
        if self._on_forget is not None:
            self._on_forget()
        return self.status()

    def client(self, environment: Environment) -> PinterestClient:
        """A client for the sign-in as it is now: once that ends, it calls and saves nothing."""
        inner = self._client_factory(self._workspace, environment)
        generation = auth_state.read(self._workspace, environment).generation
        return _SignedInClient(inner, self, environment, generation)

    def check_may_call(self, environment: Environment, generation: int) -> None:
        self._check_signed_in(environment, generation, sent=False)
        self.check_not_paused(environment)

    def check_not_paused(self, environment: Environment) -> None:
        now = self.clock()
        if (until := self.paused_until(environment, now)) is not None:
            raise PinterestPausedError(
                f"The app is waiting before it calls Pinterest again, until {_shown(until, now)}"
            )

    def answered(self, environment: Environment, generation: int) -> None:
        """Pinterest took the sign-in."""
        if self._check_signed_in(environment, generation, sent=True).issue is None:
            return
        with self.committing(environment, generation):
            auth_state.update(
                self._workspace, environment, lambda _held: {"issue": None, "pushed_at": None}
            )

    def refused(self, environment: Environment, generation: int, reason: str) -> None:
        issue = PinterestAuthIssue(reason=reason, at=self.clock())
        with self.committing(environment, generation):
            auth_state.update(self._workspace, environment, lambda _held: {"issue": issue})
        self._tell(environment)

    def failed(
        self, environment: Environment, exc: PinterestError, *, about_one: bool = False
    ) -> None:
        """Pauses the environment when a call to it, or to its token endpoint, failed because of
        the service. ``about_one``: a refusal is about the one pin or board asked for."""
        if _is_pausing(exc, about_one=about_one):
            asked = exc.retry_at if isinstance(exc, PinterestRateLimitedError) else None
            self.pause(environment, asked)

    def pause(self, environment: Environment, retry_at: datetime | None) -> None:
        """After a failure: no call before ``retry_at``, Pinterest's own time if it gave one. A
        pause is never shortened, and outlives a restart."""
        until = retry_at or self.clock() + HOLD

        def longer(held: EnvironmentAuth) -> dict[str, object]:
            return {"paused_until": max(until, held.paused_until or until)}

        auth_state.update(self._workspace, environment, longer)

    def made(
        self,
        environment: Environment,
        *,
        boards: Mapping[str, str] | None = None,
        pins: Iterable[str] = (),
    ) -> None:
        """What was made in the sandbox is kept out of the account's own, even when the sign-in
        ended before the answer came."""
        if environment is Environment.SANDBOX:
            identity = AccountIdentity(self._workspace)
            identity.made_in_sandbox(boards=boards, pins=pins, now=self.clock())

    @contextmanager
    def committing(self, environment: Environment, generation: int) -> Iterator[None]:
        with _commit_lock(self._workspace):
            self._check_signed_in(environment, generation, sent=True)
            yield

    def _check_signed_in(
        self, environment: Environment, generation: int, *, sent: bool
    ) -> EnvironmentAuth:
        held = auth_state.read(self._workspace, environment)
        if held.generation != generation:
            raise PinterestSignedOutError(sent=sent)
        return held

    def _tell(self, environment: Environment) -> None:
        """One push for each time an environment needs the seller, and none for the sandbox when
        they were already told of production, whose command signs in to both."""
        now, sandbox = self.clock(), environment is Environment.SANDBOX
        told = auth_state.read(self._workspace, environment).pushed_at is not None
        if sandbox and not self.can_read(Environment.PRODUCTION):
            production = auth_state.read(self._workspace, Environment.PRODUCTION)
            told = told or production.pushed_at is not None
        if told:
            return
        auth_state.update(self._workspace, environment, lambda _held: {"pushed_at": now})
        if self._pushes is not None:
            alone = sandbox and self.can_read(Environment.PRODUCTION)
            body = NEEDS_YOU_SANDBOX_BODY if alone else NEEDS_YOU_BODY
            self._pushes.send(self._workspace, NEEDS_YOU_TITLE, body, now=now)


def _shown(at: datetime, now: datetime) -> str:
    """``3:12 pm`` on the PC's clock, with the day when it isn't today."""
    local = at.astimezone()
    clock = f"{local:%I:%M %p}".lstrip("0").lower()
    return clock if local.date() == now.astimezone().date() else f"{local:%b} {local.day}, {clock}"


class _SignedInClient(PinterestClient):
    """Forwards calls to ``inner`` while the sign-in it was made for lasts and Pinterest takes
    calls, and records how each went for that sign-in."""

    def __init__(
        self,
        inner: PinterestClient,
        connection: PinterestConnection,
        environment: Environment,
        generation: int,
    ) -> None:
        self._inner = inner
        self._connection = connection
        self._environment = environment
        self._generation = generation

    @property
    @override
    def environment(self) -> Environment:
        return self._environment

    @override
    @contextmanager
    def committing(self) -> Iterator[None]:
        with self._connection.committing(self._environment, self._generation):
            yield

    @override
    def keep_signed_in(self) -> None:
        self._call(self._inner.keep_signed_in)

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
        return self._call(lambda: self._inner.pin_analytics(pin_id, start, end), about_one=True)

    @override
    def create_board(self, board: NewBoard) -> ApiBoard:
        return self._call(lambda: self._made_board(board), about_one=True)

    @override
    def create_pin(self, pin: NewPin) -> ApiPin:
        return self._call(lambda: self._made_pin(pin), about_one=True)

    def _made_board(self, board: NewBoard) -> ApiBoard:
        made = self._inner.create_board(board)
        self._connection.made(self._environment, boards={made.id: made.name})
        return made

    def _made_pin(self, pin: NewPin) -> ApiPin:
        made = self._inner.create_pin(pin)
        self._connection.made(self._environment, pins=[made.id])
        return made

    def _call[T](self, call: Callable[[], T], *, about_one: bool = False) -> T:
        """``about_one``: a refusal is about the one pin or board asked for, not the service."""
        environment, generation = self._environment, self._generation
        self._connection.check_may_call(environment, generation)
        try:
            answer = call()
        except PinterestAuthError as exc:
            self._connection.refused(environment, generation, str(exc))
            raise
        except PinterestError as exc:
            self._connection.failed(environment, exc, about_one=about_one)
            raise
        self._connection.answered(environment, generation)
        return answer


def _is_pausing(exc: PinterestError, *, about_one: bool) -> bool:
    if isinstance(exc, PinterestRateLimitedError):
        return True
    if isinstance(exc, PinterestBudgetSpentError):
        return False
    return not (about_one and exc.sent and not exc.may_have_worked)
