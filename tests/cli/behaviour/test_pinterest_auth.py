"""``naturally-inked-workbench pinterest auth`` and ``disconnect``, driven with fake backends and
scripted prompts (D1, ADR-0082)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
import typer
from typer.testing import CliRunner

from etsy_listings.cli import pinterest as pinterest_cli
from etsy_listings.cli import pinterest_auth
from etsy_listings.cli.pinterest_auth import (
    Backends,
    run_pinterest_auth,
    run_pinterest_disconnect,
)
from etsy_listings.core import connections
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.clients.oauth_callback import Callback, CallbackError
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    Environment,
    OAuthError,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
    PinterestPausedError,
    PinterestRateLimitedError,
    PinterestUnreachableError,
    TokenResponse,
)
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.config.secrets import (
    PINTEREST_APP_ID_VAR,
    PINTEREST_APP_SECRET_VAR,
    PinterestAppKey,
)
from etsy_listings.core.pinterest import auth_state, inventory_state
from etsy_listings.core.pinterest.model import PinWeek
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support import scripted
from tests.support.pinterest import WEEK, make_pin
from tests.support.pinterest_api import oauth_client, pair

T0 = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)

ANSWERS = {
    "Pinterest App ID": "1662703",
    "Pinterest App Secret": "fake-app-secret",
}


class FakeOAuth:
    def __init__(self) -> None:
        self.browsed: list[str] = []
        self.exchanged: list[tuple[Environment, str, str, str]] = []
        self.redirected: list[Callback] = []
        self._code_n = 0

    def open_browser(self, url: str) -> bool:
        self.browsed.append(url)
        return True

    def consent(self) -> dict[str, str]:
        return dict(parse_qsl(urlsplit(self.browsed[-1]).query))

    def redirect(self) -> Callback:
        if self.redirected:
            return self.redirected.pop(0)
        self._code_n += 1
        return Callback(code=f"code-{self._code_n}", state=self.consent()["state"])

    def client(
        self, _workspace: Workspace, app_key: PinterestAppKey, environment: Environment
    ) -> Any:
        outer = self

        class _Endpoint:
            @property
            def environment(self) -> Environment:
                return environment

            def exchange(self, code: str) -> TokenResponse:
                outer.exchanged.append((environment, environment.token_url, app_key.app_id, code))
                return pair(f"{environment.value}-{code}")

            def refresh(self, _refresh_token: str) -> TokenResponse:
                raise AssertionError("auth does not refresh")

        return _Endpoint()


class FakeServer:
    def __init__(self, *, offline: bool = False) -> None:
        self.offline = offline
        self.posted: list[str] = []

    def client(self, _base_url: str) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            if self.offline:
                raise httpx.ConnectError("connection refused")
            self.posted.append(request.url.path)
            return httpx.Response(200, json={"state": "connected"})

        return httpx.Client(
            base_url="http://localhost:8000", transport=httpx.MockTransport(handler)
        )


class PinterestAuthHarness:
    def __init__(self, workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
        self.workspace = workspace
        self.oauth = FakeOAuth()
        self.server = FakeServer()
        self.production = FakePinterest(Environment.PRODUCTION, username="naturallyinked")
        self.sandbox = FakePinterest(
            Environment.SANDBOX, boards=[ApiBoard(id="b1", name="Sandbox Board")]
        )
        self._monkeypatch = monkeypatch
        self.script: scripted.Scripted

    def _client(self, _ws: Workspace, env: Environment) -> PinterestClient:
        return self.production if env is Environment.PRODUCTION else self.sandbox

    def backends(self) -> Backends:
        return Backends(
            oauth_client=self.oauth.client,
            pinterest_client=self._client,
            wait_for_redirect=self.oauth.redirect,
            open_browser=self.oauth.open_browser,
            server_client=self.server.client,
            now=lambda: T0,
        )

    def auth(
        self,
        answers: scripted.Answers | None = None,
        *,
        production_only: bool = False,
        sandbox_only: bool = False,
    ) -> list[str]:
        self.script = script = scripted.install(self._monkeypatch, {**ANSWERS, **(answers or {})})
        run_pinterest_auth(
            self.workspace,
            production_only=production_only,
            sandbox_only=sandbox_only,
            backends=self.backends(),
        )
        return script.asked

    def disconnect(self) -> None:
        run_pinterest_disconnect(self.workspace, backends=self.backends())

    @property
    def env(self) -> dict[str, str]:
        path = self.workspace.root / layout.ENV_FILE
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def tokens(self, env: Environment) -> dict[str, Any] | None:
        path = connections.pinterest_tokens_file(self.workspace.root, env)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


@pytest.fixture
def harness(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinterestAuthHarness:
    for var in (PINTEREST_APP_ID_VAR, PINTEREST_APP_SECRET_VAR):
        monkeypatch.delenv(var, raising=False)
    return PinterestAuthHarness(Workspace.discover(root_override=workspace_root), monkeypatch)


def test_auth_runs_production_then_sandbox_exchanges_at_each_url_writes_both_and_notifies_server(
    harness: PinterestAuthHarness, capsys: pytest.CaptureFixture[str]
) -> None:
    asked = harness.auth()

    assert len(asked) == 2
    assert harness.script.hidden == ["Pinterest App Secret:"]
    assert harness.env == {
        PINTEREST_APP_ID_VAR: "1662703",
        PINTEREST_APP_SECRET_VAR: "fake-app-secret",
    }
    assert len(harness.oauth.browsed) == 2
    states = [dict(parse_qsl(urlsplit(url).query))["state"] for url in harness.oauth.browsed]
    assert states[0] != states[1]
    assert harness.oauth.exchanged == [
        (Environment.PRODUCTION, Environment.PRODUCTION.token_url, "1662703", "code-1"),
        (Environment.SANDBOX, Environment.SANDBOX.token_url, "1662703", "code-2"),
    ]
    prod = harness.tokens(Environment.PRODUCTION)
    sbx = harness.tokens(Environment.SANDBOX)
    assert prod is not None
    assert prod["environment"] == "production"
    assert prod["access_token"] == "pina_fake-production-code-1"
    assert sbx is not None
    assert sbx["environment"] == "sandbox"
    assert sbx["access_token"] == "pina_fake-sandbox-code-2"
    assert harness.production.calls == ["user_account"]
    assert harness.sandbox.calls == ["boards", "pins"]
    assert harness.server.posted == ["/api/pinterest/connection/refresh"]
    out = capsys.readouterr().out
    assert "Connected to Pinterest as naturallyinked (business account)" in out


def test_auth_skips_app_key_prompt_when_already_stored(harness: PinterestAuthHarness) -> None:
    (harness.workspace.root / layout.ENV_FILE).write_bytes(
        f"{PINTEREST_APP_ID_VAR}=1662703\n{PINTEREST_APP_SECRET_VAR}=stored-secret\n".encode()
    )

    asked = harness.auth()

    assert asked == []
    assert len(harness.oauth.exchanged) == 2


def test_sandbox_only_leaves_production_token_file_alone(harness: PinterestAuthHarness) -> None:
    harness.auth()
    original_prod = harness.tokens(Environment.PRODUCTION)
    harness.oauth.browsed.clear()
    harness.oauth.exchanged.clear()

    harness.auth(sandbox_only=True)

    assert len(harness.oauth.browsed) == 1
    assert [env for env, *_ in harness.oauth.exchanged] == [Environment.SANDBOX]
    assert harness.tokens(Environment.PRODUCTION) == original_prod
    sbx = harness.tokens(Environment.SANDBOX)
    assert sbx is not None
    assert sbx["access_token"] == "pina_fake-sandbox-code-3"


def test_production_only_leaves_sandbox_token_file_alone(harness: PinterestAuthHarness) -> None:
    harness.auth()
    original_sbx = harness.tokens(Environment.SANDBOX)
    harness.oauth.browsed.clear()
    harness.oauth.exchanged.clear()

    harness.auth(production_only=True)

    assert len(harness.oauth.browsed) == 1
    assert [env for env, *_ in harness.oauth.exchanged] == [Environment.PRODUCTION]
    assert harness.tokens(Environment.SANDBOX) == original_sbx


def test_both_only_flags_together_are_refused(harness: PinterestAuthHarness) -> None:
    with pytest.raises(typer.Exit):
        harness.auth(production_only=True, sandbox_only=True)


def test_auth_refuses_wrong_state_and_writes_nothing(harness: PinterestAuthHarness) -> None:
    harness.oauth.redirected = [Callback(code="c", state="wrong-state")]

    with pytest.raises(OAuthError) as caught:
        harness.auth()

    assert caught.value.error == "state_mismatch"
    assert harness.oauth.exchanged == []
    assert harness.tokens(Environment.PRODUCTION) is None
    assert harness.tokens(Environment.SANDBOX) is None


def test_auth_succeeds_and_clears_needs_auth_when_server_is_offline(
    harness: PinterestAuthHarness,
) -> None:
    conn = PinterestConnection(
        harness.workspace,
        lambda _ws, env: harness.production if env is Environment.PRODUCTION else harness.sandbox,
    )
    harness.production.fail(PinterestAuthError(Environment.PRODUCTION, "Expired"))
    with pytest.raises(PinterestAuthError):
        conn.client(Environment.PRODUCTION).boards()
    assert conn.needs_auth(Environment.PRODUCTION) is not None
    harness.server.offline = True

    harness.auth()

    assert harness.tokens(Environment.PRODUCTION) is not None
    assert harness.tokens(Environment.SANDBOX) is not None
    assert conn.needs_auth(Environment.PRODUCTION) is None
    # The account's boards are read again before anything goes up on one.
    assert inventory_state.read(harness.workspace).boards_due


def test_disconnect_deletes_tokens_stats_and_pin_links_and_calls_forget(
    harness: PinterestAuthHarness,
) -> None:
    harness.auth()
    harness.server.posted.clear()
    stats = harness.workspace.pinterest_stats_file()
    stats.parent.mkdir(parents=True, exist_ok=True)
    stats.write_bytes(b'{"pins": {}}')
    store = PinterestStore(harness.workspace)
    store.put_week(PinWeek(id=WEEK, status="running", created_at=T0))
    posted = make_pin(
        1,
        status="posted",
        board="Hiking Shirts",
        pinterest_id="555111222",
        url="https://www.pinterest.com/pin/555111222/",
    )
    store.put_pin(posted)

    harness.disconnect()

    assert harness.tokens(Environment.PRODUCTION) is None
    assert harness.tokens(Environment.SANDBOX) is None
    assert not stats.exists()
    assert harness.server.posted == ["/api/pinterest/connection/forget"]
    after = store.pin(posted.id)
    assert after == posted.model_copy(
        update={"pinterest_id": None, "id_verified": False, "url": None}
    )


def test_signing_in_to_one_environment_leaves_the_other_s_refusal(
    harness: PinterestAuthHarness,
) -> None:
    harness.auth()
    conn = PinterestConnection(
        harness.workspace,
        lambda _ws, env: harness.production if env is Environment.PRODUCTION else harness.sandbox,
    )
    for environment, fake in (
        (Environment.PRODUCTION, harness.production),
        (Environment.SANDBOX, harness.sandbox),
    ):
        fake.fail(PinterestAuthError(environment, "Expired"))
        with pytest.raises(PinterestAuthError):
            conn.client(environment).boards()

    harness.auth(sandbox_only=True)
    conn.refresh()

    assert conn.needs_auth(Environment.SANDBOX) is None
    assert conn.needs_auth(Environment.PRODUCTION) is not None


def _expect_exit(harness: PinterestAuthHarness, monkeypatch: pytest.MonkeyPatch) -> str:
    """What the command itself prints when it fails."""
    scripted.install(monkeypatch, ANSWERS)
    monkeypatch.setattr(pinterest_auth, "Backends", harness.backends)
    result = CliRunner().invoke(
        pinterest_cli.app, ["auth", "--root", str(harness.workspace.root), "--production-only"]
    )
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    return result.output


@pytest.mark.parametrize(
    "failure",
    [
        OAuthError("access_denied", "the consent page was refused"),
        CallbackError("no redirect arrived"),
        PinterestUnreachableError("Pinterest couldn't be reached"),
    ],
)
def test_a_failed_sign_in_is_a_message_not_a_traceback(
    harness: PinterestAuthHarness, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    def fail() -> Callback:
        raise failure

    monkeypatch.setattr(harness.oauth, "redirect", fail)

    said = _expect_exit(harness, monkeypatch)

    assert str(failure) in said
    assert harness.tokens(Environment.PRODUCTION) is None


def test_auth_waits_out_a_pause_before_it_opens_the_browser(
    harness: PinterestAuthHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    PinterestConnection(harness.workspace, harness._client, now=lambda: T0).pause(
        Environment.PRODUCTION, T0 + timedelta(hours=1)
    )

    said = _expect_exit(harness, monkeypatch)

    assert "waiting before it calls Pinterest again" in said
    assert harness.oauth.browsed == []
    assert harness.production.calls == []


def test_a_pause_set_while_the_consent_page_is_open_stops_the_exchange(
    harness: PinterestAuthHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = PinterestConnection(harness.workspace, harness._client, now=lambda: T0)
    accept = harness.oauth.redirect

    def slow() -> Callback:
        connection.pause(Environment.PRODUCTION, None)
        return accept()

    monkeypatch.setattr(harness.oauth, "redirect", slow)

    with pytest.raises(PinterestPausedError):
        harness.auth(production_only=True)

    assert harness.oauth.exchanged == []


def test_a_limit_on_the_code_exchange_pauses_the_app(
    harness: PinterestAuthHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    until = T0 + timedelta(minutes=30)

    def limited(*_args: object) -> TokenResponse:
        raise PinterestRateLimitedError("Too many calls", status=429, retry_at=until)

    key = PinterestAppKey("1", "s")
    endpoint = harness.oauth.client(harness.workspace, key, Environment.PRODUCTION)
    monkeypatch.setattr(type(endpoint), "exchange", limited)
    monkeypatch.setattr(harness.oauth, "client", lambda *_: endpoint)

    with pytest.raises(PinterestRateLimitedError):
        harness.auth(production_only=True)

    assert auth_state.read(harness.workspace, Environment.PRODUCTION).paused_until == until
    assert harness.server.posted == []


def _exchange_answered(
    harness: PinterestAuthHarness,
    monkeypatch: pytest.MonkeyPatch,
    answer: httpx.Response | httpx.TransportError,
) -> None:
    """The real token client, over ``answer``."""
    monkeypatch.setattr(
        harness.oauth,
        "client",
        lambda _ws, _key, env: oauth_client(harness.workspace, env, answer)[0],
    )


@pytest.mark.parametrize(
    "answer",
    [httpx.ReadTimeout("slow"), httpx.Response(503, text="<html></html>")],
    ids=["a timeout", "a 503"],
)
@pytest.mark.parametrize("environment", list(Environment))
def test_an_exchange_that_pinterest_couldn_t_answer_pauses_the_app(
    harness: PinterestAuthHarness,
    monkeypatch: pytest.MonkeyPatch,
    answer: httpx.Response | httpx.TransportError,
    environment: Environment,
) -> None:
    own = environment is Environment.PRODUCTION
    _exchange_answered(harness, monkeypatch, answer)

    with pytest.raises(PinterestError):
        harness.auth(production_only=own, sandbox_only=not own)

    paused = auth_state.read(harness.workspace, environment).paused_until
    assert paused == T0 + timedelta(minutes=10)
    assert harness.server.posted == []
    said = _expect_exit(harness, monkeypatch) if own else ""
    assert not own or "waiting before it calls Pinterest again" in said


def test_a_refused_code_doesn_t_pause_the_app(
    harness: PinterestAuthHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _exchange_answered(harness, monkeypatch, httpx.Response(400, json={"error": "invalid_grant"}))

    with pytest.raises(OAuthError):
        harness.auth(production_only=True)

    assert auth_state.read(harness.workspace, Environment.PRODUCTION).paused_until is None


def test_a_limit_on_the_check_pauses_the_app_and_keeps_the_sign_in(
    harness: PinterestAuthHarness,
) -> None:
    until = T0 + timedelta(minutes=30)
    harness.production.fail(PinterestRateLimitedError("Too many", status=429, retry_at=until))

    with pytest.raises(PinterestRateLimitedError):
        harness.auth()

    assert auth_state.read(harness.workspace, Environment.PRODUCTION).paused_until == until
    assert harness.tokens(Environment.PRODUCTION) is not None
    assert harness.tokens(Environment.SANDBOX) is None
    assert harness.server.posted == ["/api/pinterest/connection/refresh"]


def test_disconnect_works_with_no_server_running(harness: PinterestAuthHarness) -> None:
    harness.auth()
    stats = harness.workspace.pinterest_stats_file()
    stats.parent.mkdir(parents=True, exist_ok=True)
    stats.write_bytes(b'{"pins": {}}')
    harness.server.offline = True

    harness.disconnect()

    assert harness.tokens(Environment.PRODUCTION) is None
    assert harness.tokens(Environment.SANDBOX) is None
    assert not stats.exists()
