"""HTTP surface for Pinterest connection status, refresh, forget, and simulator auth toggle
(D1, P2, ADR-0082)."""

from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from etsy_listings.core import connections
from etsy_listings.core.application.simulator.clients import simulator_clients
from etsy_listings.core.clients.pinterest import (
    Environment,
    PinterestAuthError,
    PinterestTokenStore,
)
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app
from etsy_listings.server.api.simulator import SimulatorMode

from tests.support.clients import FakeClients
from tests.support.pinterest_api import Clock, Grant, pair
from tests.support.pinterest_stats import sign_in

T0 = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)


WORKING = {"state": "working", "reason": None, "paused_until": None}
MISSING = {"state": "missing", "reason": None, "paused_until": None}


def _write_tokens(root: Path, *environments: Environment) -> None:
    clock = Clock(T0)
    for env in environments:
        path = connections.pinterest_tokens_file(root, env)
        PinterestTokenStore(path, Grant(env), now=clock).record(pair(env.value))


def test_connection_status_reflects_unconnected_connected_and_needs_auth(
    workspace_root: Path,
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    prod = FakePinterest(Environment.PRODUCTION)
    app = create_app(workspace, clients=FakeClients(pinterest_production=prod).factories())
    with TestClient(app) as client:
        before = client.get("/api/pinterest/connection")
        assert before.status_code == 200, before.text
        assert before.json() == {
            "state": "unconnected",
            "production": MISSING,
            "sandbox": MISSING,
            "access": "trial",
            "sandbox_shadow_until": None,
            "shadow_clean_days": None,
            "shadow_latest_day": None,
            "shadow_latest": None,
            "stats_loading": False,
            "stats_read_at": None,
            "stats_pins": 0,
        }

        _write_tokens(workspace_root, Environment.PRODUCTION, Environment.SANDBOX)
        connected = client.get("/api/pinterest/connection")
        assert connected.status_code == 200
        assert connected.json()["state"] == "connected"
        assert connected.json()["production"] == WORKING
        assert connected.json()["sandbox"] == WORKING

        prod.fail(PinterestAuthError(Environment.PRODUCTION, "Refresh token revoked"))
        with suppress(PinterestAuthError):
            app.state.services.pinterest_connection.client(Environment.PRODUCTION).boards()

        failing = client.get("/api/pinterest/connection")
        assert failing.status_code == 200
        assert failing.json()["state"] == "needs_auth"
        assert failing.json()["production"]["state"] == "refused"
        assert "Refresh token revoked" in failing.json()["production"]["reason"]
        assert failing.json()["sandbox"] == WORKING

        sign_in(workspace)
        refreshed = client.post("/api/pinterest/connection/refresh")
        assert refreshed.status_code == 200
        assert refreshed.json()["state"] == "connected"
        assert refreshed.json()["production"] == WORKING


def test_forget_deletes_stats_cache(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    stats_file = workspace.pinterest_stats_file()
    stats_file.parent.mkdir(parents=True, exist_ok=True)
    stats_file.write_bytes(b"{}")
    prod = FakePinterest(Environment.PRODUCTION)
    app = create_app(workspace, clients=FakeClients(pinterest_production=prod).factories())
    with TestClient(app) as client:
        prod.fail(PinterestAuthError(Environment.PRODUCTION, "Expired"))
        with suppress(PinterestAuthError):
            app.state.services.pinterest_connection.client(Environment.PRODUCTION).boards()

        answer = client.post("/api/pinterest/connection/forget")
        assert answer.status_code == 200, answer.text
        assert answer.json()["state"] == "unconnected"
        assert not stats_file.exists()


def test_simulator_starts_connected_with_fake_pinterest_and_toggles_auth_states(
    workspace_root: Path, tmp_path: Path
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    page = tmp_path / "simulator.html"
    page.write_bytes(b"<!doctype html>")
    app = create_app(
        workspace,
        clients=simulator_clients(workspace_root, "http://localhost:8150"),
        simulator=SimulatorMode(base_url="http://localhost:8150", page=page, seed_pin_week=False),
    )
    with TestClient(app) as client:
        initial = client.get("/api/pinterest/connection")
        assert initial.status_code == 200, initial.text
        assert initial.json()["state"] == "connected"
        assert initial.json()["production"] == initial.json()["sandbox"] == WORKING
        assert isinstance(
            app.state.services.clients.pinterest(workspace, Environment.PRODUCTION), FakePinterest
        )
        assert isinstance(
            app.state.services.clients.pinterest(workspace, Environment.SANDBOX), FakePinterest
        )

        needs = client.post(
            "/api/simulator/pinterest/auth",
            json={"state": "needs_auth", "environment": "production", "reason": "Token expired"},
        )
        assert needs.status_code == 200, needs.text
        assert needs.json()["state"] == "needs_auth"
        assert client.get("/api/pinterest/connection").json()["state"] == "needs_auth"

        unconnected = client.post("/api/simulator/pinterest/auth", json={"state": "unconnected"})
        assert unconnected.status_code == 200
        assert unconnected.json()["state"] == "unconnected"

        restored = client.post("/api/simulator/pinterest/auth", json={"state": "connected"})
        assert restored.status_code == 200
        assert restored.json()["state"] == "connected"


def test_simulator_auth_toggle_is_404_outside_simulator(client: TestClient) -> None:
    answer = client.post("/api/simulator/pinterest/auth", json={"state": "needs_auth"})
    assert answer.status_code == 404
