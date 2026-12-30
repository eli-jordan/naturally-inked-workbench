"""The Pinterest page's review of a pin week (technical design, *Review*; spec, *Review*). Every
write answers with the changed pin or the whole week, so the page doesn't read it again."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Final, Literal
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from starlette.responses import Response

from etsy_listings.core.application.pinterest import checks, posting, remakes, review
from etsy_listings.core.application.pinterest.config import (
    read_pinterest,
    read_shadow,
    shop_listings,
)
from etsy_listings.core.application.pinterest.inventory import sign_ins
from etsy_listings.core.application.pinterest.live_stats import LiveStats
from etsy_listings.core.application.pinterest.locks import lock_reason
from etsy_listings.core.application.pinterest.post_now import asked_about, post_now, say_posted
from etsy_listings.core.application.pinterest.remakes import RemakeRequest
from etsy_listings.core.application.pinterest.review import (
    Fill,
    FillListing,
    ImageChange,
    PinChanges,
    Swatch,
)
from etsy_listings.core.application.pinterest.sandbox import shown_test
from etsy_listings.core.application.pinterest.trial import trial_copies
from etsy_listings.core.clients.pinterest import AiDisclosure, Environment
from etsy_listings.core.clock import utc_now
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest import lifecycle
from etsy_listings.core.pinterest.csv_upload import CsvUploads
from etsy_listings.core.pinterest.identity import AccountIdentity, UploadCheck
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.lifecycle import LEAD, UNANSWERED
from etsy_listings.core.pinterest.model import (
    Candidate,
    Pattern,
    Pin,
    PinStatus,
    PinWeek,
    SeoVariant,
    ShadowCopy,
    WeekStatus,
)
from etsy_listings.core.pinterest.pin_payload import ai_disclosures
from etsy_listings.core.pinterest.scenes import scene_budget
from etsy_listings.core.pinterest.shadow_copies import ShadowCopies
from etsy_listings.core.pinterest.slots import eastern_day
from etsy_listings.core.pinterest.stats import (
    DAYS,
    Granularity,
    Totals,
    add_days,
    first_day,
    pin_stats,
    posted_on,
)
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api import app_state
from etsy_listings.server.api.app_state import App, Services, Shop
from etsy_listings.server.api.files import serve_file, thumbnail_response
from etsy_listings.server.api.pictures import Caching, file_key
from etsy_listings.server.api.scene_responses import TILE_MAX_EDGE
from etsy_listings.server.api.schemas import ApiModel

router = APIRouter(prefix="/api/pinterest", tags=["pinterest"])


class PinNumbers(ApiModel):
    """What a posted pin has earned in the last 90 days."""

    state: Literal["ready", "loading", "too_old"]
    """The counts mean something only when ``ready``; ``too_old`` went up over 90 days ago."""
    impressions: int = 0
    saves: int = 0
    pin_clicks: int = 0
    outbound_clicks: int = 0


class SandboxTestView(ApiModel):
    """The pin's latest copy in Pinterest's sandbox, or why there is none."""

    status: Literal["made", "failed", "skipped", "uncertain", "waiting"]
    """``uncertain``: several pins there could be it. ``waiting``: its time passed without one,
    which the app still makes."""
    at: datetime
    error: str | None
    late_minutes: int | None = None
    """How long after the pin's time the app made it, when that was late."""


CopyOutcome = Literal[
    "on_time",
    "retried",
    "late",
    "by_hand",
    "failed",
    "skipped",
    "uncertain",
    "waiting",
    "forgotten",
]


class ShadowCopyView(ApiModel):
    """One of the trial's copies, in Settings' Shadow test history."""

    pin: str
    title: str
    slot_at: datetime
    outcome: CopyOutcome
    """``retried``: on time, but not at the first try. ``by_hand``: the seller's own. ``forgotten``:
    made before a disconnect, which deleted when."""
    late_minutes: int | None
    reason: str | None


class PostedAnswer(ApiModel):
    posted: bool
    address: str | None = None
    """The pin's on Pinterest, picked from ``candidates`` or pasted."""


class PostingState(ApiModel):
    """Neither on its way as usual nor known to have failed."""

    state: Literal["held", "uncertain"]
    """``held``: approved, but it can't go up yet. ``uncertain``: it may be on Pinterest, and the
    app can't tell."""
    why: str


class ReviewPin(Pin):
    locked: bool
    """On its way to Pinterest or there, missed or removed: it doesn't move and nothing on it
    changes."""
    locked_reason: str | None = None
    """Why, while an approved pin is on its way."""
    ask_posted: str | None = None
    """Why the seller must say whether it is on Pinterest: the app can't tell."""
    candidates: tuple[Candidate, ...] = ()
    """The pins there that it could be, for the seller to pick from."""
    posting: PostingState | None = None
    media_url: str | None
    """The rendered image, or a slideshow's MP4, once there is one."""
    cover_url: str | None
    """A slideshow's cover, its first slide: the picture shown wherever it doesn't play."""
    picture_url: str | None
    """A small copy of what the pin looks like, a slideshow's by its cover, for a list."""
    listing_title: str
    """The listing's title, for Links to; its name when the listing index has none."""
    ai_labels: list[AiDisclosure]
    """What Pinterest is told of the pin's making."""
    stats: PinNumbers | None = None
    """``None`` unless posted, and for a pin the last read of Pinterest didn't have."""
    sandbox: SandboxTestView | None = None
    """The latest copy, while shadow posting runs or once the seller has made one, and at any time
    one that was late or went wrong."""


class WeekSlot(ApiModel):
    slot: int
    """1 for the week's first."""
    at: datetime
    """US Eastern."""
    pin: ReviewPin | None


class HeldPins(ApiModel):
    """Approved pins that can't go up yet for one reason."""

    why: str
    pins: int
    upload_by: datetime
    """When the first of them is too late for Pinterest to schedule."""


class AskedPin(ApiModel):
    id: str
    title: str


class UnansweredUploadView(ApiModel):
    """An upload that may be on Pinterest: only the seller, who sees the pins scheduled there, can
    say before their time comes."""

    upload: str
    sent_at: datetime
    pins: list[AskedPin]


class PinWeekView(ApiModel):
    id: date
    """The week's Monday."""
    status: WeekStatus
    thread_id: str | None
    ready_at: datetime | None
    timed_out: bool
    """The build ran out of time: some slots may have no pin."""
    needs_you: str | None
    """Why the last post turn failed, until one ends well or Try again."""
    unanswered: list[UnansweredUploadView]
    held: list[HeldPins]
    didnt_post: int
    """Its pins known not to be on Pinterest, which need the seller."""
    uncertain: int
    """Its pins that may be there: the app can't tell."""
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


_TO_POST: Final[frozenset[PinStatus]] = frozenset({"approved", "scheduled"})


@dataclass(frozen=True)
class _Shown:
    """What showing any pin needs, read once a request."""

    titles: dict[str, str]
    """Every listing's by name, from the listing index (no Etsy call)."""
    shadowing: bool
    """Pins are being made in Pinterest's sandbox too."""
    overdue: dict[str, ShadowCopy]
    """The copies not made at their time, by pin."""
    boards: UploadCheck | None = None


def _shown(request: Request) -> _Shown:
    workspace = app_state.workspace(request)
    connection = app_state.services(request).pinterest_connection
    today = eastern_day(datetime.now(UTC))
    return _Shown(
        {each.name: each.title for each in shop_listings(workspace) if each.title},
        shadowing=read_shadow(workspace).covers(today),
        overdue={
            copy.pin.id: copy
            for copy in ShadowCopies(workspace).all()
            if copy.state == "waiting" and copy.missed is not None
        },
        boards=AccountIdentity(workspace).upload_check(sign_ins(connection)),
    )


def _sandbox_view(workspace: Workspace, pin: Pin, shown: _Shown) -> SandboxTestView | None:
    if (copy := shown.overdue.get(pin.id)) is not None:
        return SandboxTestView(status="waiting", at=copy.slot_at, error=copy.missed)
    tests = PinterestStore(workspace).sandbox_tests(pin.id)
    test = shown_test(tests, shadowing=shown.shadowing)
    if test is None:
        return None
    return SandboxTestView(
        status=test.status,
        at=test.created_at,
        error=test.error,
        late_minutes=_minutes(test.late_by),
    )


def _minutes(late: timedelta | None) -> int | None:
    return None if late is None else late // timedelta(minutes=1)


def _picture_version(workspace: Workspace, pin: Pin, file: str) -> str:
    """Another one for a new source and for a file rendered again: the browser never asks twice
    about an address."""
    named = pin.source.model_dump_json()
    # A file that is gone has its own answer when it is asked for.
    with suppress(OSError):
        named += file_key(workspace.resolve(file, workspace.root))
    return hashlib.sha256(named.encode()).hexdigest()[:12]


def _numbers(live: LiveStats, pin: Pin) -> PinNumbers | None:
    if pin.status != "posted":
        return None
    read = live.numbers()
    if read is not None and pin.verified_id in read.pins:
        totals = Totals()
        add_days(totals, read.pins[pin.verified_id])
        return PinNumbers(state="ready", **asdict(totals))
    posted = posted_on(pin)
    if posted is not None and posted < first_day(live.today()):
        return PinNumbers(state="too_old")
    if pin.pinterest_id is not None and live.status().loading:
        return PinNumbers(state="loading")
    return None


def _view_pin(services: Services, pin: Pin, shown: _Shown) -> ReviewPin:
    workspace = services.workspace

    def url(part: str, file: str | None) -> str | None:
        if file is None:
            return None
        version = _picture_version(workspace, pin, file)
        return f"/api/pinterest/pins/{quote(pin.id)}/{part}?v={version}"

    attempt = PostingLedger(workspace).on(Environment.PRODUCTION, pin.id)
    reason = lock_reason(workspace, pin.id)
    asked, candidates = asked_about(attempt, pin)
    return ReviewPin(
        **pin.model_dump(),
        locked=not lifecycle.may_edit(pin, locked=reason),
        locked_reason=reason,
        ask_posted=asked,
        candidates=candidates,
        posting=_posting(pin, reason, asked, shown),
        media_url=url("media", pin.media.file),
        cover_url=url("cover", pin.media.cover),
        picture_url=url("picture", review.picture_of(pin)),
        listing_title=shown.titles.get(pin.listing_name, pin.listing_name),
        ai_labels=list(ai_disclosures(pin)),
        stats=_numbers(services.live_stats, pin),
        sandbox=_sandbox_view(workspace, pin, shown),
    )


def _posting(pin: Pin, locked: str | None, asked: str | None, shown: _Shown) -> PostingState | None:
    uncertain = (
        asked or (pin.unsure and pin.unsure.text) or (locked if locked == UNANSWERED else None)
    )
    if uncertain:
        return PostingState(state="uncertain", why=uncertain)
    if locked is not None or pin.status != "approved" or shown.boards is None:
        return None
    held = shown.boards.why_held(pin)
    return None if held is None else PostingState(state="held", why=held)


def _held(pins: Iterable[ReviewPin]) -> list[HeldPins]:
    slots: dict[str, list[datetime]] = {}
    for pin in pins:
        if pin.posting is not None and pin.posting.state == "held" and pin.slot_at is not None:
            slots.setdefault(pin.posting.why, []).append(pin.slot_at)
    return [HeldPins(why=why, pins=len(at), upload_by=min(at) - LEAD) for why, at in slots.items()]


def _unanswered(workspace: Workspace, week: PinWeek) -> list[UnansweredUploadView]:
    return [
        UnansweredUploadView(
            upload=found.upload.id,
            sent_at=found.upload.sent_at,
            pins=[AskedPin(id=pin.id, title=pin.title) for pin in found.pins],
        )
        for found in CsvUploads(workspace).waiting(week.id)
    ]


def _didnt_post(pin: ReviewPin) -> bool:
    """One refused before and sent again isn't known not to be there."""
    return pin.status in _TO_POST and pin.error is not None and pin.locked_reason is None


def _view_week(request: Request, week: PinWeek) -> PinWeekView:
    return _titled_week(request, week, _shown(request))


def _titled_week(request: Request, week: PinWeek, shown: _Shown) -> PinWeekView:
    pins = review.week_pins(app_state.workspace(request), week)
    held = {pin.slot_at: pin for pin in pins}
    slots = [
        WeekSlot(
            slot=n,
            at=at,
            pin=None if at not in held else _view_pin(app_state.services(request), held[at], shown),
        )
        for n, at in enumerate(week.slots, start=1)
    ]
    views = [slot.pin for slot in slots if slot.pin is not None]
    states = [pin.posting.state for pin in views if pin.posting is not None]
    return PinWeekView(
        id=week.id,
        status=week.status,
        thread_id=week.thread_id,
        ready_at=week.ready_at,
        timed_out=week.timed_out,
        needs_you=None if week.needs_you is None else week.needs_you.reason,
        unanswered=_unanswered(app_state.workspace(request), week),
        held=_held(views),
        uncertain=states.count("uncertain"),
        didnt_post=sum(_didnt_post(pin) for pin in views),
        slots=slots,
        empty=sum(slot.pin is None for slot in slots),
    )


@router.get("/weeks")
def active_weeks(request: Request, workspace: Shop) -> list[PinWeekView]:
    """Every week building, ready for review or posting, the earliest first."""
    shown = _shown(request)
    return [_titled_week(request, week, shown) for week in review.active_weeks(workspace)]


@router.get("/weeks/{week}")
def read_week(request: Request, workspace: Shop, week: date) -> PinWeekView:
    return _view_week(request, review.read_week(workspace, week))


@router.patch("/pins/{pin}")
def edit_pin(request: Request, workspace: Shop, pin: str, body: PinChanges) -> ReviewPin:
    """Approve, Skip, Undo, Remove; the wording, a variant's wording, the board."""
    now = datetime.now(UTC)
    changed = review.edit_pin(workspace, pin, body, now=now)
    return _view_pin(app_state.services(request), changed, _shown(request))


@router.post("/pins/{pin}/move")
def move_pin(request: Request, workspace: Shop, pin: str, body: MoveRequest) -> PinWeekView:
    """To an empty slot, or swapping with the slot's pin."""
    return _view_week(request, review.move_pin(workspace, pin, body.slot))


@router.post("/pins/{pin}/image")
def change_image(request: Request, services: App, pin: str, body: ImageChange) -> ReviewPin:
    """Another mockup, or artwork alone on a colour; the pin re-renders and waits for review."""
    changed = review.change_image(services.workspace, services.pin_renders, pin, body)
    return _view_pin(app_state.services(request), changed, _shown(request))


@router.post("/pins/{pin}/remake")
def remake_pin(request: Request, services: App, pin: str, body: RemakeRequest) -> ReviewPin:
    """A new AI model shot or flat lay: a ``remake`` turn to the week's agent; the pin shows
    Remaking… and waits for review again."""
    made = remakes.remake(services.workspace, services.pin_t3, pin, body, now=datetime.now(UTC))
    return _view_pin(app_state.services(request), made, _shown(request))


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
    return _view_pin(app_state.services(request), made, _shown(request))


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


@router.post("/weeks/{week}/unanswered")
def answer_upload(
    request: Request, workspace: Shop, week: date, body: posting.UploadAnswer
) -> PinWeekView:
    """The seller's word on one upload that may be on Pinterest: whether its pins are there."""
    return _view_week(request, posting.answer_upload(workspace, week, body, now=utc_now()))


@router.post("/pins/{pin}/retry")
def retry_pin(request: Request, workspace: Shop, pin: str) -> ReviewPin:
    """Try again on a pin Pinterest refused: approved again, for the next post turn."""
    return _view_pin(
        app_state.services(request), posting.retry_pin(workspace, pin), _shown(request)
    )


@router.post("/pins/{pin}/check")
def check_pin(request: Request, services: App, pin: str) -> ReviewPin:
    """Check again on a pin that wasn't on Pinterest: one more look, now."""
    found = checks.check_again(
        services.workspace, services.pinterest_connection, pin, now=datetime.now(UTC)
    )
    return _view_pin(services, found, _shown(request))


@router.post("/pins/{pin}/post-now")
def post_pin_now(request: Request, services: App, pin: str) -> ReviewPin:
    """Post an approved pin now: into the sandbox during Trial, or to Pinterest once Standard
    access is on (D6, ADR-0082)."""
    after = post_now(services.workspace, services.pinterest_connection, pin, clock=utc_now)
    return _view_pin(services, after, _shown(request))


@router.post("/pins/{pin}/posted")
def say_pin_posted(request: Request, services: App, pin: str, body: PostedAnswer) -> ReviewPin:
    """The seller's answer to ``ask_posted``: whether the pin is on Pinterest."""
    after = say_posted(
        services.workspace, pin, posted=body.posted, address=body.address, clock=utc_now
    )
    return _view_pin(services, after, _shown(request))


@router.get("/shadow-history")
def shadow_history(workspace: Shop) -> list[ShadowCopyView]:
    """Every copy the trial has owed so far, the latest slot first."""
    now = utc_now()
    copies = [copy for copy in trial_copies(workspace) if copy.slot_at <= now]
    return [
        ShadowCopyView(
            pin=copy.pin.id,
            title=copy.pin.title,
            slot_at=copy.slot_at,
            outcome=_outcome(copy),
            late_minutes=_minutes(copy.late_by),
            reason=copy.missed,
        )
        for copy in reversed(copies)
    ]


def _outcome(copy: ShadowCopy) -> CopyOutcome:
    if copy.state != "made":
        return copy.state
    if copy.finished_at is None:
        return "forgotten"
    if copy.by_hand:
        return "by_hand"
    if copy.late_by is not None:
        return "late"
    return "on_time" if copy.is_clean else "retried"


class ClicksBar(ApiModel):
    """One bar of Pin stats' chart: outbound clicks by pin type."""

    start: date
    """The day, or the week's Monday, which may be before ``from``."""
    app_made: int
    scenes: int
    videos: int
    pending: bool
    """Pinterest is still counting it."""


class StatsTiles(ApiModel):
    pins: int
    """Pins posted in the range."""
    impressions: int
    outbound_clicks: int
    saves: int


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
    connected: bool
    """Pinterest is signed in and hasn't refused the sign-in."""
    loading: bool
    """The app is reading Pinterest and has no numbers until it's done."""
    error: str | None
    """Why the last read failed; the next is within 30 minutes."""
    read_at: datetime | None
    posted: bool
    """Some pin was posted in the last 90 days."""
    tiles: StatsTiles | None
    """``None`` while the app holds no numbers; the lists below are empty then."""
    granularity: Granularity
    """A bar a day up to 31 days, else a bar a week."""
    series: list[ClicksBar]
    pending_days: list[date]
    """The range's days Pinterest is still counting; the totals include them."""
    estimated_days: list[date]
    """The range's days Pinterest gave an estimate for; the totals include them."""
    top: list[TopPin]


@router.get("/stats")
def read_stats(
    services: App,
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
) -> PinStatsView:
    """Pin stats for a range of days inside the last 90, as Pinterest counts them, UTC."""
    live = services.live_stats
    oldest = first_day(live.today())
    if min(start, end) < oldest:
        raise RefusedError(f"Pin stats go back {DAYS} days, to {oldest}.")
    pins = PinterestStore(services.workspace).pins_with(("posted",))
    read, status = live.numbers(), live.status()
    days = {} if read is None else read.pins
    found = pin_stats(pins, days, min(start, end), max(start, end))
    return PinStatsView(
        connected=status.connected,
        loading=read is None and status.loading,
        error=status.error,
        read_at=None if read is None else read.read_at,
        posted=any(day >= oldest for pin in pins if (day := posted_on(pin))),
        tiles=None
        if read is None
        else StatsTiles(
            pins=found.pins,
            impressions=found.impressions,
            outbound_clicks=found.outbound_clicks,
            saves=found.saves,
        ),
        granularity=found.granularity,
        series=[]
        if read is None
        else [ClicksBar(start=b.start, pending=b.pending, **b.clicks) for b in found.series],
        pending_days=found.pending_days,
        estimated_days=found.estimated_days,
        top=[_top_pin(services, pin, clicks) for pin, clicks in found.top],
    )


def _top_pin(services: Services, pin: Pin, clicks: int) -> TopPin:
    view = _view_pin(
        services, pin, _Shown({}, shadowing=False, overdue={})
    )  # for its image URL only: no titles needed
    return TopPin(
        id=pin.id,
        week_id=pin.week_id,
        title=pin.title,
        pattern=pin.pattern,
        clicks=clicks,
        image_url=view.picture_url,
    )
