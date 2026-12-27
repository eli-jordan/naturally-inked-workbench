"""Every deploy run this process remembers (ADR-0041), and the one worker that runs them in
the order they were asked for."""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass

from etsy_listings.core import telemetry
from etsy_listings.core.application.ai.coordinator import AiCoordinator
from etsy_listings.core.application.dependencies import ContextFactory
from etsy_listings.core.application.deploy.events import RunScope
from etsy_listings.core.application.deploy.run import (
    BatchApplyRequest,
    ListingApplyRequest,
    Run,
    RunRequest,
    WorkspaceApplyRequest,
)
from etsy_listings.core.application.deploy.run_view import ListingRunView, RunView
from etsy_listings.core.application.job_gate import JobGate
from etsy_listings.core.application.refusals import ReviewedPlanRefusedError
from etsy_listings.core.engine.context import RunContext
from etsy_listings.core.engine.events import EngineListingFailed, RunHooks
from etsy_listings.core.engine.plan import PlannedRun
from etsy_listings.core.engine.preview import needs_preview
from etsy_listings.core.engine.run import (
    StalePlanError,
    apply_listings,
    plan_listings,
    preview_listing,
)
from etsy_listings.core.engine.stage import AnyStage
from etsy_listings.core.engine.stages import STAGES, publishing_pipeline
from etsy_listings.core.errors import INTERNAL_ERROR_MESSAGE, UserFacingError
from etsy_listings.core.workspace.workspace import Workspace

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Conflict:
    active_run: str


class Deployments:
    def __init__(
        self,
        workspace: Workspace,
        context_factory: ContextFactory,
        *,
        ai: AiCoordinator | None = None,
        stages: Sequence[AnyStage] = STAGES,
        gate: JobGate | None = None,
    ) -> None:
        self._workspace, self._context_factory, self._ai = workspace, context_factory, ai
        self._stages = list(stages)
        self._gate = gate if gate is not None else JobGate()
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._worker: ThreadPoolExecutor | None = None

    def start(self) -> None:
        with self._lock:
            self._worker = ThreadPoolExecutor(1, thread_name_prefix="etsy-listings-runs")
            for run in self._runs.values():
                self._put_in_line(self._worker, run)

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            worker, self._worker = self._worker, None
        if worker is not None:
            worker.shutdown(cancel_futures=True)

    def submit(self, request: RunRequest, listings: Sequence[str]) -> Run | Conflict:
        with self._lock:
            seed = self._seed(request)
            for active in self._runs.values():
                if not active.finished and (
                    "workspace" in (active.scope, request.scope)
                    or not set(listings).isdisjoint(active.listings)
                ):
                    return Conflict(active_run=active.id)
            run = Run(uuid.uuid4().hex, request, tuple(listings), seed)
            self._runs[run.id] = run
            if self._worker is not None:
                self._put_in_line(self._worker, run)
            return run

    def cancel(self, run: Run) -> bool:
        """A running plan stops at its next boundary, in the worker."""
        if run.kind == "apply" or run.finished:
            return False
        run.cancel_requested = True
        if run.phase == "queued":
            run.enter("cancelled")
        return True

    def get(self, run_id: str) -> Run | None:
        return self._runs.get(run_id)

    def busy(self) -> bool:
        return any(not run.finished for run in self.runs())

    def waiting_for_backup(self, run: Run) -> bool:
        return self._gate.holds(queued=run.phase == "queued")

    def runs(
        self,
        *,
        listing: str | None = None,
        scope: RunScope | None = None,
        batch: str | None = None,
    ) -> list[Run]:
        """The current run of the workspace, of ``batch`` or of ``listing``; otherwise every
        run remembered."""
        runs = [run for run in list(self._runs.values()) if scope in (None, run.scope)]
        if scope == "workspace":
            return runs[-1:]
        if scope == "batch" and batch is not None:
            return [run for run in runs if run.batch_id == batch][-1:]
        if scope is None and listing is not None:
            return [r for r in runs if r.scope == "listings" and listing in r.listings][-1:]
        return runs

    def _seed(self, request: RunRequest) -> RunView:
        if isinstance(request, WorkspaceApplyRequest | BatchApplyRequest):
            return _reviewed(self._runs.get(request.reviewed_run_id), request).view
        if not isinstance(request, ListingApplyRequest):
            return RunView()
        shown: dict[str, ListingRunView] = {}
        for name in request.listings:
            for run in self.runs(listing=name):
                if name in run.view.listings:
                    keep = {"reviewed_plan", "plan", "fingerprint"}
                    planned = run.view.listings[name]
                    shown[name] = ListingRunView(**{k: getattr(planned, k) for k in keep})
        return RunView(reviewed_listing_order=tuple(shown), listings=shown)

    def _put_in_line(self, worker: ThreadPoolExecutor, run: Run) -> None:
        """A stop abandons the runs still in line; the one the worker has ends itself."""
        turn = worker.submit(self._admitted, run)
        turn.add_done_callback(lambda ended: run.abandon() if ended.cancelled() else None)

    def _admitted(self, run: Run) -> None:
        if run.finished:
            return
        ticket = self._gate.wait_admit(_backup_wait_label(run))
        if ticket is None:
            run.abandon()
            return
        with ticket:
            # A plan cancelled while it was held has already ended.
            if not run.finished:
                with telemetry.span("run", f"{run.kind} {run.scope}", run=run.id):
                    self._execute(run)

    def _execute(self, run: Run) -> None:
        yielding = nullcontext() if self._ai is None else self._ai.yield_to_deploy(run.listings)
        try:
            with yielding:
                hooks = RunHooks(run.record, lambda: run.cancel_requested or self._stop.is_set())
                if run.kind == "plan":
                    self._plan(run, hooks)
                else:
                    self._apply(run, hooks)
        except Exception:
            # The page gets a generic message, never the exception text,
            # which may hold internal paths or a client library's error.
            logger.exception("run %s (%s) ended with an unhandled error", run.id, run.kind)
            listing = run.listings[0] if run.listings else ""
            run.record(EngineListingFailed(listing, UserFacingError(INTERNAL_ERROR_MESSAGE)))
            run.enter("failed")

    def _plan(self, run: Run, hooks: RunHooks) -> None:
        run.enter("planning")
        ctx = self._context_factory(self._workspace.snapshot(), None).with_run_caches()
        stages = publishing_pipeline(self._stages, publish=run.publish)
        report = plan_listings(ctx, run.listings, stages, hooks=hooks)
        if not hooks.should_stop():
            run.enter("planned")
            planned = [o.planned for o in report.outcomes if o.planned and needs_preview(o.planned)]
            if planned:
                run.enter("previewing")
                _preview(ctx, planned, stages, hooks)
        run.enter("cancelled" if hooks.should_stop() else "ready")

    def _apply(self, run: Run, hooks: RunHooks) -> None:
        run.enter("applying")
        ctx = self._context_factory(self._workspace.snapshot(), None)
        stages = publishing_pipeline(self._stages, publish=run.publish)
        expect = getattr(run.request, "expect", None)
        report = apply_listings(ctx, run.listings, stages, expect=expect, hooks=hooks)
        errors = [outcome.error for outcome in report.failures]
        stale = all(isinstance(error, StalePlanError) for error in errors)
        run.enter("applied" if not errors else "stale" if stale else "failed")


def _preview(
    ctx: RunContext, planned: list[PlannedRun], stages: list[AnyStage], hooks: RunHooks
) -> None:
    previewed: list[str] = []
    for each in planned:
        if hooks.should_stop():
            return
        preview_listing(ctx, each, hooks.on_event, should_stop=hooks.should_stop)
        previewed.append(each.plan.listing)
    # Plan again over the previews (architecture, *The calibrator*).
    if not hooks.should_stop():
        plan_listings(ctx, previewed, stages, hooks=hooks)


def _reviewed(reviewed: Run | None, request: WorkspaceApplyRequest | BatchApplyRequest) -> Run:
    """The ready plan of its own scope that ``request`` repeats exactly."""
    scope = request.scope
    batch = request.batch_id if isinstance(request, BatchApplyRequest) else None
    if (
        reviewed is None
        or (reviewed.kind, reviewed.scope) != ("plan", scope)
        or reviewed.batch_id != batch
    ):
        raise ReviewedPlanRefusedError(f"reviewed_run_id is not a {scope} plan")
    if reviewed.phase != "ready":
        raise ReviewedPlanRefusedError(f"reviewed {scope} plan is not ready")
    order = reviewed.view.reviewed_listing_order
    differs = "apply {} must exactly match the reviewed {} plan"
    if request.listings != order:
        raise ReviewedPlanRefusedError(differs.format("listings", scope))
    if request.expect != {name: reviewed.view.listings[name].fingerprint for name in order}:
        raise ReviewedPlanRefusedError(differs.format("fingerprints", scope))
    return reviewed


def _backup_wait_label(run: Run) -> str:
    if run.scope == "workspace":
        return f"Workspace {run.kind}"
    what = "Batch" if run.scope == "batch" else "Deploy"
    return f"{what} {run.kind} for {', '.join(run.listings)}"
