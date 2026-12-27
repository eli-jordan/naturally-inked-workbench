"""One deploy run: what was asked, and the view its page shows, folded from what the engine
reports. Its log is the view's deltas, so a stream replays from any of them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, get_args

from pydantic import BaseModel, Field

from etsy_listings.core.application.deploy.events import (
    TERMINAL_PHASES,
    ApplyRunPhase,
    PlanRunPhase,
    RunPhase,
)
from etsy_listings.core.application.deploy.run_view import (
    PhaseChanged,
    PlanMode,
    RunDelta,
    RunEvent,
    RunView,
    delta,
    fold,
)
from etsy_listings.core.application.event_log import EventLog

_PHASES = {"plan": get_args(PlanRunPhase), "apply": get_args(ApplyRunPhase)}


class _RunRequest(BaseModel, extra="forbid", frozen=True, use_attribute_docstrings=True):
    publish: bool = False
    """Publish new and still-draft listings on Etsy rather than leave drafts.
    Off unless asked; an apply must repeat what its reviewed plan chose."""


class ListingPlanRequest(_RunRequest):
    kind: Literal["plan"]
    scope: Literal["listings"]
    listings: tuple[str, ...] = Field(min_length=1)


class WorkspacePlanRequest(_RunRequest):
    kind: Literal["plan"]
    scope: Literal["workspace"]


class BatchPlanRequest(_RunRequest):
    """Plan the reviewed rows of one listing batch that have changes to
    deploy; the server resolves which."""

    kind: Literal["plan"]
    scope: Literal["batch"]
    batch_id: str


class ListingApplyRequest(_RunRequest):
    kind: Literal["apply"]
    scope: Literal["listings"]
    listings: tuple[str, ...] = Field(min_length=1)
    expect: Mapping[str, str]


class _ReviewedApplyRequest(_RunRequest):
    """An apply that must repeat a reviewed plan of its own scope."""

    kind: Literal["apply"]
    listings: tuple[str, ...]
    expect: Mapping[str, str]
    reviewed_run_id: str


class WorkspaceApplyRequest(_ReviewedApplyRequest):
    scope: Literal["workspace"]


class BatchApplyRequest(_ReviewedApplyRequest):
    scope: Literal["batch"]
    batch_id: str


PlanRequest = ListingPlanRequest | WorkspacePlanRequest | BatchPlanRequest
RunRequest = PlanRequest | ListingApplyRequest | WorkspaceApplyRequest | BatchApplyRequest


@dataclass(eq=False)
class Run(EventLog[RunDelta]):
    id: str
    request: RunRequest
    listings: tuple[str, ...]
    seed: RunView = field(default_factory=RunView, repr=False)
    """What the page already showed when this run started: a reviewed apply's review, or
    the plan a listing apply repeats, which stays on screen until the apply re-plans."""
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    seen: bool = False
    cancel_requested: bool = False
    view: RunView = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.kind, self.scope, self.publish = (
            self.request.kind,
            self.request.scope,
            self.request.publish,
        )
        self.batch_id: str | None = getattr(self.request, "batch_id", None)
        self.reviewed_run_id: str | None = getattr(self.request, "reviewed_run_id", None)
        seed = self.seed.model_copy(update={"apply_started": self.kind == "apply"})
        self.view = fold(seed, PhaseChanged("queued"), 1, self.created_at, self.plan_mode)
        self.events.append(delta(None, self.view))

    @property
    def plan_mode(self) -> PlanMode:
        if self.kind == "plan":
            return "review"
        return "replace" if self.scope == "listings" else "keep-reviewed"

    @property
    def phase(self) -> RunPhase:
        return self.view.phase

    @property
    def finished(self) -> bool:
        return self.phase in TERMINAL_PHASES

    def record(self, event: RunEvent, at: datetime | None = None) -> None:
        with self.condition:
            before = self.view
            now = at or datetime.now(UTC)
            self.view = fold(before, event, before.version + 1, now, self.plan_mode)
            self._append_locked(lambda _: delta(before, self.view))

    def enter(self, phase: RunPhase) -> None:
        if phase not in _PHASES[self.kind]:
            raise TypeError(f"{self.kind} runs have no {phase} phase")
        self.record(PhaseChanged(phase))

    def abandon(self) -> None:
        if not self.finished:
            self.enter("cancelled" if self.kind == "plan" else "failed")
