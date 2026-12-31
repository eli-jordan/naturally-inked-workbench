"""Pinterest's API v5 for tests: hand-written cassettes, a signed-in token file and the real
client over a mock transport.

Each file under ``tests/fixtures/pinterest/`` is **written by hand** from the shapes in
Pinterest's v5 OpenAPI description (github.com/pinterest/api-description), not recorded: no
real call was possible when they were made (plan, P4). Every id, name, link and token in them
is made up. A cassette is ``{status, headers, body}``."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from etsy_listings.core.clients.pinterest import (
    DailyCalls,
    Environment,
    OAuthError,
    PinterestClient,
    PinterestOAuthClient,
    PinterestTokenStore,
    PinterestTransport,
    TokenResponse,
)
from etsy_listings.core.config.secrets import PinterestAppKey
from etsy_listings.core.workspace.sqlite import KV_PINTEREST_CALLS, kv_set, state_db
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.http import Recorder, Reply

CASSETTES = Path(__file__).resolve().parents[1] / "fixtures" / "pinterest"

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
ACCESS_LIFETIME = timedelta(days=30)
REFRESH_LIFETIME = timedelta(days=60)


def cassette(name: str) -> httpx.Response:
    recorded = json.loads((CASSETTES / f"{name}.json").read_text(encoding="utf-8"))
    return httpx.Response(
        recorded["status"], headers=recorded.get("headers", {}), json=recorded["body"]
    )


def body(name: str) -> Any:
    return cassette(name).json()


def pair(name: str = "first") -> TokenResponse:
    return TokenResponse(
        access_token=f"pina_fake-{name}",
        refresh_token=f"pinr_fake-{name}",
        expires_in=int(ACCESS_LIFETIME.total_seconds()),
        refresh_token_expires_in=int(REFRESH_LIFETIME.total_seconds()),
        scope="boards:read,pins:read",
    )


class Clock:
    """A clock a test moves by hand."""

    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at

    def advance(self, delta: timedelta) -> None:
        self.at += delta


class Grant:
    """One environment's token endpoint: the current refresh token buys the next pair and is
    spent. ``before`` runs while a refresh is in flight."""

    def __init__(
        self,
        environment: Environment = Environment.PRODUCTION,
        *,
        before: Callable[[], None] = lambda: None,
    ) -> None:
        self.environment = environment
        self.before = before
        self.current: str | None = pair().refresh_token
        self.refreshes = 0
        self.refused = 0

    def refresh(self, refresh_token: str) -> TokenResponse:
        self.before()
        if refresh_token != self.current:
            self.refused += 1
            raise OAuthError("invalid_grant", "The refresh token is invalid")
        self.refreshes += 1
        bought = pair(f"refresh-{self.refreshes}")
        self.current = bought.refresh_token
        return bought


def signed_in(path: Path, grant: Grant, clock: Clock | None = None) -> PinterestTokenStore:
    store = PinterestTokenStore(path, grant, now=clock or Clock())
    store.record(pair())
    return store


APP_KEY = PinterestAppKey("1662703", "fake-app-secret")


class Pinterest:
    """The real client in ``environment``, signed in, its API answering ``replies`` in turn.
    ``api`` keeps what was sent, and ``grant`` is the token endpoint."""

    def __init__(
        self,
        workspace: Workspace,
        *replies: Reply,
        environment: Environment = Environment.PRODUCTION,
        clock: Clock | None = None,
    ) -> None:
        self.clock = clock or Clock()
        self.api = Recorder(*replies)
        self.grant = Grant(environment)
        self.token_file = workspace.root / ".auth" / f"{environment}.json"
        self.waits: list[float] = []
        """How long each request that had to waited for its turn."""
        self.calls = DailyCalls(workspace, now=self.clock, pause=self.waits.append)
        self.client = PinterestClient(
            PinterestTransport(
                signed_in(self.token_file, self.grant, self.clock),
                self.calls,
                client=httpx.Client(transport=httpx.MockTransport(self.api)),
                now=self.clock,
            )
        )

    @property
    def urls(self) -> list[str]:
        return [str(request.url) for request in self.api.requests]

    @property
    def bearers(self) -> list[str]:
        return [request.headers["authorization"] for request in self.api.requests]


def oauth_client(
    workspace: Workspace, environment: Environment, *replies: Reply
) -> tuple[PinterestOAuthClient, Recorder]:
    seen, clock = Recorder(*replies), Clock()
    client = httpx.Client(transport=httpx.MockTransport(seen))
    calls = DailyCalls(workspace, now=clock, pause=lambda _seconds: None)
    return PinterestOAuthClient(lambda: APP_KEY, environment, calls, client=client, now=clock), seen


def calls_made(workspace: Workspace, count: int, *, on: datetime = NOW) -> None:
    """``count`` of the day's calls are used up."""
    spent = json.dumps({"day": on.date().isoformat(), "count": count})
    with state_db(workspace).write() as conn:
        kv_set(conn, KV_PINTEREST_CALLS, spent)
