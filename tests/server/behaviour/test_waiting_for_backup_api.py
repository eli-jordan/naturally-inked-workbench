"""What the API reports while a backup's pause holds work (workspace-backup
plan, decision P4): ``waiting_for_backup`` on a deploy run, a manual AI run,
a batch row and a Prepare job submitted during the pause, and the flag
clearing once the pause ends.

Through the app the seller drives, with its lifespan running, because what
this pins is that the server builds one gate and every coordinator shares it.
The pause itself is the gate on ``app.state``, as the backup coordinator
will hold it; how each coordinator holds and releases work is its own
behaviour test's subject under ``tests/core/behaviour``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.application.job_gate import JobGate
from etsy_listings.core.clients.printify.fakes import FakeCatalogClient
from etsy_listings.core.engine.context import EventSink, RunContext
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app

from tests.support.ai_runs import ChainProvider, seed_prompts, seeded_market, wait_for
from tests.support.batches import a_listing_template
from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.clients import FakeClients
from tests.support.marigold import PreparationRuntime, marigold_template

Json = dict[str, Any]


def _context(workspace: Workspace, on_event: EventSink | None) -> RunContext:
    sink = {"on_event": on_event} if on_event is not None else {}
    return RunContext(workspace=workspace, catalog=FakeCatalogClient([], {}, {}), **sink)


@pytest.fixture
def client(workspace_root: Path) -> Iterator[TestClient]:
    seed_prompts(workspace_root)
    workspace = marigold_template(workspace_root)
    a_listing_template(workspace)
    provider = ChainProvider()
    app = create_app(
        workspace,
        context_factory=_context,
        seo_provider_factory=lambda _workspace, _ai: [provider],
        preparation_runtime=PreparationRuntime(),
        clients=FakeClients(etsy_market=seeded_market()).factories(),
    )
    with TestClient(app) as test_client:
        yield test_client


def _get(client: TestClient, url: str) -> Json:
    response = client.get(url)
    assert response.status_code == 200, response.text
    body: Json = response.json()
    return body


@contextmanager
def _held(client: TestClient, url: str, body: Json, *, ends: str) -> Iterator[Json]:
    """Submit ``body`` during a pause and check it waits, queued; the block gets the answer. When
    the block ends the pause does too, and the work must run until its phase is ``ends``."""
    gate: JobGate = client.app.state.services.job_gate  # type: ignore[attr-defined]  # -- TestClient.app is the ASGI app create_app returned
    gate.pause()
    created = client.post(url, json=body)
    assert created.status_code == 202, created.text
    submitted = f"{url}/{created.json()['id']}"
    assert (created.json()["phase"], created.json()["waiting_for_backup"]) == ("queued", True)
    assert _get(client, submitted)["waiting_for_backup"] is True

    yield created.json()

    gate.resume()
    wait_for(lambda: _get(client, submitted)["phase"] == ends, timeout=30)
    assert _get(client, submitted)["waiting_for_backup"] is False


def test_a_deploy_run_submitted_during_a_pause_waits_for_backup(client: TestClient) -> None:
    plan: Json = {"kind": "plan", "scope": "listings", "listings": [LISTING]}

    with _held(client, "/api/runs", plan, ends="ready"):
        pass


def test_a_manual_ai_run_started_during_a_pause_is_queued_waiting_for_backup(
    client: TestClient,
) -> None:
    with _held(client, "/api/ai/runs", {"listing": LISTING}, ends="done") as run:
        assert run["started_at"] is None
        found = _get(client, f"/api/ai/runs?listing={LISTING}")
        assert (found["id"], found["waiting_for_backup"]) == (run["id"], True)

    finished = _get(client, f"/api/ai/runs/{run['id']}")
    assert finished["started_at"] > finished["created_at"]


def test_a_prepare_job_submitted_during_a_pause_waits_for_backup(client: TestClient) -> None:
    preparation = "/api/templates/shirt/preparation"
    revision = _get(client, preparation)["config_revision"]
    body: Json = {"template": "shirt", "config_revision": revision, "request_id": "during"}

    with _held(client, "/api/preparation/jobs", body, ends="completed"):
        assert _get(client, preparation)["active_job"]["waiting_for_backup"] is True
