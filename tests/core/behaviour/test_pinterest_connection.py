"""``PinterestConnection``: token status, refresh-failure recording and push deduplication,
recovery on success, refresh/forget, sign-in helpers, and local disconnect (D1, ADR-0082)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core import connections
from etsy_listings.core.application.pinterest.connection import (
    NEEDS_YOU_BODY,
    NEEDS_YOU_TITLE,
    PinterestConnection,
    begin_pinterest_sign_in,
    complete_pinterest_sign_in,
    disconnect_workspace,
)
from etsy_listings.core.application.pinterest.weeks import PinterestPushes
from etsy_listings.core.clients.oauth_callback import Callback
from etsy_listings.core.clients.pinterest import (
    Environment,
    OAuthError,
    PinterestAuthError,
    PinterestClient,
    PinterestTokenStore,
    TokenResponse,
)
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.config.secrets import PinterestAppKey
from etsy_listings.core.pinterest.model import PinWeek
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.push.devices import DeviceStore, Subscription, SubscriptionKeys
from etsy_listings.core.push.sender import RecordingSender
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest import WEEK, make_pin
from tests.support.pinterest_api import Clock, Grant, pair

T0 = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)


def _setup_device(workspace: Workspace) -> RecordingSender:
    sender = RecordingSender()
    DeviceStore(workspace).add(
        Subscription(
            endpoint="https://web.push.apple.com/device",
            keys=SubscriptionKeys(p256dh="key", auth="auth"),
        ),
        name="iPhone",
        origin="https://pc.example.ts.net",
        now=T0,
    )
    return sender


def _write_tokens(workspace: Workspace, *environments: Environment) -> None:
    clock = Clock(T0)
    for env in environments:
        path = connections.pinterest_tokens_file(workspace.root, env)
        PinterestTokenStore(path, Grant(env), now=clock).record(pair(env.value))


def _connection(
    workspace: Workspace,
    *,
    production: FakePinterest | None = None,
    sandbox: FakePinterest | None = None,
    clock: Clock | None = None,
    on_refresh: list[str] | None = None,
    on_forget: list[str] | None = None,
) -> tuple[PinterestConnection, FakePinterest, FakePinterest, RecordingSender, Clock]:
    prod = production or FakePinterest(Environment.PRODUCTION)
    sbx = sandbox or FakePinterest(Environment.SANDBOX)
    now = clock or Clock(T0)
    sender = _setup_device(workspace)
    pushes = PinterestPushes(DeviceStore(workspace), sender)

    def factory(_ws: Workspace, env: Environment) -> PinterestClient:
        return prod if env is Environment.PRODUCTION else sbx

    conn = PinterestConnection(
        workspace,
        factory,
        pushes=pushes,
        now=now,
        on_refresh=None if on_refresh is None else lambda: on_refresh.append("refresh"),
        on_forget=None if on_forget is None else lambda: on_forget.append("forget"),
    )
    return conn, prod, sbx, sender, now


def test_status_reflects_which_tokens_exist_without_refreshing(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    conn, *_ = _connection(workspace)

    assert conn.status().state == "unconnected"
    assert not conn.status().production
    assert not conn.status().sandbox

    _write_tokens(workspace, Environment.PRODUCTION)
    half = conn.status()
    assert half.state == "unconnected"
    assert half.production
    assert not half.sandbox

    _write_tokens(workspace, Environment.SANDBOX)
    connected = conn.status()
    assert connected.state == "connected"
    assert connected.production
    assert connected.sandbox
    assert connected.needs_auth is None
    assert connected.access == "trial"


def test_refresh_failure_records_needs_auth_and_pushes_once_until_a_success_clears_it(
    workspace_root: Path,
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION, Environment.SANDBOX)
    conn, prod, sbx, sender, clock = _connection(workspace)

    prod.fail(PinterestAuthError(Environment.PRODUCTION, "Refresh refused"))
    with pytest.raises(PinterestAuthError):
        conn.client(Environment.PRODUCTION).boards()

    issue = conn.needs_auth(Environment.PRODUCTION)
    assert issue is not None
    assert issue.environment is Environment.PRODUCTION
    assert "Refresh refused" in issue.reason
    assert issue.at == T0
    assert issue.pushed_at == T0
    assert conn.status().state == "needs_auth"
    assert len(sender.sent) == 1
    _device, push = sender.sent[0]
    assert (push.title, push.body, push.path) == (NEEDS_YOU_TITLE, NEEDS_YOU_BODY, "/pinterest")

    # A second failure does not push again.
    clock.advance(timedelta(minutes=5))
    prod.fail(PinterestAuthError(Environment.PRODUCTION, "Still refused"))
    with pytest.raises(PinterestAuthError):
        conn.client(Environment.PRODUCTION).pins()

    assert len(sender.sent) == 1
    again = conn.needs_auth(Environment.PRODUCTION)
    assert again is not None
    assert again.pushed_at == T0
    assert again.at == T0 + timedelta(minutes=5)

    # A successful call in the other environment does not clear production's needs-you record.
    sbx.boards()
    conn.client(Environment.SANDBOX).boards()
    assert conn.needs_auth(Environment.PRODUCTION) is not None

    # A successful call in the failed environment clears it.
    conn.client(Environment.PRODUCTION).boards()
    assert conn.needs_auth() is None
    assert conn.status().state == "connected"

    # A fresh failure after recovery pushes again.
    clock.advance(timedelta(hours=1))
    sbx.fail(PinterestAuthError(Environment.SANDBOX, "Sandbox expired"))
    with pytest.raises(PinterestAuthError):
        conn.client(Environment.SANDBOX).boards()
    assert len(sender.sent) == 2
    assert conn.needs_auth(Environment.SANDBOX) is not None


def test_refresh_clears_needs_auth_and_triggers_hook(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION, Environment.SANDBOX)
    events: list[str] = []
    conn, prod, *_ = _connection(workspace, on_refresh=events)

    prod.fail(PinterestAuthError(Environment.PRODUCTION, "Expired"))
    with pytest.raises(PinterestAuthError):
        conn.client(Environment.PRODUCTION).boards()
    assert conn.status().state == "needs_auth"

    after = conn.refresh()
    assert after.state == "connected"
    assert conn.needs_auth() is None
    assert events == ["refresh"]


def test_forget_clears_needs_auth_deletes_stats_cache_and_triggers_hook(
    workspace_root: Path,
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    stats_file = workspace.pinterest_stats_file()
    stats_file.parent.mkdir(parents=True, exist_ok=True)
    stats_file.write_bytes(b"{}")
    events: list[str] = []
    conn, prod, *_ = _connection(workspace, on_forget=events)
    prod.fail(PinterestAuthError(Environment.PRODUCTION, "Expired"))
    with pytest.raises(PinterestAuthError):
        conn.client(Environment.PRODUCTION).boards()

    after = conn.forget()
    assert after.state == "unconnected"
    assert conn.needs_auth() is None
    assert not stats_file.exists()
    assert events == ["forget"]


def test_disconnect_workspace_removes_pinterest_tokens_stats_and_auth_issue_only(
    workspace_root: Path,
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION, Environment.SANDBOX)
    etsy_tokens = workspace_root / layout.AUTH_DIR / layout.ETSY_TOKENS_FILE
    etsy_tokens.write_bytes(b'{"kept": true}')
    stats_file = workspace.pinterest_stats_file()
    stats_file.parent.mkdir(parents=True, exist_ok=True)
    stats_file.write_bytes(b"{}")
    conn, prod, *_ = _connection(workspace)
    prod.fail(PinterestAuthError(Environment.PRODUCTION, "Expired"))
    with pytest.raises(PinterestAuthError):
        conn.client(Environment.PRODUCTION).boards()

    disconnect_workspace(workspace)

    assert not connections.pinterest_tokens_file(workspace_root, Environment.PRODUCTION).exists()
    assert not connections.pinterest_tokens_file(workspace_root, Environment.SANDBOX).exists()
    assert not stats_file.exists()
    assert conn.needs_auth() is None
    assert etsy_tokens.is_file()


def test_disconnect_workspace_clears_pinterest_id_and_url_while_keeping_other_pin_fields(
    workspace_root: Path,
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    store = PinterestStore(workspace)
    store.put_week(PinWeek(id=WEEK, status="running", created_at=T0))
    posted = make_pin(
        1,
        status="posted",
        board="Hiking Shirts",
        link="https://naturallyinkedstudio.etsy.com/listing/111",
        pinterest_id="987654321",
        url="https://www.pinterest.com/pin/987654321/",
    )
    scheduled = make_pin(
        2,
        status="scheduled",
        board="Camping Tees",
        link="https://naturallyinkedstudio.etsy.com/listing/222",
        pinterest_id="123456789",
        url="https://www.pinterest.com/pin/123456789/",
    )
    store.put_pin(posted)
    store.put_pin(scheduled)

    disconnect_workspace(workspace)

    for original in (posted, scheduled):
        after = store.pin(original.id)
        assert after is not None
        assert after.pinterest_id is None
        assert after.url is None
        assert after == original.model_copy(update={"pinterest_id": None, "url": None})


class _FakeExchange:
    def __init__(self, response: TokenResponse) -> None:
        self.response = response
        self.codes: list[str] = []

    def exchange(self, code: str) -> TokenResponse:
        self.codes.append(code)
        return self.response


def test_sign_in_helpers_check_state_and_record_tokens(tmp_path: Path) -> None:
    key = PinterestAppKey("1662703", "fake-secret")
    sign_in = begin_pinterest_sign_in(key)
    exchange = _FakeExchange(pair("signed"))
    path = tmp_path / layout.AUTH_DIR / layout.PINTEREST_TOKENS_FILE
    store = PinterestTokenStore(path, Grant(Environment.PRODUCTION), now=Clock(T0))

    with pytest.raises(OAuthError) as mismatch:
        complete_pinterest_sign_in(
            sign_in, Callback(code="bad", state="wrong"), oauth_client=exchange, tokens=store
        )
    assert mismatch.value.error == "state_mismatch"
    assert exchange.codes == []
    assert store.load() is None

    recorded = complete_pinterest_sign_in(
        sign_in, Callback(code="good", state=sign_in.state), oauth_client=exchange, tokens=store
    )
    assert exchange.codes == ["good"]
    assert recorded.access_token == "pina_fake-signed"
    assert store.load() == recorded
