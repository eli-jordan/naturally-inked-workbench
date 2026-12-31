"""Seller sessions (technical design, *Threads and turns*): the run the design agent opens with
``naturally-inked-workbench design session`` when the seller asks for changes in the order's thread.
It takes writes under the shop's spend cap and no version cap until the app's next job, the buyer's
approval or an hour without a write closes it, with one timeline entry and its cost."""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.orders.agent_api import (
    AgentVersion,
    add_version,
    log,
    open_session,
)
from etsy_listings.core.application.orders.design_runs import DesignRuns, request_run
from etsy_listings.core.application.orders.design_sessions import (
    CLOSED_BY_APPROVAL,
    CLOSED_BY_JOB,
    CLOSED_IDLE,
)
from etsy_listings.core.config.custom_designs import CustomDesignsSettings
from etsy_listings.core.errors import ConflictError
from etsy_listings.core.orders import transitions
from etsy_listings.core.orders.events import Classification
from etsy_listings.core.orders.runs import RunRecord, load_run, run_dir
from etsy_listings.core.orders.transitions import TransitionRefusedError

from tests.support.custom_order import MODEL, RECEIPT, BoughtOrder, custom_shop
from tests.support.print_files import FakeUpscaler
from tests.support.t3 import (
    LINK,
    THREAD,
    DesignAgent,
    Turn,
    crops_the_photo,
    design_queue,
    key_design,
    turn_busy,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


@dataclass
class Session:
    """A seller session opened on an order whose photo passed its check, so the order has its
    thread and a generate run that works on. ``now`` is the queue's time."""

    order: BoughtOrder
    now: datetime = NOW

    def __post_init__(self) -> None:
        workspace = self.order.workspace

        def busy(_run: str) -> Turn:
            return turn_busy()

        jobs = {"photo-check": crops_the_photo(workspace, NOW), "generate": busy, "edit": busy}
        agent = DesignAgent(workspace, jobs, clock=lambda: self.now)
        self.queue: DesignRuns = design_queue(agent, clock=lambda: self.now)
        request_run(workspace, RECEIPT, job="photo-check", at=NOW)
        self.queue.tick()
        _until(lambda: any(r.job == "generate" and r.sent_at for r in self.order.runs))
        self.id = self.opened().id

    @property
    def record(self) -> RunRecord:
        return load_run(self.order.workspace, self.id)

    def opened(self) -> RunRecord:
        return open_session(self.order.workspace, str(RECEIPT), at=self.now)

    def add(self, run: str | None = None) -> None:
        said, design = AgentVersion(MODEL, "Ok"), key_design()
        workspace = self.order.workspace
        add_version(workspace, run or self.id, design, said, FakeUpscaler(), at=self.now)

    def spends(self, *costs: float) -> None:
        lines = [
            json.dumps({"id": f"e{n}", "state": "reserved", "model": MODEL, "cost": cost})
            for n, cost in enumerate(costs)
        ]
        ledger = run_dir(self.order.workspace, self.id) / "ledger.jsonl"
        ledger.write_bytes("".join(f"{line}\n" for line in lines).encode())

    def answered(self, classification: Classification) -> None:
        """The proof went to the buyer, who answered."""
        store, settings = self.order.store, CustomDesignsSettings()
        transitions.proof_sent(store, RECEIPT, at=NOW, settings=settings)
        transitions.reply_classified(
            store, RECEIPT, classification=classification, at=NOW, settings=settings
        )


def _until(happened: Callable[[], bool]) -> None:
    for _ in range(500):
        if happened():
            return
        threading.Event().wait(0.01)
    raise AssertionError("it never happened")


@pytest.fixture
def session(workspace_root: Path) -> Iterator[Session]:
    order = BoughtOrder(custom_shop(workspace_root))
    order.bought(NOW)
    session = Session(order)
    yield session
    with contextlib.suppress(TransitionRefusedError):
        transitions.cancelled(order.store, RECEIPT, at=NOW)
    session.queue.tick()
    assert session.queue.wait(timeout=10)


def test_a_session_opens_in_the_order_s_thread_with_no_version_cap(session: Session) -> None:
    record, order = session.record, session.order

    assert (record.job, record.state) == ("session", "interactive")
    assert (record.thread_id, record.link) == (THREAD, LINK)
    assert record.caps is not None
    assert (record.caps.max_versions, record.caps.max_spend) == (None, 0.6)
    brief = (run_dir(order.workspace, record.id) / "brief.txt").read_text(encoding="utf-8")
    assert f"Run: {record.id}" in brief
    session.add()
    assert (order.status, order.part.current_version) == ("awaiting_review", "v1")
    for _ in range(9):
        session.add()
    assert session.opened().id == record.id


def test_the_app_s_next_job_closes_the_session_with_its_cost(session: Session) -> None:
    order = session.order
    session.add()
    session.spends(0.03)
    session.answered("changes")

    request_run(order.workspace, RECEIPT, job="edit", at=NOW, notes="Bigger")
    session.queue.tick()

    def entries() -> list[tuple[object, ...]]:
        runs = [e for e in order.payloads("agent_run") if e["run"] == session.id]
        return [(e["job"], e["versions"], e["spend"]) for e in runs]

    # The entry lands after the run's own record, so the record alone is too early.
    _until(lambda: entries() != [])
    closed = session.record
    assert (closed.state, closed.summary, closed.spend) == ("finished", CLOSED_BY_JOB, 0.03)
    assert entries() == [("session", ["v1"], 0.03)]
    with pytest.raises(ConflictError, match="open a new one with `naturally-inked-workbench"):
        session.add()


def test_a_session_closes_an_hour_after_its_last_write(session: Session) -> None:
    wrote = NOW + timedelta(minutes=30)
    log(session.order.workspace, session.id, "Trying a red collar.", at=wrote)

    session.now = NOW + timedelta(minutes=89)
    session.queue.tick()
    assert session.record.state == "interactive"
    session.now = NOW + timedelta(minutes=90)
    session.queue.tick()

    assert session.record.summary == CLOSED_IDLE
    with pytest.raises(ConflictError, match="open a new one with `naturally-inked-workbench"):
        session.add()
    assert session.opened().id != session.id


def test_the_buyer_s_approval_closes_the_session(session: Session) -> None:
    session.add()
    session.answered("approval")

    session.queue.tick()

    assert session.record.summary == CLOSED_BY_APPROVAL
    with pytest.raises(ConflictError):
        session.opened()


def test_a_session_past_its_spend_cap_takes_no_writes(session: Session) -> None:
    session.spends(0.31, 0.31)

    with pytest.raises(ConflictError, match="budget: tell the seller, and open a"):
        session.add()

    fresh = session.opened()
    assert fresh.id != session.id, "the seller said carry on: a fresh session"
    assert (session.record.state, session.record.spend) == ("finished", 0.62)
    session.add(fresh.id)
