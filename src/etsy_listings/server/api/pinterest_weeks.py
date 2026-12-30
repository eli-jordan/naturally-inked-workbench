"""The pin-week agent's endpoints, behind ``etsy-listings pinterest …`` (technical design,
*The CLI*; ADR-0079): the agent changes a pin week only through these, so the server stays the
only writer. A refused pin answers 200 with ``ok: false`` and every field's refusal."""

from __future__ import annotations

from datetime import UTC, date, datetime

from fastapi import APIRouter, Request, UploadFile

from etsy_listings.core.application.pinterest import posting, readback, seo, weeks
from etsy_listings.core.application.pinterest.posting import Uploaded, Verified
from etsy_listings.core.application.pinterest.readback import ReadBack, ReadbackAnswer
from etsy_listings.core.application.pinterest.seo import SeoAnswer, SeoVariants
from etsy_listings.core.application.pinterest.weeks import (
    AgentAnswer,
    NewPin,
    PinFields,
    SceneStored,
)
from etsy_listings.server.api import app_state
from etsy_listings.server.api.app_state import App, Shop
from etsy_listings.server.api.schemas import ApiModel

router = APIRouter(prefix="/api/pinterest", tags=["pinterest"])


class TurnFailedRequest(ApiModel):
    reason: str
    """Why the turn can't be finished, in the seller's words: it is the push's text."""
    pin: str | None = None
    """The pin whose remake failed: the pin keeps its image."""


def _pushes(request: Request) -> weeks.PinterestPushes:
    services = app_state.services(request)
    return weeks.PinterestPushes(services.push_devices, services.push_sender)


@router.post("/weeks/{week}/pins")
def add_pin(services: App, week: date, body: NewPin) -> AgentAnswer:
    """``pinterest pin add``: a pin in an empty slot, its render queued."""
    return weeks.add_pin(
        services.workspace, services.pin_renders, week, body, now=datetime.now(UTC)
    )


@router.post("/pins/{pin}/replace")
def replace_pin(services: App, pin: str, body: PinFields) -> AgentAnswer:
    """``pinterest pin replace``: a remake, its slot kept and back to review."""
    return weeks.replace_pin(
        services.workspace, services.pin_renders, pin, body, now=datetime.now(UTC)
    )


@router.post("/weeks/{week}/ready")
def week_ready(request: Request, workspace: Shop, week: date) -> AgentAnswer:
    """``pinterest week ready``: ends the build and tells the seller."""
    return weeks.week_ready(workspace, _pushes(request), week, now=datetime.now(UTC))


@router.post("/weeks/{week}/turn-failed")
def turn_failed(
    request: Request, workspace: Shop, week: date, body: TurnFailedRequest
) -> AgentAnswer:
    """``pinterest turn failed``: the agent can't finish its turn; the seller hears why."""
    return weeks.turn_failed(
        workspace,
        _pushes(request),
        week,
        body.reason,
        now=datetime.now(UTC),
        pin_id=body.pin,
    )


@router.post("/weeks/{week}/scenes")
def store_scene(workspace: Shop, week: date, image: UploadFile) -> SceneStored:
    """``pin add`` and ``pin replace`` with ``--image``: the Kittl scene, kept under the week
    once it is a 2:3 image; the pin then names what this answers."""
    name = image.filename or ""
    return weeks.store_scene(workspace, week, name, image.file.read())


@router.post("/weeks/{week}/uploaded")
def week_uploaded(workspace: Shop, week: date, body: Uploaded) -> AgentAnswer:
    """``pinterest week uploaded``: ends a post turn; the check follows in 3 hours."""
    return posting.week_uploaded(workspace, week, body, now=datetime.now(UTC))


@router.post("/weeks/{week}/verified")
def week_verified(request: Request, workspace: Shop, week: date, body: Verified) -> AgentAnswer:
    """``pinterest week verified``: ends a verify turn with what the agent found."""
    return posting.week_verified(workspace, _pushes(request), week, body, now=datetime.now(UTC))


@router.post("/weeks/{week}/readback")
def week_readback(services: App, week: date, body: ReadBack) -> ReadbackAnswer:
    """``pinterest week readback``: ends Monday's read-back with what the agent found."""
    answer = readback.week_readback(services.workspace, week, body, now=datetime.now(UTC))
    readback.adjust_if_due(services.workspace, services.live_stats)
    return answer


@router.get("/seo/{listing}")
def seo_show(workspace: Shop, listing: str) -> SeoAnswer:
    """``pinterest seo show``: the listing's SEO variants, used ones included."""
    return seo.show(workspace, listing)


@router.put("/seo/{listing}")
def seo_set(workspace: Shop, listing: str, body: SeoVariants) -> SeoAnswer:
    """``pinterest seo set``: replaces the listing's variants, or answers every refusal."""
    return seo.replace(workspace, listing, body, now=datetime.now(UTC))
