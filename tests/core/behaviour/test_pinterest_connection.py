"""``PinterestConnection``: token status, refresh-failure recording and push deduplication,
recovery on success, refresh/forget, sign-in helpers, and local disconnect (D1, ADR-0082)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core import connections
from etsy_listings.core.application.pinterest.connection import (
    NEEDS_YOU_BODY,
    NEEDS_YOU_SANDBOX_BODY,
    NEEDS_YOU_TITLE,
    PinterestConnection,
    begin_pinterest_sign_in,
    complete_pinterest_sign_in,
    disconnect_workspace,
)
from etsy_listings.core.application.pinterest.weeks import PinterestPushes
from etsy_listings.core.clients.oauth_callback import Callback
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    Environment,
    NewBoard,
    OAuthError,
    PinterestAuthError,
    PinterestBudgetSpentError,
    PinterestClient,
    PinterestError,
    PinterestPausedError,
    PinterestRateLimitedError,
    PinterestSignedOutError,
    PinterestTokenStore,
    PinterestUnreachableError,
    TokenResponse,
)
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.config.secrets import PinterestAppKey
from etsy_listings.core.pinterest import auth_state
from etsy_listings.core.pinterest.model import PinWeek
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.push.devices import DeviceStore, Subscription, SubscriptionKeys
from etsy_listings.core.push.sender import RecordingSender
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.gates import STAYS_OUT, Gate, workers
from tests.support.pinterest import WEEK, make_pin
from tests.support.pinterest_api import Clock, Grant, pair, signed_in

T0 = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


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
        auth_state.signed_in(workspace, env)


def _store_app_key(workspace: Workspace) -> None:
    with (workspace.root / layout.ENV_FILE).open("ab") as env_file:
        env_file.write(b"\nPINTEREST_APP_ID=123\nPINTEREST_APP_SECRET=not-a-real-secret\n")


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
    assert (conn.status().production.state, conn.status().sandbox.state) == ("missing", "missing")

    _write_tokens(workspace, Environment.PRODUCTION)
    half = conn.status()
    assert half.state == "unconnected"
    assert (half.production.state, half.sandbox.state) == ("working", "missing")

    _write_tokens(workspace, Environment.SANDBOX)
    connected = conn.status()
    assert connected.state == "connected"
    assert (connected.production.state, connected.sandbox.state) == ("working", "working")
    assert connected.access == "trial"


def _refuse(conn: PinterestConnection, fake: FakePinterest, why: str = "Refused") -> None:
    fake.fail(PinterestAuthError(fake.environment, why))
    with pytest.raises(PinterestAuthError):
        conn.client(fake.environment).boards()


def _bodies(sender: RecordingSender) -> list[str]:
    return [push.body for _device, push in sender.sent]


def test_a_refusal_is_recorded_and_pushed_once_until_a_success_clears_it(
    workspace_root: Path,
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION, Environment.SANDBOX)
    conn, prod, sbx, sender, clock = _connection(workspace)

    _refuse(conn, prod, "Refresh refused")

    issue = conn.needs_auth(Environment.PRODUCTION)
    assert issue is not None
    assert ("Refresh refused" in issue.reason, issue.at) == (True, T0)
    assert conn.status().state == "needs_auth"
    [(_device, push)] = sender.sent
    assert (push.title, push.body, push.path) == (NEEDS_YOU_TITLE, NEEDS_YOU_BODY, "/pinterest")

    clock.advance(timedelta(minutes=5))
    _refuse(conn, prod, "Still refused")
    conn.client(Environment.SANDBOX).boards()
    again = conn.needs_auth(Environment.PRODUCTION)
    assert again is not None
    assert (again.at, len(sender.sent)) == (T0 + timedelta(minutes=5), 1)

    conn.client(Environment.PRODUCTION).boards()
    assert conn.needs_auth(Environment.PRODUCTION) is None
    assert conn.status().state == "connected"

    _refuse(conn, sbx, "Sandbox expired")
    assert _bodies(sender) == [NEEDS_YOU_BODY, NEEDS_YOU_SANDBOX_BODY]


def test_a_sandbox_refusal_leaves_production_s_in_place(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION, Environment.SANDBOX)
    conn, prod, sbx, sender, _clock = _connection(workspace)

    _refuse(conn, prod)
    _refuse(conn, sbx)

    assert (conn.status().production.state, conn.status().sandbox.state) == ("refused", "refused")
    assert not conn.can_read(Environment.PRODUCTION)
    assert _bodies(sender) == [NEEDS_YOU_BODY]  # its command signs in to both


def test_a_sign_in_clears_only_its_own_environment_and_refresh_starts_a_read(
    workspace_root: Path,
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION, Environment.SANDBOX)
    events: list[str] = []
    conn, prod, sbx, *_ = _connection(workspace, on_refresh=events)
    _refuse(conn, prod)
    _refuse(conn, sbx)

    _write_tokens(workspace, Environment.PRODUCTION)
    after = conn.refresh()

    assert (after.production.state, after.sandbox.state) == ("working", "refused")
    assert events == ["refresh"]


def test_a_sign_in_never_made_is_pushed_once_and_one_given_up_never(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    conn, _prod, _sbx, sender, clock = _connection(workspace)

    conn.keep_signed_in()
    assert _bodies(sender) == [], "Pinterest was never set up"

    _store_app_key(workspace)
    for _day in range(3):
        conn.keep_signed_in()
        clock.advance(timedelta(days=1))
    assert _bodies(sender) == [NEEDS_YOU_BODY]

    _write_tokens(workspace, Environment.PRODUCTION, Environment.SANDBOX)
    disconnect_workspace(workspace, now=clock())
    conn.keep_signed_in()
    assert _bodies(sender) == [NEEDS_YOU_BODY]


def test_a_sign_in_whose_tokens_are_gone_is_pushed_without_an_app_key(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION, Environment.SANDBOX)
    for environment in Environment:
        connections.pinterest_tokens_file(workspace.root, environment).unlink()
    conn, _prod, _sbx, sender, _clock = _connection(workspace)

    conn.keep_signed_in()

    assert _bodies(sender) == [NEEDS_YOU_BODY]


def test_only_the_sandbox_missing_asks_for_the_sandbox_alone(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION)
    conn, prod, sbx, sender, _clock = _connection(workspace)

    conn.keep_signed_in()

    assert _bodies(sender) == [NEEDS_YOU_SANDBOX_BODY]
    assert (prod.calls, sbx.calls) == (["keep_signed_in"], [])


def test_an_idle_sign_in_is_renewed_daily_and_a_refusal_there_is_told(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION, Environment.SANDBOX)
    conn, prod, sbx, sender, _clock = _connection(workspace)
    sbx.fail(PinterestAuthError(Environment.SANDBOX, "Too old"))

    conn.keep_signed_in()

    assert (prod.calls, sbx.calls) == (["keep_signed_in"], ["keep_signed_in"])
    assert conn.status().sandbox.state == "refused"
    assert _bodies(sender) == [NEEDS_YOU_SANDBOX_BODY]


@pytest.mark.parametrize(
    ("failure", "about_one", "waits"),
    [
        (PinterestRateLimitedError("limited", status=429), True, timedelta(minutes=10)),
        (
            PinterestRateLimitedError("l", retry_at=T0 + timedelta(hours=9)),
            True,
            timedelta(hours=9),
        ),
        (PinterestRateLimitedError("l", retry_at=T0 + HOUR / 720), True, HOUR / 720),
        (PinterestUnreachableError("no answer"), True, timedelta(minutes=10)),
        (PinterestError("no such list", status=404), False, timedelta(minutes=10)),
        (PinterestError("board name too long", status=400), True, timedelta()),
        (PinterestBudgetSpentError("today's calls are used up"), False, timedelta()),
    ],
    ids=["429", "hours", "seconds", "no answer", "a list refused", "one pin refused", "budget"],
)
def test_a_failure_pauses_every_call_until_pinterest_may_answer_again(
    workspace_root: Path, failure: PinterestError, *, about_one: bool, waits: timedelta
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION, Environment.SANDBOX)
    conn, prod, _sbx, _sender, clock = _connection(workspace)
    client = conn.client(Environment.PRODUCTION)
    prod.fail(failure)
    with pytest.raises(PinterestError):
        client.create_board(NewBoard(name="Trail Shirts")) if about_one else client.boards()

    until = T0 + waits if waits else None
    assert conn.status().production.paused_until == until
    assert conn.paused_until(Environment.SANDBOX, clock()) is None
    asked = len(prod.calls)
    if waits:
        # Another connection is a restarted server's.
        later, *_ = _connection(workspace, production=prod, clock=clock)
        with pytest.raises(PinterestPausedError, match="until"):
            later.client(Environment.PRODUCTION).boards()
        assert len(prod.calls) == asked
        clock.advance(waits)
    client.boards()
    assert len(prod.calls) == asked + 1


def test_the_pause_starts_when_pinterest_answers_and_is_never_shortened(
    workspace_root: Path,
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION)
    clock = Clock(T0)

    class Slow(FakePinterest):
        def boards(self) -> list[ApiBoard]:
            clock.advance(timedelta(minutes=7))
            return super().boards()

    slow = Slow()
    conn, *_ = _connection(workspace, production=slow, clock=clock)
    slow.fail(PinterestError("down", status=503))
    with pytest.raises(PinterestError):
        conn.client(Environment.PRODUCTION).boards()
    assert conn.status().production.paused_until == T0 + timedelta(minutes=17)

    conn.pause(Environment.PRODUCTION, T0 + timedelta(minutes=8))
    assert conn.status().production.paused_until == T0 + timedelta(minutes=17)


def test_a_client_from_before_a_disconnect_calls_and_records_nothing(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION)
    conn, prod, _sbx, sender, _clock = _connection(workspace)
    client = conn.client(Environment.PRODUCTION)

    disconnect_workspace(workspace, now=T0)
    _write_tokens(workspace, Environment.PRODUCTION)

    with pytest.raises(PinterestSignedOutError):
        client.boards()
    with pytest.raises(PinterestSignedOutError), client.committing():
        raise AssertionError("nothing is saved")
    assert (prod.calls, sender.sent, conn.status().production.state) == ([], [], "working")


def test_a_refusal_that_comes_after_a_new_sign_in_is_not_the_new_one_s(
    workspace_root: Path,
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    _write_tokens(workspace, Environment.PRODUCTION)

    class Refused(FakePinterest):
        def boards(self) -> list[ApiBoard]:
            _write_tokens(workspace, Environment.PRODUCTION)
            raise PinterestAuthError(Environment.PRODUCTION, "the old one")

    conn, _prod, _sbx, sender, _clock = _connection(workspace, production=Refused())
    with pytest.raises(PinterestSignedOutError):
        conn.client(Environment.PRODUCTION).boards()

    assert (conn.status().production.state, sender.sent) == ("working", [])


def test_a_disconnect_waits_for_a_refresh_under_way_which_then_restores_nothing(
    workspace_root: Path,
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    clock, held = Clock(T0), Gate("the refresh")
    path = connections.pinterest_tokens_file(workspace.root, Environment.PRODUCTION)
    store = signed_in(path, Grant(before=held.hold), clock)
    clock.advance(timedelta(days=30))

    with workers(held) as start:
        refresh = start("refresh", store.access_token)
        held.wait_entered()
        gone = start("disconnect", lambda: disconnect_workspace(workspace, now=clock()))
        gone.thread.join(STAYS_OUT)
        held.release()
        refresh.outcome()
        gone.outcome()

    assert not path.exists()


def test_forget_deletes_stats_cache_and_triggers_hook(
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

    disconnect_workspace(workspace, now=T0)

    assert not connections.pinterest_tokens_file(workspace_root, Environment.PRODUCTION).exists()
    assert not connections.pinterest_tokens_file(workspace_root, Environment.SANDBOX).exists()
    assert not stats_file.exists()
    assert conn.needs_auth(Environment.PRODUCTION) is None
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

    disconnect_workspace(workspace, now=T0)

    for original in (posted, scheduled):
        after = store.pin(original.id)
        assert after is not None
        assert after.pinterest_id is None
        assert after.url is None
        assert after == original.model_copy(
            update={"pinterest_id": None, "id_verified": False, "url": None}
        )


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
