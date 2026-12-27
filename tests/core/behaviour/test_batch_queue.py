"""The batch AI queue (spec *Batch AI queue*; ADR-0048): every created row drafts only its
brief, a limited number at a time across every batch, round-robin between batches.

Every test drives a real :class:`~etsy_listings.core.application.ai.batch_queue.BatchQueue`
over a real :class:`~etsy_listings.core.application.ai.runner.AiRunner`, the fixture
workspace, a :class:`~tests.support.ai_runs.ChainProvider` and the
in-memory Etsy market. What the tests read back is what the batch summary
reads: the batch record's rows, the listing files and the cached proposal.
A run is held at a step with the provider's gates, and the queue's
dispatcher is waited for with :meth:`BatchQueue.wait_idle`, never a sleep.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.ai.proposals import ProposalStore
from etsy_listings.core.application.ai.batch_queue import BatchQueue
from etsy_listings.core.application.ai.registry import AiRun, AiRunRegistry
from etsy_listings.core.application.ai.runner import AiRunner, timeout_message
from etsy_listings.core.application.job_gate import JobGate
from etsy_listings.core.batches import (
    Batch,
    BatchRow,
    BatchStore,
    StagingStore,
    confirm,
    stage_pngs,
)
from etsy_listings.core.clients.etsy.fakes import FakeEtsyMarketClient
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app

from tests.support.ai_runs import (
    TODAY,
    ChainProvider,
    seed_prompts,
    seed_proposal,
    seeded_market,
    wait_for,
)
from tests.support.batches import LISTING_TEMPLATE, a_listing_template, png, uploads
from tests.support.builders import edit_listing
from tests.support.clients import FakeClients
from tests.support.gates import Gate, backup_waits_out

CREATED = datetime(2026, 9, 27, 11, 42, tzinfo=UTC)
HIKE, CEDAR, LAKE = "night-hike-club", "cedar-trail", "lake-loop"
ONLY_THE_BRIEF_RAN = [("market", "skipped"), ("seo", "skipped")]


class Queue:
    """A batch queue over the fixture workspace, and everything under it."""

    def __init__(self, root: Path, provider: ChainProvider, market: FakeEtsyMarketClient) -> None:
        self.workspace = Workspace.discover(root_override=root)
        self.provider = provider
        self.market = market
        self.now = 0.0
        self.registry = AiRunRegistry()
        self.proposals = ProposalStore(self.workspace)
        self.runner = AiRunner(
            workspace=self.workspace,
            registry=self.registry,
            providers=lambda _workspace, _ai: [provider],
            market_client=lambda _workspace: market,
            proposals=self.proposals,
            now=lambda: TODAY,
            monotonic=lambda: self.now,
            watch_interval=0.01,
        )
        self.staging = StagingStore(self.workspace)
        self.batches = BatchStore(self.workspace)
        self.gate = JobGate()
        """The backup's pause, never paused unless a test pauses it."""
        self.queue = BatchQueue(
            workspace=self.workspace,
            batches=self.batches,
            registry=self.registry,
            runner=self.runner,
            gate=self.gate,
        )

    def confirm(self, *designs: tuple[str, bytes], at: datetime = CREATED) -> Batch:
        session = stage_pngs(self.staging, LISTING_TEMPLATE, uploads(*designs), now=at)
        batch = confirm(self.workspace, self.staging, self.batches, session.id, now=at)
        self.queue.wake()
        return batch

    def rows(self, batch: Batch) -> list[BatchRow]:
        loaded = self.batches.load(batch.id)
        assert loaded is not None
        return loaded.rows

    def states(self, batch: Batch) -> list[str | None]:
        return [row.ai for row in self.rows(batch)]

    def steps(self, batch: Batch) -> list[tuple[str, str]]:
        """The first row's AI steps."""
        return [(step.id, step.state) for step in self.rows(batch)[0].ai_steps]

    def brief(self, name: str = HIKE) -> str:
        return self.workspace.load_listing(name).brief

    def settle(self, batch: Batch, *states: str) -> None:
        wait_for(lambda: self.states(batch) == list(states))

    def idle(self) -> None:
        assert self.queue.wait_idle(timeout=15)

    def batch_runs(self) -> list[str]:
        """The listings whose batch runs are running now."""
        return sorted(run.listing for run in self.registry.active() if run.origin == "batch")

    def settings(self, text: str) -> None:
        self.workspace.settings_file().write_text(text, encoding="utf-8")


def _designs(*names: str, seed: int = 1) -> list[tuple[str, bytes]]:
    return [(f"{name}.png", png(seed + i)) for i, name in enumerate(names)]


@pytest.fixture
def provider() -> ChainProvider:
    return ChainProvider()


@pytest.fixture
def q(workspace_root: Path, provider: ChainProvider) -> Iterator[Queue]:
    seed_prompts(workspace_root)
    queue = Queue(workspace_root, provider, seeded_market())
    a_listing_template(queue.workspace)
    yield queue
    queue.queue.stop()
    queue.runner.shutdown()


# -------------------------------------------------------------- scheduling


def test_batch_drafts_only_the_brief_without_research_or_a_proposal(q: Queue) -> None:
    q.workspace.market_queries_prompt_file().unlink()
    q.workspace.seo_prompt_file().unlink()
    q.runner.market_client = lambda _workspace: pytest.fail("batch must not open market access")
    batch = q.confirm(*_designs(HIKE))

    q.queue.start()

    q.settle(batch, "done")
    assert q.brief().strip()
    assert q.provider.calls == ["brief"]
    assert q.market.calls == []
    assert q.proposals.load(HIKE) is None
    assert q.steps(batch) == [("brief", "done"), *ONLY_THE_BRIEF_RAN]


@pytest.mark.parametrize(
    ("settings", "running"),
    [("", [HIKE]), ("batch_ai:\n  concurrency: 2\n", [CEDAR, HIKE])],
    ids=["one-by-default", "two"],
)
def test_no_more_rows_draft_at_once_than_the_limit(
    q: Queue, settings: str, running: list[str]
) -> None:
    q.settings(settings)
    alongside: list[int] = []
    q.provider.during["brief"] = lambda: alongside.append(len(q.batch_runs()))
    gate = q.provider.gate("brief")
    batch = q.confirm(*_designs(HIKE, CEDAR, LAKE))
    assert q.states(batch) == ["queued"] * 3

    q.queue.start()
    q.idle()

    assert q.batch_runs() == running
    started = len(running)
    assert q.states(batch) == ["running"] * started + ["queued"] * (3 - started)
    gate.set()
    q.settle(batch, "done", "done", "done")
    assert len(alongside) == 3
    assert max(alongside) == started


def test_invalid_settings_refuse_dispatch_instead_of_using_a_default(q: Queue) -> None:
    """A broken file is never a default limit."""
    q.settings("batch_ai:\n  concurency: 2\n")
    batch = q.confirm(*_designs(HIKE))
    with pytest.raises(RefusedError, match=r"batch_ai\.concurency"):
        q.queue.concurrency()
    q.queue.start()
    q.idle()
    assert q.batch_runs() == []
    assert q.states(batch) == ["queued"]


def test_two_batches_are_served_round_robin_oldest_first(q: Queue) -> None:
    started: list[str] = []
    q.provider.during["brief"] = lambda: started.extend(q.batch_runs())
    first = q.confirm(*_designs("a-one", "a-two"), at=CREATED)
    second = q.confirm(*_designs("b-one", "b-two", seed=10), at=CREATED + timedelta(minutes=1))

    q.queue.start()

    q.settle(first, "done", "done")
    q.settle(second, "done", "done")
    assert started == ["a-one", "b-one", "a-two", "b-two"]


def test_admin_limit_changes_apply_to_the_next_dispatch_without_stopping_active_runs(
    q: Queue,
) -> None:
    """ADR-0048: raising starts another row; lowering leaves
    those runs alone, and a later row waits for the smaller allowance."""
    gate = q.provider.gate("brief")
    batch = q.confirm(*_designs(HIKE, CEDAR, LAKE))
    app = create_app(q.workspace)
    # The coordinator queue the server normally wakes after a save.
    app.state.services.ai = SimpleNamespace(queue=q.queue)
    client = TestClient(app)

    def limit(concurrency: int) -> None:
        revision = client.get("/api/admin/settings").json()["revision"]
        saved = client.patch(
            "/api/admin/settings",
            json={"concurrency": concurrency},
            headers={"If-Match": revision},
        )
        assert saved.status_code == 200
        q.idle()

    q.queue.start()
    q.idle()
    assert q.states(batch) == ["running", "queued", "queued"]
    limit(2)
    assert q.states(batch) == ["running", "running", "queued"]
    active = q.batch_runs()
    limit(1)
    assert q.batch_runs() == active
    assert q.states(batch) == ["running", "running", "queued"]

    alongside: list[int] = []
    q.provider.during["brief"] = lambda: alongside.append(len(q.batch_runs()))
    gate.set()
    q.settle(batch, "done", "done", "done")
    assert alongside[-1] == 1


def test_a_manual_run_does_not_count_against_the_limit_and_its_listing_waits(
    q: Queue,
) -> None:
    """Manual runs are outside the batch limit, and a row whose listing a
    manual run holds is skipped until that run ends."""
    batch = q.confirm(*_designs(HIKE, CEDAR))
    gate = q.provider.gate("brief")
    manual = q.registry.create(HIKE, draft_brief=False)
    assert isinstance(manual, AiRun)

    q.queue.start()
    q.idle()

    assert q.batch_runs() == [CEDAR]
    assert q.states(batch) == ["queued", "running"]
    q.runner.start(manual)
    gate.set()
    q.settle(batch, "done", "done")


# ---------------------------------------------------------------- failures


def test_a_failed_brief_leaves_its_listing_and_its_retry_keeps_the_seller_s_own(q: Queue) -> None:
    q.provider.answers["brief"] = ["not json", "still not json"]
    batch = q.confirm(*_designs(HIKE, CEDAR))

    q.queue.start()

    q.settle(batch, "failed", "done")
    assert q.rows(batch)[0].ai_error is not None
    assert q.steps(batch) == [("brief", "failed"), *ONLY_THE_BRIEF_RAN]
    assert q.brief() == ""
    assert q.brief(CEDAR).strip()

    edit_listing(q.workspace.root, HIKE, brief="The seller's words.")
    calls = list(q.provider.calls)
    q.queue.retry(batch.id)

    q.settle(batch, "done", "done")
    assert q.brief() == "The seller's words."
    assert q.provider.calls == calls
    assert set(calls) == {"brief"}
    assert (q.proposals.load(HIKE), q.proposals.load(CEDAR)) == (None, None)


def test_a_brief_the_seller_wrote_before_the_row_s_turn_or_during_it_is_kept(q: Queue) -> None:
    """Drafting the first row's brief, the seller writes both listings' briefs."""
    theirs = {HIKE: "What is written on the design.", CEDAR: "Cedar trees in fog."}

    def write() -> None:
        for name, brief in theirs.items():
            edit_listing(q.workspace.root, name, brief=brief)

    q.provider.during["brief"] = write
    batch = q.confirm(*_designs(HIKE, CEDAR))

    q.queue.start()

    q.settle(batch, "done", "done")
    assert {name: q.brief(name) for name in theirs} == theirs
    assert q.provider.calls == ["brief"]


def test_brief_drafting_leaves_an_existing_proposal_intact(q: Queue) -> None:
    batch = q.confirm(*_designs(HIKE))
    previous = seed_proposal(q.workspace.root, HIKE)

    q.queue.start()

    q.settle(batch, "done")
    assert q.proposals.load(HIKE) == previous
    assert q.provider.calls == ["brief"]


def test_a_run_that_outlives_the_limit_becomes_a_failed_row(q: Queue) -> None:
    """A batch brief run captures the configured limits like any other run
    (ADR-0057), and its row reports the limit it ran out."""
    q.settings(
        "ai:\n  providers: [{name: codex}]\n  step_limit_minutes: 1\n  run_limit_minutes: 5\n"
    )
    q.provider.gate("brief")
    batch = q.confirm(*_designs(HIKE, CEDAR))
    q.queue.start()
    wait_for(q.provider.started["brief"].is_set)

    q.now = 5 * 60.0

    wait_for(lambda: q.states(batch)[0] == "failed")
    assert q.rows(batch)[0].ai_error == timeout_message(5)
    assert q.provider.remaining[0] == ("brief", 60.0)
    assert q.proposals.load(HIKE) is None


# ---------------------------------------------------- cancel and resume


def test_cancel_stops_the_running_row_and_leaves_the_queued_ones_stopped(q: Queue) -> None:
    gate = q.provider.gate("brief")
    batch = q.confirm(*_designs(HIKE, CEDAR, LAKE))
    q.queue.start()
    q.idle()

    q.queue.cancel(batch.id)

    q.settle(batch, "cancelled", "stopped", "stopped")
    q.idle()
    assert q.batch_runs() == []
    assert q.provider.cancelled == ["brief"]

    gate.set()
    q.queue.resume(batch.id)

    q.settle(batch, "done", "done", "done")
    for name in (HIKE, CEDAR, LAKE):
        assert q.brief(name).strip()
        assert q.proposals.load(name) is None


# ----------------------------------------------------------------- restart


def test_a_row_running_when_the_server_stops_reruns_after_a_restart(
    workspace_root: Path,
) -> None:
    """A run does not survive its server, so the row it left ``running``
    is queued again on the next start, and reruns to one listing with a
    saved brief (spec, *Scheduling*; ADR-0048)."""
    seed_prompts(workspace_root)
    workspace = Workspace.discover(root_override=workspace_root)
    a_listing_template(workspace)
    market = seeded_market()
    stopping = ChainProvider()
    stopping.gate("brief")

    def app(provider: ChainProvider) -> TestClient:
        return TestClient(
            create_app(
                workspace,
                seo_provider_factory=lambda _workspace, _ai: [provider],
                clients=FakeClients(etsy_market=market).factories(),
            )
        )

    with app(stopping) as client:
        staged = client.post(
            "/api/staging",
            data={"listing_template": LISTING_TEMPLATE},
            files=[("files", ("night-hike-club.png", png(1), "image/png"))],
        ).json()
        batch_id = client.post(f"/api/staging/{staged['id']}/confirm").json()["id"]
        wait_for(stopping.started["brief"].is_set)
    assert stopping.cancelled == ["brief"]
    stored = BatchStore(workspace).load(batch_id)
    assert stored is not None
    assert [row.ai for row in stored.rows] == ["running"]

    with app(ChainProvider()) as client:
        wait_for(lambda: client.get(f"/api/batches/{batch_id}").json()["rows"][0]["ai"] == "done")

    assert [n for n in workspace.listing_names() if n != "take-a-hike"] == ["night-hike-club"]
    assert [b.id for b in BatchStore(workspace).all()] == [batch_id]
    record = ProposalStore(workspace).load("night-hike-club")
    assert record is None
    assert workspace.load_listing("night-hike-club").brief.strip()


# -------------------------------------------------------- pausing for a backup


def test_while_paused_no_row_starts_and_resume_drafts_them_in_queue_order(q: Queue) -> None:
    """Workspace-backup spec, *Backup run* steps 2 and 4: the rows stay
    queued and report waiting for backup; resume starts them in order."""
    order: list[list[str]] = []
    q.provider.during["brief"] = lambda: order.append(q.batch_runs())
    q.gate.pause()
    batch = q.confirm(*_designs(HIKE, CEDAR))

    q.queue.start()
    q.idle()

    assert q.states(batch) == ["queued", "queued"]
    assert q.provider.calls == []
    assert [q.queue.waiting_for_backup(row) for row in q.rows(batch)] == [True, True]

    q.gate.resume()
    q.settle(batch, "done", "done")

    assert order == [[HIKE], [CEDAR]]
    assert not q.queue.waiting_for_backup(q.rows(batch)[0])


def test_a_failed_row_save_does_not_hold_the_backup_gate(
    q: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = q.confirm(*_designs(HIKE))

    def fail_save(_batch: Batch) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(q.batches, "save", fail_save)
        with pytest.raises(OSError, match="disk full"):
            q.queue.dispatch()

    assert q.gate.waiting_for is None
    assert q.registry.active() == []
    q.queue.dispatch()
    q.settle(batch, "done")


def test_a_backup_waits_for_the_row_in_flight_names_it_and_starts_no_other(q: Queue) -> None:
    held = Gate("the first row's brief")
    q.provider.during["brief"] = held.hold
    batch = q.confirm(*_designs(HIKE, CEDAR))
    q.queue.start()
    held.wait_entered()

    assert backup_waits_out(q.gate, held) == ["Batch AI for night-hike-club"]
    q.idle()

    assert q.states(batch) == ["done", "queued"]


def test_shutdown_during_a_pause_leaves_the_rows_queued_for_the_next_start(q: Queue) -> None:
    q.gate.pause()
    batch = q.confirm(*_designs(HIKE))
    q.queue.start()
    q.idle()

    q.gate.stop()
    q.queue.stop()

    assert q.states(batch) == ["queued"]
    assert q.provider.calls == []
