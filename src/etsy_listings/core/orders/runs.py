"""Design runs on disk, an order's and a listing's samples' alike: one ``run.json`` per
run folder, and the owner's one T3 thread in ``thread.json`` beside them (technical
design, *Orders › Where they live*, *Threads and turns*).

An order's run is ``.state/orders/<receipt>/runs/<receipt>-<n>/``; a samples run is
``listings/<name>/samples/runs/samples-<name>-<n>/``. ``run.json`` is the run's state,
which the queue is rebuilt from at start, and the caps the server enforces; the folder
also holds the brief the agent was given and ``budget.json``, the skill's copy of the
budget. Every write is under the owner's lock (the order's, or the listing's), so the UI
server stays the only writer (ADR-0065).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, JsonValue, ValidationError

from etsy_listings.core.errors import MissingError
from etsy_listings.core.orders.events import EventBody
from etsy_listings.core.orders.model import new_event
from etsy_listings.core.orders.store import OrderStore
from etsy_listings.core.workspace import layout, locks
from etsy_listings.core.workspace.atomic import read_bytes_retrying, read_model, write_model
from etsy_listings.core.workspace.workspace import Workspace

RunJob = Literal["photo-check", "generate", "edit", "classify", "samples", "print-file", "session"]
"""``samples`` runs belong to a listing, not an order (``application/orders/samples.py``).
``print-file`` fixes a blocked order's print file. ``session`` is a seller session on an
order; a listing's is a ``samples`` run in the ``interactive`` state."""
RunState = Literal[
    "queued",
    "running",
    "finished",
    "asking",
    "failed",
    "timed_out",
    "blocked",
    "cancelled",
    "interactive",
]
"""``interactive``: a seller session the agent opened in the owner's thread with ``design
session`` (before 2026-12-04, one the seller opened from the order page). The queue never
sends it; it takes writes until it closes (``application/orders/design_sessions.py``)."""
ACTIVE: Final[frozenset[RunState]] = frozenset({"queued", "running", "asking"})
"""An order with a run in one of these has its design work in hand; ``asking`` waits on the
seller in the run's T3 thread."""

RUN_FILE: Final = "run.json"
THREAD_FILE: Final = "thread.json"
"""The owner's T3 thread, in its runs folder."""
BRIEF_FILE: Final = "brief.txt"
BUDGET_FILE: Final = "budget.json"
"""What the skill's helpers read. The agent can write it, so the server reads its caps from
``run.json`` instead."""
LEDGER_FILE: Final = "ledger.jsonl"
"""The skill's helpers count generations and spend here (*Providers and budgets*)."""
SAMPLES_PREFIX: Final = "samples-"
SAMPLES_RUNS_DIR: Final = "runs"


class RunLogLine(BaseModel, extra="forbid", frozen=True):
    """A line ``naturally-inked-workbench design log`` added to the run's timeline step."""

    at: datetime
    text: str


class RunCaps(BaseModel, extra="forbid", frozen=True):
    """The run's budget as the server holds it: ``add-version`` refuses past
    ``max_versions`` or a model outside ``allowed_models``, and a retried run takes the
    rest."""

    max_generations: int
    max_spend: float
    max_versions: int | None
    """``None`` for a seller session, which has no version cap."""
    allowed_models: list[str]

    @classmethod
    def of(cls, budget: Mapping[str, object]) -> RunCaps:
        """The caps out of a ``budget.json`` the run is queued with."""
        return cls.model_validate({key: budget[key] for key in cls.model_fields})


class RunRecord(BaseModel, extra="forbid", frozen=True):
    id: str
    """``<receipt>-<n>`` for an order's run, ``samples-<listing>-<n>`` for a listing's."""
    job: RunJob
    receipt: int | None = None
    listing: str | None = None
    """A samples run's listing; an order's run has its ``receipt`` instead."""
    notes: str = ""
    """What the seller typed when they asked for the run."""
    state: RunState = "queued"
    queued_at: datetime
    started_at: datetime | None = None
    ended_at: datetime | None = None
    """When the run ended, or stopped to ask (``asking``)."""
    thread_id: str | None = None
    """The thread the run's turn went into: its owner's (a run from before 2026-12-04 had
    a thread of its own)."""
    link: str | None = None
    sent_at: datetime | None = None
    """When the app sent the run's turn into the thread; a restart watches a sent run
    again rather than sending it twice."""
    context_read_at: datetime | None = None
    """When the agent last read ``design context``: a sample saved after it refuses the
    run's proof, which would show its old inputs."""
    written_at: datetime | None = None
    """The run's last write; a seller session closes an hour after it."""
    versions: list[str] = []
    """Versions ``add-version`` saved during the run: the app trusts these, not the output. A
    samples run's are ``<sample>/<proof>``."""
    log: list[RunLogLine] = []
    photo_problem: str | None = None
    """photo-check only: the sentence ``design photo-crop`` saved, which the run ends on."""
    crop_saved: bool = False
    """photo-check only: ``design photo-crop`` saved a crop of the buyer's photo."""
    messages: list[str] = []
    """classify only: the Etsy message ids of the buyer messages the run reads."""
    resumed_at: datetime | None = None
    """When a run that stopped to ask first wrote again: the seller answered in the thread
    and the agent carried on."""
    summary: str | None = None
    """What ``design finish`` said; while ``asking``, the question."""
    spend: float | None = None
    error: str | None = None
    caps: RunCaps

    @property
    def number(self) -> int:
        return int(self.id.rpartition("-")[2])

    @property
    def order_receipt(self) -> int:
        if self.receipt is None:
            raise MissingError(f"no design run {self.id!r}")
        return self.receipt


@dataclass(frozen=True)
class Owner:
    """Whose one T3 thread a design run is a turn in: an order's, or a listing's samples'
    (``receipt`` is ``None``)."""

    workspace: Workspace
    receipt: int | None = None
    listing: str = ""

    @classmethod
    def of(cls, workspace: Workspace, run_id: str) -> Owner:
        key, _, number = run_id.rpartition("-")
        listing = key.removeprefix(SAMPLES_PREFIX)
        if number.isdigit() and key.isdigit():
            return cls(workspace, int(key))
        if number.isdigit() and listing and listing != key:
            return cls(workspace, listing=listing)
        raise MissingError(f"no design run {run_id!r}")

    @property
    def key(self) -> str:
        return f"{SAMPLES_PREFIX}{self.listing}" if self.receipt is None else str(self.receipt)

    @property
    def title(self) -> str:
        """The thread's title in T3 Code."""
        samples = self.receipt is None
        return f"Samples: {self.listing}" if samples else f"Custom order {self.receipt}"

    @property
    def folder(self) -> Path:
        if self.receipt is None:
            return self.workspace.listing_samples_dir(self.listing) / SAMPLES_RUNS_DIR
        return self.workspace.order_dir(self.receipt) / layout.ORDER_RUNS_DIR

    def lock(self) -> AbstractContextManager[object]:
        if self.receipt is None:
            return locks.hold(self.workspace, "listing", self.listing)
        return OrderStore(self.workspace).lock(self.receipt)

    def runs(self) -> list[RunRecord]:
        """Oldest first, without a folder whose ``run.json`` doesn't read. A run whose id names
        another owner, left by a rename or a copied folder, is not this one's."""
        found = (read_model(p, RunRecord, None) for p in self.folder.glob(f"*/{RUN_FILE}"))
        mine = re.compile(rf"{re.escape(self.key)}-\d+")
        return sorted((r for r in found if r and mine.fullmatch(r.id)), key=lambda r: r.number)

    def next_id(self) -> str:
        """From the folders, not the readable records: a torn ``run.json`` still owns its id."""
        tails = [p.name.removeprefix(f"{self.key}-") for p in self.folder.glob(f"{self.key}-*")]
        return f"{self.key}-{max((int(n) for n in tails if n.isdigit()), default=0) + 1}"

    def thread(self) -> AgentThread | None:
        """The one the owner's page links to; ``None`` before its first job."""
        return read_model(self.folder / THREAD_FILE, AgentThread, None)

    def save_thread(self, thread: AgentThread) -> None:
        with self.lock():
            self.folder.mkdir(parents=True, exist_ok=True)
            write_model(self.folder / THREAD_FILE, thread)

    def tell(self, body: EventBody, at: datetime) -> None:
        """On the order's timeline, whose open pages reload; the samples panel polls."""
        if self.receipt is not None:
            OrderStore(self.workspace).append(self.receipt, new_event(body, at))


def run_dir(workspace: Workspace, run_id: str) -> Path:
    return Owner.of(workspace, run_id).folder / run_id


def save_run(workspace: Workspace, record: RunRecord) -> None:
    with Owner.of(workspace, record.id).lock():
        write_model(run_dir(workspace, record.id) / RUN_FILE, record)


def load_run(workspace: Workspace, run_id: str) -> RunRecord:
    try:
        return RunRecord.model_validate_json(
            read_bytes_retrying(run_dir(workspace, run_id) / RUN_FILE)
        )
    except (OSError, ValidationError) as exc:
        raise MissingError(f"no design run {run_id!r}") from exc


def update_run(
    workspace: Workspace, run_id: str, change: Callable[[RunRecord], RunRecord]
) -> RunRecord:
    """Read, change and write ``run.json`` under the owner's lock, so a write the agent made
    meanwhile (a version, a log line) is never lost."""
    with Owner.of(workspace, run_id).lock():
        changed = change(load_run(workspace, run_id))
        save_run(workspace, changed)
        return changed


def order_runs(workspace: Workspace, receipt: int) -> list[RunRecord]:
    return Owner(workspace, receipt).runs()


def samples_owners(workspace: Workspace) -> list[Owner]:
    """The listings with samples runs, for the design-run queue."""
    owners = (Owner(workspace, listing=name) for name in workspace.listing_directory_names())
    return [owner for owner in owners if owner.folder.is_dir()]


class AgentThread(BaseModel, extra="forbid", frozen=True):
    """The owner's one T3 thread, which every design run of its is sent into."""

    thread_id: str
    link: str | None = None
    started_at: datetime | None = None


def ledger_spend(workspace: Workspace, run_id: str) -> float:
    """US dollars the run's ``ledger.jsonl`` holds: what the skill's helper reserved, less
    what it refunded, as its ``spend`` command counts it."""
    entries = _ledger_entries(run_dir(workspace, run_id) / LEDGER_FILE)
    failed = {e.get("id") for e in entries if e.get("state") == "failed"}
    kept = [e for e in entries if e.get("state") == "reserved" and e.get("id") not in failed]
    return round(sum(_cost(e.get("cost")) for e in kept), 2)


def _ledger_entries(path: Path) -> list[dict[str, object]]:
    try:
        lines = read_bytes_retrying(path).splitlines()
    except OSError:
        return []
    entries = [_entry(line) for line in lines]
    return [e for e in entries if e is not None]


def _entry(line: bytes) -> dict[str, object] | None:
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    return entry if isinstance(entry, dict) else None


def _cost(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def output_text(output: JsonValue, key: str) -> str | None:
    """The text a run's end (what ``design finish`` said) gives under ``key``, or ``None``
    when it gives none or only whitespace."""
    value = output.get(key) if isinstance(output, dict) else None
    return value if isinstance(value, str) and value.strip() else None
