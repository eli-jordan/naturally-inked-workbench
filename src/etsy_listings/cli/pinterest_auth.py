"""``etsy-listings pinterest auth`` and ``disconnect``: browser OAuth sign-in for production and
the sandbox during Trial, and local token/cache removal (D1, ADR-0082)."""

from __future__ import annotations

import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Protocol

import httpx
import typer

from etsy_listings.cli import credentials
from etsy_listings.cli.design import DEFAULT_SERVER
from etsy_listings.core import connections
from etsy_listings.core.application.pinterest.connection import (
    PinterestConnection,
    begin_pinterest_sign_in,
    complete_pinterest_sign_in,
    disconnect_workspace,
)
from etsy_listings.core.application.pinterest.inventory import read_sandbox
from etsy_listings.core.clients.oauth_callback import Callback, wait_for_redirect
from etsy_listings.core.clients.pinterest import (
    DailyCalls,
    Environment,
    PinterestClient,
    PinterestOAuthClient,
    PinterestRateLimitedError,
    PinterestTokenStore,
    TokenResponse,
)
from etsy_listings.core.clients.pinterest import oauth as pinterest_oauth
from etsy_listings.core.clients.pinterest.tokens import utcnow
from etsy_listings.core.config.secrets import (
    PINTEREST_APP_ID_VAR,
    PINTEREST_APP_SECRET_VAR,
    PinterestAppKey,
)
from etsy_listings.core.pinterest import auth_state, inventory_state
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_NOTIFY_TIMEOUT_SECONDS: Final = 10.0


class _OAuthEndpoint(Protocol):
    @property
    def environment(self) -> Environment: ...

    def exchange(self, code: str) -> TokenResponse: ...

    def refresh(self, refresh_token: str) -> TokenResponse: ...


def _pinterest_redirect() -> Callback:
    return wait_for_redirect(redirect_uri=pinterest_oauth.REDIRECT_URI)


def _default_oauth_client(
    workspace: Workspace, app_key: PinterestAppKey, environment: Environment
) -> PinterestOAuthClient:
    return PinterestOAuthClient(lambda: app_key, environment, DailyCalls(workspace))


def _default_server_client(server: str) -> httpx.Client:
    return httpx.Client(base_url=server, timeout=_NOTIFY_TIMEOUT_SECONDS)


@dataclass(frozen=True)
class Backends:
    oauth_client: Callable[[Workspace, PinterestAppKey, Environment], _OAuthEndpoint] = (
        _default_oauth_client
    )
    pinterest_client: Callable[[Workspace, Environment], PinterestClient] = (
        connections.pinterest_client
    )
    wait_for_redirect: Callable[[], Callback] = _pinterest_redirect
    open_browser: Callable[[str], bool] = webbrowser.open
    server_client: Callable[[str], httpx.Client] = _default_server_client
    now: Callable[[], datetime] = utcnow


def run_pinterest_auth(
    workspace: Workspace,
    *,
    production_only: bool = False,
    sandbox_only: bool = False,
    server: str = DEFAULT_SERVER,
    backends: Backends | None = None,
) -> None:
    if production_only and sandbox_only:
        typer.echo("Pass at most one of --production-only and --sandbox-only.", err=True)
        raise typer.Exit(code=1)

    back = backends or Backends()
    credentials.announce_gitignore(workspace.root)
    app_key = _pinterest_app_key(workspace.root)

    connection = PinterestConnection(workspace, back.pinterest_client, now=back.now)
    chosen = _chosen_environments(production_only=production_only, sandbox_only=sandbox_only)
    before = _generations(workspace)
    try:
        for environment in chosen:
            _sign_in_environment(workspace, app_key, environment, connection, back)
    finally:
        # A sign-in that was stored counts, whatever failed after it.
        if _generations(workspace) != before:
            _tell_server(workspace, server, back)


def _generations(workspace: Workspace) -> list[int]:
    return [auth_state.read(workspace, each).generation for each in Environment]


def _tell_server(workspace: Workspace, server: str, back: Backends) -> None:
    if not _notify_server(back.server_client, server, "/api/pinterest/connection/refresh"):
        inventory_state.forget_reading(workspace)
        typer.echo("The server isn't running; it will pick up the sign-in when it starts.")


def run_pinterest_disconnect(
    workspace: Workspace,
    *,
    server: str = DEFAULT_SERVER,
    backends: Backends | None = None,
) -> None:
    back = backends or Backends()
    disconnect_workspace(workspace, now=back.now())
    _notify_server(back.server_client, server, "/api/pinterest/connection/forget")
    typer.echo("Disconnected from Pinterest.")


def _chosen_environments(*, production_only: bool, sandbox_only: bool) -> tuple[Environment, ...]:
    if production_only:
        return (Environment.PRODUCTION,)
    if sandbox_only:
        return (Environment.SANDBOX,)
    return (Environment.PRODUCTION, Environment.SANDBOX)


def _pinterest_app_key(root: Path) -> PinterestAppKey:
    def accept(values: tuple[str, ...]) -> tuple[PinterestAppKey, str]:
        return PinterestAppKey(values[0], values[1]), "stored."

    captured = credentials.capture(
        root,
        credentials.PINTEREST_APP_KEY,
        verify=accept,
        reuse_message=f"{PINTEREST_APP_ID_VAR} and {PINTEREST_APP_SECRET_VAR} already set.",
    )
    credentials.store(root, credentials.PINTEREST_APP_KEY, captured)
    return PinterestAppKey(captured.values[0], captured.values[1])


def _sign_in_environment(
    workspace: Workspace,
    app_key: PinterestAppKey,
    environment: Environment,
    connection: PinterestConnection,
    back: Backends,
) -> None:
    connection.check_not_paused(environment)
    sign_in = begin_pinterest_sign_in(app_key)
    label = "Pinterest" if environment is Environment.PRODUCTION else "Pinterest sandbox"
    typer.echo("")
    typer.echo(f"Opening {label}'s consent page in your browser. If it does not open,")
    typer.echo("paste this URL yourself:")
    typer.echo(f"  {sign_in.url}")
    back.open_browser(sign_in.url)

    typer.echo(f"Waiting for the redirect to {pinterest_oauth.REDIRECT_URI} ...")
    oauth_client = back.oauth_client(workspace, app_key, environment)
    token_path = connections.pinterest_tokens_file(workspace.root, environment)
    store = PinterestTokenStore(token_path, oauth_client, now=back.now)
    redirect = back.wait_for_redirect()
    # The server may have been told to wait while the consent page was open.
    connection.check_not_paused(environment)
    try:
        complete_pinterest_sign_in(sign_in, redirect, oauth_client=oauth_client, tokens=store)
    except PinterestRateLimitedError as exc:
        connection.pause(environment, exc.retry_at)
        raise
    auth_state.signed_in(workspace, environment)
    typer.echo(f"Signed in to {label}. Checking it ...")
    _verify_environment(workspace, environment, connection, back)


def _verify_environment(
    workspace: Workspace, environment: Environment, connection: PinterestConnection, back: Backends
) -> None:
    client = connection.client(environment)
    if environment is Environment.PRODUCTION:
        account = client.user_account()
        kind = f"{account.account_type.lower()} account" if account.account_type else "account"
        typer.echo(f"Connected to Pinterest as {account.username} ({kind})")
        return
    read_sandbox(workspace, client, now=back.now())
    boards = PinterestStore(workspace).sandbox_boards()
    typer.echo(f"Connected to Pinterest sandbox ({len(boards)} board(s)).")


def _notify_server(client_factory: Callable[[str], httpx.Client], server: str, path: str) -> bool:
    client = client_factory(server)
    try:
        response = client.post(path)
    except httpx.TransportError:
        return False
    finally:
        client.close()
    return response.is_success
