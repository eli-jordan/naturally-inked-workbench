"""``/api/pinterest``: ``pinterest.yaml``'s settings and occasions, each occasion's matching
listings, and Suggest sections and keywords (technical design, *Review*). Writes take the
``If-Match`` revision a read gave (``absent`` while there is no file)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import Field

from etsy_listings.core.application.pinterest import config, suggest
from etsy_listings.core.application.pinterest.connection import (
    AccessLevel,
    ConnectionState,
    ConnectionStatus,
)
from etsy_listings.core.application.pinterest.live_stats import StatsStatus
from etsy_listings.core.application.yaml_documents import DocumentView
from etsy_listings.core.clients.pinterest import Environment
from etsy_listings.core.clients.t3 import T3Client
from etsy_listings.core.config.pinterest import (
    AgentSettings,
    BalanceSettings,
    MixSettings,
    Occasion,
    PinterestSettings,
    PostingSettings,
    ScenesSettings,
    ScheduleSettings,
    Shares,
)
from etsy_listings.core.config.pinterest import Rule as OccasionRule
from etsy_listings.core.pinterest.adjust import AutoValues, mix_slots, read_auto
from etsy_listings.core.pinterest.clean_days import DayOutcome
from etsy_listings.core.pinterest.occasions import ListingText, matches, next_occurrence
from etsy_listings.core.pinterest.scenes import scene_budget
from etsy_listings.server.api import app_state
from etsy_listings.server.api.app_state import App, Shop
from etsy_listings.server.api.refusal_status import loading_config, patching
from etsy_listings.server.api.schemas import ApiModel

router = APIRouter(prefix="/api/pinterest", tags=["pinterest"])


class SceneUseView(ApiModel):
    """The month's Kittl AI scenes, for the Settings meter and Change image."""

    month: str
    """``2026-12``."""
    used: int
    left: int
    """After the remakes on their way."""
    renews: date
    """The 1st of next month."""


class AutomaticView(ApiModel):
    """Auto-adjust's values after the latest read-back, with why (interactions, *Settings*):
    shown while its switch is on, used by the next week's build."""

    at: datetime
    shares: Shares
    balance_reason: str
    scenes_per_week: int
    """The mix as slots of the current pins per week."""
    videos_per_week: int
    mix_reason: str


class PinterestSettingsResponse(ApiModel):
    revision: str
    """Send it back as ``If-Match`` with the next write."""
    schedule: ScheduleSettings
    balance: BalanceSettings
    mix: MixSettings
    scenes: ScenesSettings
    agent: AgentSettings
    posting: PostingSettings
    logo: str
    scene_use: SceneUseView
    automatic: AutomaticView | None
    """``None`` until the first read-back."""


class PinterestSettingsChanges(ApiModel, extra="forbid"):
    schedule: dict[str, Any] | None = None
    """The keys to change; each replaces its value whole."""
    balance: dict[str, Any] | None = None
    mix: dict[str, Any] | None = None
    scenes: dict[str, Any] | None = None
    agent: dict[str, Any] | None = None
    posting: dict[str, Any] | None = None
    logo: str | None = None


_SETTINGS_PATHS = {name: name for name in (*config.SECTIONS, config.LOGO)}


def _settings(request: Request, view: DocumentView[PinterestSettings]) -> PinterestSettingsResponse:
    model = view.model
    workspace = app_state.workspace(request)
    use = scene_budget(workspace, model.scenes.monthly_budget, now=datetime.now(UTC))
    return PinterestSettingsResponse(
        revision=view.revision,
        schedule=model.schedule,
        balance=model.balance,
        mix=model.mix,
        scenes=model.scenes,
        agent=model.agent,
        posting=model.posting,
        logo=model.logo,
        scene_use=SceneUseView(month=use.month, used=use.used, left=use.left, renews=use.resets_on),
        automatic=_automatic(read_auto(workspace), model.schedule.pins_per_week),
    )


def _automatic(auto: AutoValues | None, per_week: int) -> AutomaticView | None:
    if auto is None:
        return None
    scenes, videos = mix_slots(auto.mix, per_week)
    return AutomaticView(
        at=auto.at,
        shares=auto.shares,
        balance_reason=auto.balance_reason,
        scenes_per_week=scenes,
        videos_per_week=videos,
        mix_reason=auto.mix_reason,
    )


def _read(request: Request) -> DocumentView[PinterestSettings]:
    with loading_config():
        return config.read_pinterest(app_state.workspace(request))


@router.get("/settings")
def read_settings(request: Request) -> PinterestSettingsResponse:
    return _settings(request, _read(request))


@router.patch("/settings")
def edit_settings(
    request: Request,
    workspace: Shop,
    body: PinterestSettingsChanges,
    if_match: Annotated[str, Header()],
) -> PinterestSettingsResponse:
    """The first save writes every default and the seeded occasions out, with the design
    agent's T3 project, provider, model and options as the pin weeks' agent."""
    with patching(_SETTINGS_PATHS):
        view = config.edit_pinterest_settings(
            workspace,
            expected_revision=if_match,
            changes=body.model_dump(exclude_unset=True),
        )
    return _settings(request, view)


class OccasionRow(ApiModel):
    """One row of This Year: the occasion and its next occurrence from today."""

    occasion: Occasion
    start: date
    """The active window's first day."""
    first: date
    """The occasion's first day; a whole month's 1st."""
    day: date
    """The occasion's day, which ends the window; a whole month's last day."""
    active: bool
    """Today is inside the active window."""
    matches: int
    """Listings the occasion matches, after Never."""


class OccasionsResponse(ApiModel):
    revision: str
    """Send it back as ``If-Match`` with the next write."""
    occasions: list[OccasionRow]
    """By the next occurrence's day, soonest first."""
    sections: list[str]
    """The shop sections the listings file under, for the form's chips."""


class OccasionBody(ApiModel, extra="forbid"):
    """An occasion as the form saves it; its id is the path's."""

    name: str
    rule: OccasionRule
    lead_days: int
    sections: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    always: list[str] = Field(default_factory=list)
    never: list[str] = Field(default_factory=list)


class NeveredListing(ApiModel):
    name: str
    title: str
    thumbnail_url: str
    """The listing's first gallery image; not found when it has none."""


class MatchedListing(NeveredListing):
    reason: str
    """``Always``, ``Section <name>`` or ``Keyword <keyword>``."""


class OccasionListings(ApiModel):
    matches: list[MatchedListing]
    never: list[NeveredListing]
    """Listings kept out by hand, which the matched dialog lists last, struck through."""


_OCCASION_PATHS: dict[str, str] = {}
"""A refused occasion field keeps its own name (``rule.day``)."""


def _today() -> date:
    """The PC's date: occasions are days in the seller's calendar."""
    return datetime.now(UTC).astimezone().date()


def _row(occasion: Occasion, listings: list[ListingText], today: date) -> OccasionRow:
    found = next_occurrence(occasion, today)
    return OccasionRow(
        occasion=occasion,
        start=found.start,
        first=found.first,
        day=found.day,
        active=found.start <= today <= found.day,
        matches=len(matches(occasion, listings)),
    )


def _occasions(request: Request, view: DocumentView[PinterestSettings]) -> OccasionsResponse:
    listings = config.shop_listings(app_state.workspace(request))
    today = _today()
    rows = sorted((_row(o, listings, today) for o in view.model.occasions), key=lambda r: r.day)
    return OccasionsResponse(
        revision=view.revision, occasions=rows, sections=config.shop_sections(listings)
    )


def _occasion(request: Request, occasion_id: str) -> Occasion:
    occasion = _read(request).model.occasion(occasion_id)
    if occasion is None:
        raise config.OccasionMissingError(occasion_id)
    return occasion


@router.get("/occasions")
def list_occasions(request: Request) -> OccasionsResponse:
    """This Year: every occasion with its next occurrence and match count."""
    return _occasions(request, _read(request))


@router.get("/occasions/{occasion_id}")
def read_occasion(request: Request, workspace: Shop, occasion_id: str) -> OccasionRow:
    listings = config.shop_listings(workspace)
    return _row(_occasion(request, occasion_id), listings, _today())


@router.put("/occasions/{occasion_id}")
def put_occasion(
    request: Request,
    workspace: Shop,
    occasion_id: str,
    body: OccasionBody,
    if_match: Annotated[str, Header()],
) -> OccasionsResponse:
    """Saves the occasion in its place, or adds it last. The first save writes the seeded
    occasions out with it."""
    with patching(_OCCASION_PATHS):
        occasion = config.occasion_from(occasion_id, body.model_dump())
        view = config.put_occasion(workspace, expected_revision=if_match, occasion=occasion)
    return _occasions(request, view)


@router.delete("/occasions/{occasion_id}")
def delete_occasion(
    request: Request, workspace: Shop, occasion_id: str, if_match: Annotated[str, Header()]
) -> OccasionsResponse:
    with patching(_OCCASION_PATHS):
        view = config.delete_occasion(
            workspace, expected_revision=if_match, occasion_id=occasion_id
        )
    return _occasions(request, view)


@router.get("/occasions/{occasion_id}/listings")
def occasion_listings(request: Request, workspace: Shop, occasion_id: str) -> OccasionListings:
    """The occasion's matches, by the same rule as its count and the shortlist."""
    occasion = _occasion(request, occasion_id)
    listings = config.shop_listings(workspace)
    return OccasionListings(
        matches=[
            MatchedListing(
                name=m.listing.name,
                title=m.listing.title,
                thumbnail_url=_thumbnail(m.listing.name),
                reason=m.reason,
            )
            for m in matches(occasion, listings)
        ],
        never=[
            NeveredListing(
                name=listing.name, title=listing.title, thumbnail_url=_thumbnail(listing.name)
            )
            for listing in listings
            if listing.name in occasion.never
        ],
    )


def _thumbnail(listing: str) -> str:
    # Resolved when the dialog asks for it, so listing every match reads no listing files.
    return f"/api/pinterest/listings/{quote(listing)}/thumbnail"


class SuggestRequest(ApiModel):
    name: str = Field(min_length=1)
    """The occasion's name as the form has it."""


class SuggestResponse(ApiModel):
    sections: list[str]
    """Only the shop's own sections."""
    keywords: list[str]


@router.post("/occasions/suggest")
def suggest_sections_and_keywords(
    workspace: Shop, services: App, body: SuggestRequest
) -> SuggestResponse:
    """Asks AI, in one waited T3 turn, for the occasion's sections and keywords; nothing is
    saved until the form is."""
    client = T3Client(services.clients.cli_host)
    try:
        found = suggest.suggest(workspace, client, body.name)
    except suggest.SuggestFailedError as exc:
        raise HTTPException(502, detail=str(exc)) from exc
    return SuggestResponse(sections=list(found.sections), keywords=list(found.keywords))


class AuthIssueView(ApiModel):
    """Why Pinterest needs a fresh sign-in from the CLI."""

    environment: Environment
    reason: str
    at: datetime


class PinterestConnectionView(ApiModel):
    """Whether Pinterest is connected, any refresh failure, access tier and stats freshness."""

    state: ConnectionState
    production: bool
    sandbox: bool
    needs_auth: AuthIssueView | None = None
    access: AccessLevel
    sandbox_shadow_until: date | None = None
    shadow_clean_days: int | None = None
    """How many posting days in a row, up to the latest, had every test copy made on time;
    ``None`` before the trial's first is due."""
    shadow_latest_day: date | None = None
    shadow_latest: DayOutcome | None = None
    """How the latest day whose outcome is known went: ``manual`` when only the seller's own
    copies were made."""
    stats_loading: bool = False
    stats_read_at: datetime | None = None
    stats_pins: int = 0


def connection_view(status: ConnectionStatus, stats: StatsStatus) -> PinterestConnectionView:
    issue = (
        None
        if status.needs_auth is None
        else AuthIssueView(
            environment=status.needs_auth.environment,
            reason=status.needs_auth.reason,
            at=status.needs_auth.at,
        )
    )
    return PinterestConnectionView(
        state=status.state,
        production=status.production,
        sandbox=status.sandbox,
        needs_auth=issue,
        access=status.access,
        sandbox_shadow_until=status.sandbox_shadow_until,
        shadow_clean_days=status.shadow_clean_days,
        shadow_latest_day=status.shadow_latest_day,
        shadow_latest=status.shadow_latest,
        stats_loading=stats.loading,
        stats_read_at=stats.read_at,
        stats_pins=stats.pins,
    )


@router.get("/connection")
def read_connection(services: App) -> PinterestConnectionView:
    """Pinterest API connection state for the needs-you banner and Settings section."""
    status = services.pinterest_connection.status()
    return connection_view(status, services.live_stats.status())


@router.post("/connection/refresh")
def refresh_connection(services: App) -> PinterestConnectionView:
    """Called by ``etsy-listings pinterest auth`` after writing fresh tokens."""
    status = services.pinterest_connection.refresh()
    return connection_view(status, services.live_stats.status())


@router.post("/connection/forget")
def forget_connection(services: App) -> PinterestConnectionView:
    """Called by ``etsy-listings pinterest disconnect`` to drop needs-you state and cached stats."""
    status = services.pinterest_connection.forget()
    return connection_view(status, services.live_stats.status())
