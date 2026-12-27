"""What the deploy pages show of one run, folded from its events as the worker appends them.

Each fold returns a new :class:`RunView` that shares every part it did not change, so the
delta a stream sends for one event is the parts that are no longer the same objects."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, computed_field

from etsy_listings.core.application.deploy.events import PlanView, RunPhase
from etsy_listings.core.application.deploy.run_overview import (
    ListingGroup,
    RunOverview,
    listing_group,
    listing_status,
    preview_keys,
    previews_waiting,
    run_overview,
)
from etsy_listings.core.engine.events import (
    EngineListingFailed,
    EngineListingPlanned,
    EnginePreviewRendered,
    EngineProgress,
    EngineRunEvent,
    EngineStageApplied,
    EngineStageApplying,
    EngineStageChecking,
    EngineStageFailed,
    EngineStagePlanned,
)
from etsy_listings.core.engine.run import StalePlanError, plan_fingerprint
from etsy_listings.core.wire import WIRE


@dataclass(frozen=True)
class PhaseChanged:
    phase: RunPhase


RunEvent = EngineRunEvent | PhaseChanged

PlanMode = Literal["replace", "review", "keep-reviewed"]
"""``review``: any plan run, where each fresh plan is also the reviewed plan.
``replace``: a listing apply, whose re-plan replaces the plan shown but keeps the review.
``keep-reviewed``: a reviewed apply, whose re-plan cannot overwrite what was reviewed."""

CHOSEN_AT_APPLY = frozenset({"etsy_activate"})
"""Stages an apply adds by the seller's choice, which its review was planned without
(``Stage.chosen_at_apply``)."""


class Applying(BaseModel):
    model_config = WIRE
    kind: Literal["applying"] = "applying"
    log: str | None = None
    started_at: datetime


class Applied(BaseModel):
    model_config = WIRE
    kind: Literal["applied"] = "applied"
    started_at: datetime
    finished_at: datetime


class Failed(BaseModel):
    model_config = WIRE
    kind: Literal["failed"] = "failed"
    message: str
    started_at: datetime
    finished_at: datetime


StageRuntime = Annotated[Applying | Applied | Failed, Field(discriminator="kind")]


class ListingRunView(BaseModel):
    model_config = WIRE

    reviewed_plan: PlanView | None = None
    plan: PlanView | None = None
    fingerprint: str | None = None
    plan_failure: str | None = None
    """Why the listing could not be planned, kept only while it has no plan to show."""
    failure_message: str | None = None
    stale: bool = False
    checking_stage: str | None = None
    stage_runtime: dict[str, StageRuntime] = Field(default_factory=dict)
    previews_rendered: tuple[str, ...] = ()
    """``template|colour`` of each scene a ``preview_rendered`` event named."""

    @computed_field  # type: ignore[prop-decorator]  # -- pydantic's documented computed_field form
    @property
    def group(self) -> ListingGroup:
        """Which list the review shows this listing under."""
        return listing_group(self)

    @computed_field  # type: ignore[prop-decorator]  # -- pydantic's documented computed_field form
    @property
    def status(self) -> str:
        """The listing's row status: its failure, its stage progress, or why nothing runs."""
        return listing_status(self)

    @computed_field  # type: ignore[prop-decorator]  # -- pydantic's documented computed_field form
    @property
    def previews_waiting(self) -> tuple[str, ...]:
        """``template|colour`` of each scene the shown plan re-renders with no preview yet."""
        return previews_waiting(self)


class RunView(BaseModel):
    model_config = WIRE

    version: int = 0
    """The id of the last event folded in: the ``Last-Event-ID`` to stream on from."""
    phase: RunPhase = "queued"
    apply_started: bool = False
    phase_times: dict[str, datetime] = Field(default_factory=dict)
    generated_at: datetime | None = None
    result_at: datetime | None = None
    reviewed_listing_order: tuple[str, ...] = ()
    """The order listings were first reviewed in, which a JSON object's keys do not keep
    in JavaScript for integer-like names."""
    listings: dict[str, ListingRunView] = Field(default_factory=dict)
    current_listing: str | None = None
    current_stage: str | None = None
    overview: RunOverview = Field(default_factory=RunOverview)
    """What the page reads off the rest of the view, refolded with every event."""


class RunDelta(BaseModel):
    """What one event changed: the run's changed fields, and each touched listing's
    changed fields, to merge over the view the page already holds."""

    type: Literal["delta"] = "delta"
    id: int
    run: dict[str, Any]
    listings: dict[str, dict[str, Any]]


def _with_chosen_at_apply(reviewed: PlanView | None, fresh: PlanView) -> PlanView | None:
    if reviewed is None:
        return None
    present = {stage.stage for stage in reviewed.stage_plans}
    added = tuple(
        stage
        for stage in fresh.stage_plans
        if stage.stage in CHOSEN_AT_APPLY and stage.stage not in present
    )
    if not added:
        return reviewed
    return reviewed.model_copy(update={"stage_plans": (*reviewed.stage_plans, *added)})


def _started(current: Applying | Applied | Failed | None, finished: datetime) -> datetime:
    return current.started_at if isinstance(current, Applying) else finished


def _with_runtime(
    view: ListingRunView, stage: str, runtime: Applying | Applied | Failed
) -> ListingRunView:
    return view.model_copy(update={"stage_runtime": {**view.stage_runtime, stage: runtime}})


def _checking(view: ListingRunView, event: EngineStageChecking) -> ListingRunView:
    return view.model_copy(update={"checking_stage": event.stage})


def _stage_planned(view: ListingRunView, event: EngineStagePlanned) -> ListingRunView:
    if view.checking_stage != event.stage_plan.stage:
        return view
    return view.model_copy(update={"checking_stage": None})


def _listing_planned(
    view: ListingRunView, event: EngineListingPlanned, mode: PlanMode
) -> ListingRunView:
    fresh = PlanView.model_validate(event.plan)
    if mode == "keep-reviewed":
        plan = _with_chosen_at_apply(view.plan, fresh)
        return view.model_copy(update={"plan": plan, "plan_failure": None, "checking_stage": None})
    return view.model_copy(
        update={
            "reviewed_plan": fresh if mode == "review" else view.reviewed_plan,
            "plan": fresh,
            "fingerprint": plan_fingerprint(event.plan),
            "plan_failure": None,
            "checking_stage": None,
            "stale": False,
        }
    )


def _applying(view: ListingRunView, event: EngineStageApplying, at: datetime) -> ListingRunView:
    return _with_runtime(view, event.stage, Applying(started_at=at))


def _progress(view: ListingRunView, event: EngineProgress) -> ListingRunView:
    current = view.stage_runtime.get(event.stage)
    if not isinstance(current, Applying):
        return view
    return _with_runtime(view, event.stage, current.model_copy(update={"log": event.message}))


def _applied(view: ListingRunView, event: EngineStageApplied, at: datetime) -> ListingRunView:
    started = _started(view.stage_runtime.get(event.stage), at)
    return _with_runtime(view, event.stage, Applied(started_at=started, finished_at=at))


def _stage_failed(view: ListingRunView, event: EngineStageFailed, at: datetime) -> ListingRunView:
    started = _started(view.stage_runtime.get(event.stage), at)
    failed = Failed(message=event.message, started_at=started, finished_at=at)
    return _with_runtime(view, event.stage, failed)


def _listing_failed(view: ListingRunView, event: EngineListingFailed) -> ListingRunView:
    message = str(event.error)
    update: dict[str, Any] = {
        "failure_message": message,
        "plan_failure": message if view.plan is None else view.plan_failure,
    }
    if isinstance(event.error, StalePlanError):
        stale = PlanView.model_validate(event.error.planned.plan)
        update |= {"plan": stale, "stale": True, "fingerprint": None}
        update["checking_stage"] = None
    return view.model_copy(update=update)


def _preview(view: ListingRunView, event: EnginePreviewRendered) -> ListingRunView:
    keys = [key for key in preview_keys(view, event) if key not in view.previews_rendered]
    if not keys:
        return view
    return view.model_copy(update={"previews_rendered": (*view.previews_rendered, *keys)})


_LISTING_FOLDS: dict[type[RunEvent], Callable[[ListingRunView, Any], ListingRunView]] = {
    EngineStageChecking: _checking,
    EngineStagePlanned: _stage_planned,
    EngineProgress: _progress,
    EngineListingFailed: _listing_failed,
    EnginePreviewRendered: _preview,
}
_TIMED_FOLDS: dict[type[RunEvent], Callable[[ListingRunView, Any, datetime], ListingRunView]] = {
    EngineStageApplying: _applying,
    EngineStageApplied: _applied,
    EngineStageFailed: _stage_failed,
}


def _folded(
    view: ListingRunView, event: EngineRunEvent, at: datetime, mode: PlanMode
) -> ListingRunView:
    if isinstance(event, EngineListingPlanned):
        return _listing_planned(view, event, mode)
    if type(event) in _TIMED_FOLDS:
        return _TIMED_FOLDS[type(event)](view, event, at)
    return _LISTING_FOLDS[type(event)](view, event)


_RESULT_PHASES = frozenset({"applied", "failed", "stale", "cancelled"})
_STAGE_EVENTS = (
    EngineStageChecking
    | EngineStageApplying
    | EngineProgress
    | EngineStageApplied
    | EngineStageFailed
)


def _with_phase(view: RunView, event: PhaseChanged, at: datetime) -> dict[str, Any]:
    update: dict[str, Any] = {
        "phase": event.phase,
        "phase_times": {**view.phase_times, event.phase: at},
    }
    if event.phase in {"planned", "ready"} and view.generated_at is None:
        update["generated_at"] = at
    if event.phase in _RESULT_PHASES:
        update["result_at"] = at
    return update


def _where(
    view: RunView, event: RunEvent, current: ListingRunView, mode: PlanMode
) -> dict[str, Any]:
    """The run-level fields a listing's event moves: where the run is, and review order."""
    if isinstance(event, _STAGE_EVENTS):
        return {"current_listing": event.listing, "current_stage": event.stage}
    if isinstance(event, EngineListingFailed):
        return {"current_listing": event.listing}
    if (
        isinstance(event, EngineListingPlanned)
        and mode == "review"
        and current.reviewed_plan is None
    ):
        return {"reviewed_listing_order": (*view.reviewed_listing_order, event.listing)}
    return {}


def _event_update(view: RunView, event: RunEvent, at: datetime, mode: PlanMode) -> dict[str, Any]:
    if isinstance(event, PhaseChanged):
        return _with_phase(view, event, at)
    listing = view.listings.get(event.listing)
    current = listing or ListingRunView()
    folded = _folded(current, event, at, mode)
    update = _where(view, event, current, mode)
    if folded is not listing:
        update["listings"] = {**view.listings, event.listing: folded}
    return update


def fold(view: RunView, event: RunEvent, version: int, at: datetime, mode: PlanMode) -> RunView:
    """``view`` with ``event`` folded in. Any event naming a listing gives it an entry.
    The overview stays the same object while what it reads is unchanged."""
    folded = view.model_copy(update={"version": version} | _event_update(view, event, at, mode))
    overview = run_overview(folded)
    if overview == view.overview:
        return folded
    return folded.model_copy(update={"overview": overview})


def _changed(
    old: BaseModel | None, new: BaseModel, skip: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """``new``'s fields that are not ``old``'s objects, with every computed field."""
    fields = {
        name: getattr(new, name)
        for name in type(new).model_fields
        if name not in skip and (old is None or getattr(new, name) is not getattr(old, name))
    }
    return fields | {name: getattr(new, name) for name in type(new).model_computed_fields}


def delta(old: RunView | None, new: RunView) -> RunDelta:
    """``new`` against ``old`` by identity: :func:`fold` keeps every part it leaves alone.
    With no ``old`` it is the whole view, for a stream read from the start."""
    before = old.listings if old is not None else {}
    listings = {
        name: _changed(before.get(name), view)
        for name, view in new.listings.items()
        if view is not before.get(name)
    }
    return RunDelta(
        id=new.version, run=_changed(old, new, frozenset({"listings"})), listings=listings
    )
