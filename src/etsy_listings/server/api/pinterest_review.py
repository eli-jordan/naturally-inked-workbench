"""The Pinterest page's review of a pin week (technical design, *Review*; spec, *Review*). Every
write answers with the changed pin or the whole week, so the page doesn't read it again."""

from __future__ import annotations

import hashlib
from contextlib import suppress
from datetime import UTC, date, datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from starlette.responses import Response

from etsy_listings.core.application.pinterest import posting, remakes, review
from etsy_listings.core.application.pinterest.config import (
    read_pinterest,
    shop_listings,
)
from etsy_listings.core.application.pinterest.remakes import RemakeRequest
from etsy_listings.core.application.pinterest.review import (
    EDITABLE,
    Fill,
    FillListing,
    ImageChange,
    PinChanges,
    Swatch,
)
from etsy_listings.core.pinterest import stats
from etsy_listings.core.pinterest.model import Pattern, Pin, PinWeek, SeoVariant, WeekStatus
from etsy_listings.core.pinterest.scenes import scene_budget
from etsy_listings.core.pinterest.store import PINNED, PinterestStore
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api import app_state
from etsy_listings.server.api.app_state import App, Shop
from etsy_listings.server.api.files import serve_file, thumbnail_response
from etsy_listings.server.api.pictures import Caching, file_key
from etsy_listings.server.api.scene_responses import TILE_MAX_EDGE
from etsy_listings.server.api.schemas import ApiModel

router = APIRouter(prefix="/api/pinterest", tags=["pinterest"])


class ReviewPin(Pin):
    locked: bool
    """Gone to Pinterest, missed or removed: it doesn't move and nothing on it changes."""
    media_url: str | None
    """The rendered image, or a slideshow's MP4, once there is one."""
    cover_url: str | None
    """A slideshow's cover, its first slide: the picture shown wherever it doesn't play."""
    picture_url: str | None
    """A small copy of what the pin looks like, a slideshow's by its cover, for a list."""
    listing_title: str
    """The listing's title, for Links to; its name when the listing index has none."""


class WeekSlot(ApiModel):
    slot: int
    """1 for the week's first."""
    at: datetime
    """US Eastern."""
    pin: ReviewPin | None


class PinWeekView(ApiModel):
    id: date
    """The week's Monday."""
    status: WeekStatus
    thread_id: str | None
    ready_at: datetime | None
    timed_out: bool
    """The build ran out of time: some slots may have no pin."""
    needs_you: str | None
    """Why the last post or verify turn failed, until one ends well or Try again."""
    slots: list[WeekSlot]
    empty: int
    """Slots with no pin."""


class MockupOption(ApiModel):
    path: str
    """What an image change sends back as ``mockup``."""
    url: str
    """A thumbnail of it."""


class PinOptionsView(ApiModel):
    mockups: list[MockupOption]
    colours: list[Swatch]
    """The shirt colours, then black, white and cream."""
    artwork: bool
    """Artwork alone can be made: the listing has a design file."""
    variants: list[SeoVariant]
    boards: list[str]
    """The account's boards by name, for the board picker."""
    scenes_left: int
    """AI scenes left this month: AI model shot and AI flat lay each use one."""
    scenes_renew: date
    """When the budget renews: the 1st of next month."""


class MoveRequest(ApiModel):
    slot: int


def _titles(request: Request) -> dict[str, str]:
    """Every listing's title by name, from the listing index (no Etsy call)."""
    return {
        listing.name: listing.title
        for listing in shop_listings(app_state.workspace(request))
        if listing.title
    }


def _picture_version(workspace: Workspace, pin: Pin, file: str) -> str:
    """Another one for a new source and for a file rendered again: the browser never asks twice
    about an address."""
    named = pin.source.model_dump_json()
    # A file that is gone has its own answer when it is asked for.
    with suppress(OSError):
        named += file_key(workspace.resolve(file, workspace.root))
    return hashlib.sha256(named.encode()).hexdigest()[:12]


def _view_pin(workspace: Workspace, pin: Pin, titles: dict[str, str]) -> ReviewPin:
    def url(part: str, file: str | None) -> str | None:
        if file is None:
            return None
        version = _picture_version(workspace, pin, file)
        return f"/api/pinterest/pins/{quote(pin.id)}/{part}?v={version}"

    return ReviewPin(
        **pin.model_dump(),
        locked=pin.status not in EDITABLE,
        media_url=url("media", pin.media.file),
        cover_url=url("cover", pin.media.cover),
        picture_url=url("picture", review.picture_of(pin)),
        listing_title=titles.get(pin.listing_name, pin.listing_name),
    )


def _view_week(request: Request, week: PinWeek) -> PinWeekView:
    return _titled_week(request, week, _titles(request))


def _titled_week(request: Request, week: PinWeek, titles: dict[str, str]) -> PinWeekView:
    pins = review.week_pins(app_state.workspace(request), week)
    held = {pin.slot_at: pin for pin in pins}
    slots = [
        WeekSlot(
            slot=n,
            at=at,
            pin=None
            if at not in held
            else _view_pin(app_state.workspace(request), held[at], titles),
        )
        for n, at in enumerate(week.slots, start=1)
    ]
    return PinWeekView(
        id=week.id,
        status=week.status,
        thread_id=week.thread_id,
        ready_at=week.ready_at,
        timed_out=week.timed_out,
        needs_you=None if week.needs_you is None else week.needs_you.reason,
        slots=slots,
        empty=sum(slot.pin is None for slot in slots),
    )


@router.get("/weeks")
def active_weeks(request: Request, workspace: Shop) -> list[PinWeekView]:
    """Every week building, ready for review or posting, the earliest first."""
    titles = _titles(request)
    return [_titled_week(request, week, titles) for week in review.active_weeks(workspace)]


@router.get("/weeks/{week}")
def read_week(request: Request, workspace: Shop, week: date) -> PinWeekView:
    return _view_week(request, review.read_week(workspace, week))


@router.patch("/pins/{pin}")
def edit_pin(request: Request, workspace: Shop, pin: str, body: PinChanges) -> ReviewPin:
    """Approve, Skip, Undo, Remove; the wording, a variant's wording, the board."""
    now = datetime.now(UTC)
    changed = review.edit_pin(workspace, pin, body, now=now)
    return _view_pin(app_state.workspace(request), changed, _titles(request))


@router.post("/pins/{pin}/move")
def move_pin(request: Request, workspace: Shop, pin: str, body: MoveRequest) -> PinWeekView:
    """To an empty slot, or swapping with the slot's pin."""
    return _view_week(request, review.move_pin(workspace, pin, body.slot))


@router.post("/pins/{pin}/image")
def change_image(request: Request, services: App, pin: str, body: ImageChange) -> ReviewPin:
    """Another mockup, or artwork alone on a colour; the pin re-renders and waits for review."""
    changed = review.change_image(services.workspace, services.pin_renders, pin, body)
    return _view_pin(app_state.workspace(request), changed, _titles(request))


@router.post("/pins/{pin}/remake")
def remake_pin(request: Request, services: App, pin: str, body: RemakeRequest) -> ReviewPin:
    """A new AI model shot or flat lay: a ``remake`` turn to the week's agent; the pin shows
    Remaking… and waits for review again."""
    made = remakes.remake(services.workspace, services.pin_t3, pin, body, now=datetime.now(UTC))
    return _view_pin(app_state.workspace(request), made, _titles(request))


@router.get("/pins/{pin}/media")
def pin_media(request: Request, workspace: Shop, pin: str, v: str | None = None) -> Response:
    found = review.media_file(workspace, pin)
    asked = request.headers.get("if-none-match")
    return serve_file(found, if_none_match=asked, immutable=bool(v))


@router.get("/pins/{pin}/cover")
def pin_cover(request: Request, workspace: Shop, pin: str, v: str | None = None) -> Response:
    """A slideshow's cover."""
    found = review.media_file(workspace, pin, cover=True)
    asked = request.headers.get("if-none-match")
    return serve_file(found, if_none_match=asked, immutable=bool(v))


@router.get("/pins/{pin}/picture")
def pin_picture(request: Request, workspace: Shop, pin: str, v: str | None = None) -> Response:
    """What the pin looks like, small: its image, or a slideshow's cover."""
    return thumbnail_response(
        review.picture_file(workspace, pin),
        TILE_MAX_EDGE,
        Caching.of(request, workspace, "thumbnails", immutable=bool(v)),
    )


@router.post("/weeks/{week}/fill")
def fill(request: Request, services: App, week: date, body: Fill) -> ReviewPin:
    """An app-made pin for an empty slot, from any eligible listing."""
    made = review.fill(services.workspace, services.pin_renders, week, body, now=datetime.now(UTC))
    return _view_pin(app_state.workspace(request), made, _titles(request))


@router.get("/weeks/{week}/listings")
def fill_listings(workspace: Shop, week: date, q: str = "") -> list[FillListing]:
    """The listings Fill may use in the week, its shortlist first."""
    return review.fill_listings(workspace, week, q, now=datetime.now(UTC))


@router.get("/options/{pin}")
def pin_options(workspace: Shop, pin: str) -> PinOptionsView:
    """The pin's listing's mockups, colours and variants, for Change image and the wording."""
    found = review.options(workspace, pin)
    listing = found.listing
    monthly = read_pinterest(workspace).model.scenes.monthly_budget
    budget = scene_budget(workspace, monthly, now=datetime.now(UTC))
    return PinOptionsView(
        mockups=[
            MockupOption(
                path=path,
                url=f"/api/pinterest/listings/{quote(listing)}/mockup?path={quote(path)}",
            )
            for path in found.mockups
        ],
        colours=list(found.colours),
        artwork=found.artwork,
        variants=list(found.variants),
        boards=list(found.boards),
        scenes_left=budget.left,
        scenes_renew=budget.resets_on,
    )


@router.get("/listings/{listing}/mockup")
def listing_mockup(request: Request, workspace: Shop, listing: str, path: str) -> Response:
    """A thumbnail of one of the listing's gallery images."""
    return thumbnail_response(
        review.mockup_file(workspace, listing, path),
        caching=Caching.of(request, workspace, "thumbnails"),
    )


@router.get("/listings/{listing}/thumbnail")
def listing_thumbnail(request: Request, workspace: Shop, listing: str) -> Response:
    """A thumbnail of the listing's first gallery image."""
    return thumbnail_response(
        review.first_image(workspace, listing),
        caching=Caching.of(request, workspace, "thumbnails"),
    )


@router.post("/weeks/{week}/retry")
def retry_week(request: Request, workspace: Shop, week: date) -> PinWeekView:
    """The posting-needs-you banner's Try again: the turn goes again on the job's next run."""
    return _view_week(request, posting.retry_week(workspace, week))


@router.post("/pins/{pin}/retry")
def retry_pin(request: Request, workspace: Shop, pin: str) -> ReviewPin:
    """Try again on a pin that didn't post: approved again, for the next post turn."""
    return _view_pin(workspace, posting.retry_pin(workspace, pin), _titles(request))


class WeekClicksView(ApiModel):
    start: date
    """The week's Monday."""
    app_made: int
    scenes: int
    videos: int


class TopPin(ApiModel):
    id: str
    week_id: date
    title: str
    pattern: Pattern
    clicks: int
    """Outbound clicks in the range."""
    image_url: str | None
    """Its image, or a slideshow's cover."""


class PinStatsView(ApiModel):
    read: bool
    """Any read-back has recorded stats: before the first, the tab says they're coming."""
    pins: int
    """Pins posted in the range."""
    impressions: int
    outbound_clicks: int
    saves: int
    weeks: list[WeekClicksView]
    """Outbound clicks by pin type, one entry per week from ``from``'s Monday to ``to``'s."""
    top: list[TopPin]


@router.get("/stats")
def pin_stats(
    workspace: Shop,
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
) -> PinStatsView:
    """Pin stats for whole weeks, from the read-backs' weekly snapshots."""
    store = PinterestStore(workspace)
    found = stats.pin_stats(store.pins_with(PINNED), min(start, end), max(start, end))
    top = []
    for pin, clicks in found.top:
        view = _view_pin(workspace, pin, {})  # for its image URLs only: no titles needed
        top.append(
            TopPin(
                id=pin.id,
                week_id=pin.week_id,
                title=pin.title,
                pattern=pin.pattern,
                clicks=clicks,
                image_url=view.picture_url,
            )
        )
    return PinStatsView(
        read=found.read,
        pins=found.pins,
        impressions=found.impressions,
        outbound_clicks=found.outbound_clicks,
        saves=found.saves,
        weeks=[WeekClicksView(start=w.start, **w.clicks) for w in found.weeks],
        top=top,
    )
