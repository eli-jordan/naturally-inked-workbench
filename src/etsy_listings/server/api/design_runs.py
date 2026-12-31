"""The design agent's endpoints, behind ``naturally-inked-workbench design …`` (technical design,
*What the agent can call*; ADR-0065, P7). The agent writes to an order only through
these, so the server stays the only writer. None changes status, sends a message or
touches Printify: a run's end moves the order, through the transition table."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, UploadFile

from etsy_listings.core.application.orders import agent_api
from etsy_listings.core.application.orders.agent_api import (
    AgentVersion,
    DesignCheck,
    PhotoCheckSaved,
    PrintFileSaved,
    RunContext,
)
from etsy_listings.core.application.orders.design_runs import TurnEnd
from etsy_listings.core.imaging.realesrgan import app_upscaler
from etsy_listings.core.orders.model import Version
from etsy_listings.core.orders.runs import RunLogLine
from etsy_listings.server.api.app_state import App, Shop
from etsy_listings.server.api.schemas import (
    DesignOrderState,
    DesignReclassifyRequest,
    DesignRunLogRequest,
    DesignRunQueued,
    DesignRunRequest,
    DesignSessionOpened,
    DesignSessionRequest,
    PickVersionRequest,
)

router = APIRouter(prefix="/api/design-runs", tags=["design-runs"])


@router.post("/sessions", status_code=201)
def open_session(workspace: Shop, body: DesignSessionRequest) -> DesignSessionOpened:
    """``design session``: the owner's open seller session, or a new one."""
    record = agent_api.open_session(workspace, body.owner.strip())
    return DesignSessionOpened(run=record.id)


@router.post("/{run}/generate", status_code=201)
def queue_generate(workspace: Shop, run: str, body: DesignRunRequest) -> DesignRunQueued:
    """``design generate``: a seller session queues a generate run, as *Generate anyway* does."""
    record = agent_api.request_generate(workspace, run, body.notes)
    return DesignRunQueued(run=record.id)


@router.post("/{run}/edit", status_code=201)
def queue_edit(workspace: Shop, run: str, body: DesignRunRequest) -> DesignRunQueued:
    """``design edit``: a seller session queues an edit run on the current version; with no
    notes on an extra revision request, it is *Make it anyway*."""
    record = agent_api.request_edit(workspace, run, body.notes)
    return DesignRunQueued(run=record.id)


@router.post("/{run}/pick")
def pick(workspace: Shop, run: str, body: PickVersionRequest) -> DesignOrderState:
    """``design pick``: a seller session picks the version the next proof sends."""
    order = agent_api.pick_version(workspace, run, body.version)
    return DesignOrderState(status=order.status, current_version=order.current_version)


@router.post("/{run}/reclassify")
def reclassify(workspace: Shop, run: str, body: DesignReclassifyRequest) -> DesignOrderState:
    """``design reclassify``: a seller session's *Not right?* on a misread buyer message."""
    order = agent_api.reclassify(workspace, run, body.message, body.classification)
    return DesignOrderState(status=order.status, current_version=order.current_version)


@router.get("/{run}/context")
def run_context(workspace: Shop, run: str) -> RunContext:
    """The run's order, answers, notes, brief, allowed models, budget and paths."""
    return agent_api.context(workspace, run)


@router.post("/{run}/check")
def check_design(workspace: Shop, run: str, image: UploadFile) -> DesignCheck:
    """The app's mechanical checks, so the app and the agent agree on them."""
    return agent_api.check(workspace, run, image.file.read())


@router.post("/{run}/versions", status_code=201)
def add_version(  # noqa: PLR0913 -- the form's fields
    workspace: Shop,
    services: App,
    run: str,
    *,
    image: UploadFile,
    model: Annotated[str, Form()],
    verdict: Annotated[str, Form()],
    warning: Annotated[str | None, Form()] = None,
    sample: Annotated[str | None, Form()] = None,
) -> Version:
    """Save a design, upscaled and cut out to print, as the order's next version, or as a proof
    of the ``sample`` a samples run names; a check it fails joins its warning."""
    said = AgentVersion(model=model, verdict=verdict, warning=warning)
    upscaler = app_upscaler(services.clients.cli_host)
    return agent_api.add_version(workspace, run, image.file.read(), said, upscaler, sample=sample)


@router.post("/{run}/log", status_code=201)
def add_log_line(workspace: Shop, run: str, body: DesignRunLogRequest) -> RunLogLine:
    return agent_api.log(workspace, run, body.text)


@router.post("/{run}/print-file", status_code=201)
def supply_print_file(workspace: Shop, run: str, image: UploadFile) -> PrintFileSaved:
    """Override: a hand-made print file instead of the approved version."""
    return agent_api.print_file(workspace, run, image.file.read())


@router.post("/{run}/photo-crop", status_code=201)
def save_photo_check(
    workspace: Shop,
    run: str,
    image: UploadFile | None = None,
    problem: Annotated[str | None, Form()] = None,
) -> PhotoCheckSaved:
    """The photo check's crop, or the sentence the photo request will quote; a photo check's
    end applies them. From a seller session on an order that needs a photo, a crop accepts the
    photo and queues the generate run, and a problem rewrites the photo request."""
    data = None if image is None else image.file.read()
    return agent_api.photo_crop(workspace, run, data, problem)


@router.post("/{run}/finish", status_code=204)
def finish_turn(workspace: Shop, run: str, body: TurnEnd) -> None:
    """End the app's turn: the run's end, its timeline entry and the order's next step, or
    with ``asking``, a question that waits on the seller's answer in the thread."""
    agent_api.finish(workspace, run, body)
