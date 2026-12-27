"""The runs resource: each write is a call into
:class:`~etsy_listings.core.application.deploy.deployments.Deployments`, and this
module only adds the listings a request leaves to the server and turns answers into HTTP."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from etsy_listings.core.application import batch_workflow
from etsy_listings.core.application.deploy.deployments import Conflict, Deployments
from etsy_listings.core.application.deploy.events import RunScope
from etsy_listings.core.application.deploy.run import (
    BatchPlanRequest,
    Run,
    RunRequest,
    WorkspacePlanRequest,
)
from etsy_listings.server.api import app_state
from etsy_listings.server.api.refusal_status import run_conflict
from etsy_listings.server.api.schemas import (
    ApplyRunDetail,
    ApplyRunSummary,
    PlanRunDetail,
    PlanRunSummary,
    RunDetail,
    RunSummary,
    from_object,
)
from etsy_listings.server.api.sse import event_stream

router = APIRouter(prefix="/api/runs", tags=["runs"])

"""How long one SSE poll blocks the executor thread pool before yielding
control back to the event loop -- short enough that a client disconnecting,
or the surrounding server shutting down, is noticed promptly; long enough that
an idle stream is not a busy loop."""


def _deployments(request: Request) -> Deployments:
    return app_state.services(request).deployments


@dataclass(frozen=True)
class Target:
    deployments: Deployments
    run: Run


def target(request: Request, run_id: str) -> Target:
    deployments = _deployments(request)
    run = deployments.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"no run {run_id!r}")
    return Target(deployments=deployments, run=run)


def _summary(run: Run, deployments: Deployments) -> RunSummary:
    waiting = deployments.waiting_for_backup(run)
    if run.kind == "plan":
        return from_object(PlanRunSummary, run, waiting_for_backup=waiting)
    return from_object(ApplyRunSummary, run, waiting_for_backup=waiting)


def _detail(run: Run, deployments: Deployments) -> RunDetail:
    waiting = deployments.waiting_for_backup(run)
    if run.kind == "plan":
        return from_object(PlanRunDetail, run, waiting_for_backup=waiting)
    return from_object(ApplyRunDetail, run, waiting_for_backup=waiting)


@router.post("", status_code=202, response_model=RunSummary)
def create_run(request: Request, body: RunRequest) -> RunSummary | JSONResponse:
    """Queue a plan or apply run."""
    deployments = _deployments(request)
    result = deployments.submit(body, _listings(request, body))
    if isinstance(result, Conflict):
        return run_conflict(result.active_run, "A deploy is already running for these listings.")
    return _summary(result, deployments)


def _listings(request: Request, body: RunRequest) -> Sequence[str]:
    services = app_state.services(request)
    match body:
        case WorkspacePlanRequest():
            return services.workspace.listing_names()
        case BatchPlanRequest():
            return batch_workflow.batch_deploy_listings(
                services.workspace, services.batch_store, body.batch_id
            )
        case _:
            return body.listings


@router.get("")
def list_runs(
    request: Request,
    listing: str | None = None,
    scope: RunScope | None = None,
    batch: str | None = None,
) -> list[RunSummary]:
    """``listing`` narrows to that listing's current run (active, or finished
    and not yet superseded); ``scope=batch&batch=`` to that listing batch's.
    Omitted, every run this process still remembers."""
    deployments = _deployments(request)
    runs = deployments.runs(listing=listing, scope=scope, batch=batch)
    return [_summary(run, deployments) for run in runs]


@router.get("/{run_id}")
def get_run(target: Annotated[Target, Depends(target)]) -> RunDetail:
    return _detail(target.run, target.deployments)


@router.delete("/{run_id}")
def cancel_run(target: Annotated[Target, Depends(target)]) -> RunSummary:
    """Cancel a queued or running plan. Leaving the page never cancels an
    apply."""
    if not target.deployments.cancel(target.run):
        raise HTTPException(status_code=409, detail="this run cannot be cancelled")
    return _summary(target.run, target.deployments)


@router.post("/{run_id}/seen")
def mark_seen(target: Annotated[Target, Depends(target)]) -> RunSummary:
    target.run.seen = True
    return _summary(target.run, target.deployments)


@router.get("/{run_id}/events")
def stream_events(
    target: Annotated[Target, Depends(target)], request: Request
) -> StreamingResponse:
    """``text/event-stream`` of what each event past ``Last-Event-ID`` changed in the
    run's view, then each one the worker appends next, until the run reaches a terminal
    phase."""
    return event_stream(request, target.run, lambda delta: delta.id)
