"""Pin weeks, pins, boards, SEO variants and the shortlist they're built from (technical design,
*Data model*). Code and records say "pin week", never "batch" (plan, P8).

A pin's status changes only through :func:`moved`, which follows the status diagram."""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta
from typing import Any, Final, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from etsy_listings.core.errors import RefusedError

PinStatus = Literal[
    "pending", "approved", "skipped", "uploading", "scheduled", "posted", "dropped", "removed"
]
WeekStatus = Literal["building", "ready", "running", "done"]
Pattern = Literal["model", "flatlay", "mockup", "artwork", "video"]
"""Model shot, flat lay, plain mockup, artwork alone, slideshow; the media type follows."""
ReasonKind = Literal["seasonal", "new", "best"]
REASON_ORDER: Final[tuple[ReasonKind, ...]] = ("seasonal", "best", "new")
"""Spare quota passes on in this order, and a listing with two reasons is taken under the first
(technical design, *The shortlist*)."""
TurnKind = Literal["build", "remake", "post"]
ScenePattern = Literal["model", "flatlay"]
"""The AI scenes: a model shot and a flat lay, each made in Kittl from the budget."""

_MOVES: Final[dict[PinStatus, frozenset[PinStatus]]] = {
    "pending": frozenset({"approved", "skipped", "dropped", "removed"}),
    "approved": frozenset({"pending", "uploading", "scheduled", "posted", "dropped", "removed"}),
    "skipped": frozenset({"pending"}),
    "uploading": frozenset({"scheduled", "approved"}),
    "scheduled": frozenset({"posted"}),
    "posted": frozenset(),
    "dropped": frozenset(),
    "removed": frozenset(),
}
"""The technical design's status diagram, from each status to where it may go."""


class IllegalPinMoveError(RefusedError):
    def __init__(self, pin_id: str, start: PinStatus, end: PinStatus) -> None:
        super().__init__(f"pin {pin_id} can't move from {start} to {end}")


class PinModel(BaseModel, extra="forbid", frozen=True):
    pass


def _without(record: Any, *keys: str) -> Any:
    """A saved record less the keys only older ones have, which the models would refuse."""
    if not isinstance(record, dict):
        return record
    return {key: value for key, value in record.items() if key not in keys}


class SeasonalOccasion(PinModel):
    id: str
    name: str
    day: date
    """The occasion's first day: the day itself, or a whole month's 1st."""
    days_until: int
    """From the pin week's Monday; 0 once the occasion has begun."""


class ShortlistReasons(PinModel):
    """Why a listing may be pinned: shown as "Why this pin"."""

    seasonal: tuple[SeasonalOccasion, ...] = ()
    """The in-season occasions it matches, nearest first."""
    created_at: datetime | None = None
    """Set when it was created on Etsy in the 60 days before the week."""
    units_sold: int = 0
    """Units sold in the last 90 days; a best seller from 1."""

    @property
    def kinds(self) -> tuple[ReasonKind, ...]:
        held = {
            "seasonal": bool(self.seasonal),
            "new": self.created_at is not None,
            "best": self.units_sold > 0,
        }
        return tuple(kind for kind in REASON_ORDER if held[kind])


class SeoVariant(PinModel):
    id: str
    title: str = Field(max_length=100)
    description: str = Field(max_length=500)
    keywords: tuple[str, ...] = ()
    created_at: datetime
    used_at: datetime | None = None


class ShortlistEntry(PinModel):
    listing_name: str
    etsy_id: int
    title: str
    tags: tuple[str, ...] = ()
    section: str | None = None
    taken_as: ReasonKind
    """The reason whose quota took it."""
    reasons: ShortlistReasons
    mockups: tuple[str, ...] = ()
    """Its gallery images that exist, workspace-relative: what ``pin add --mockup`` takes."""
    design: str | None = None
    """Its design file, workspace-relative, for artwork alone; ``None`` for a custom listing."""
    variants: tuple[SeoVariant, ...] = ()
    """Its unused SEO variants."""
    needs_variants: bool = False
    """It has no unused variant: the agent writes new ones with the ``pinterest-seo`` skill
    before pinning it (plan, PR 12)."""


class Shortlist(PinModel):
    quotas: dict[ReasonKind, int] = Field(default_factory=dict)
    """Slots per reason after spill-over."""
    entries: tuple[ShortlistEntry, ...] = ()
    """By reason in :data:`REASON_ORDER`, each in its ranking."""


class MockupSource(PinModel):
    mockup: str
    """A gallery image of the listing, workspace-relative."""


class ArtworkSource(PinModel):
    artwork: str
    """The listing's design file, workspace-relative."""
    colour: str


class SceneSource(PinModel):
    scene: str
    prompt: str


class SlidesSource(PinModel):
    slides: tuple[str, ...]


PinSource = MockupSource | ArtworkSource | SceneSource | SlidesSource


class PinMedia(PinModel):
    file: str | None = None
    """Under ``.state/pinterest/<week>/media/``."""
    cover: str | None = None
    """A video's first slide."""
    render: Literal["pending", "done", "failed"] = "pending"
    render_error: str | None = None


class Remaking(PinModel):
    """The seller asked for a new AI scene and its remake turn went to the week's thread; the
    pin shows "Remaking…" until the agent's ``pin replace`` or ``turn failed``."""

    pattern: ScenePattern
    prompt: str
    """The seller's Edit prompt, as the turn gave it."""
    sent_at: datetime
    deadline: datetime | None = None


UnsureReason = Literal["sandbox_unread", "board_unknown", "went_up_late"]


class Unsure(PinModel):
    """Pinterest has a pin like this one, but the app can't tell whether it is this one: neither
    posted nor known to be missing."""

    reason: UnsureReason
    """``sandbox_unread``: it may be a test copy, and the sandbox can't be read.
    ``board_unknown``: the account's list of boards doesn't have its board. ``went_up_late``: only
    the seller can tell."""
    text: str
    looks: int = 1
    retry_at: datetime | None = None
    """When it is looked for again; ``None`` when no look would tell."""
    sandbox_signed_in: bool = False
    """At the last look. A sign-in since then is worth a look at once."""


class Candidate(PinModel):
    """A pin on Pinterest that may be the one posted."""

    id: str
    created_at: datetime | None = None


class Dispatch(PinModel):
    """What the app knew when it sent a pin to which Pinterest gave no answer. It is kept until
    the pin's id is known, as only this tells the pin from others like it."""

    sent_at: datetime
    board_id: str | None = None
    before: tuple[str, ...] = ()
    """The pins like it that were there already, by Pinterest's id."""
    candidates: tuple[Candidate, ...] = ()
    """Those it may have become, when there are several: the seller picks."""
    chosen: str | None = None
    """The one the seller picked or pasted, by Pinterest's id. No other is taken for the pin."""


class Pin(PinModel):
    id: str
    """``<week>-<n>``."""
    week_id: date
    slot_at: datetime | None
    """US Eastern; ``None`` once removed."""
    listing_name: str
    status: PinStatus
    pattern: Pattern
    source: PinSource
    shows_model: bool = False
    """A person is in its picture or, in a slideshow, in any of them."""
    media: PinMedia = PinMedia()
    reasons: ShortlistReasons = ShortlistReasons()
    title: str
    description: str
    variant_id: str | None = None
    """``None`` after a hand edit."""
    board: str
    new_board: bool = False
    """Until the board is one of the account's boards."""
    link: str | None = None
    pinterest_id: str | None = None
    id_verified: bool = False
    """``pinterest_id`` is the real pin's: Pinterest gave it when the pin was made, or the account
    lists it on one of its own boards. One saved before the app told them apart, or that the
    seller pasted, may be a sandbox copy's."""
    url: str | None = None
    error: str | None = None
    """Why it didn't post, or why it was missed: only once the app knows that it isn't there."""
    unsure: Unsure | None = None
    checks: int = 0
    """How many of the looks for it on Pinterest, from its slot time, didn't find it."""
    checked_again_at: datetime | None = None
    """When the seller's last Check again didn't find it either."""
    approved_at: datetime | None = None
    """The seller's latest approval: a post turn waits 10 minutes after the week's last one."""
    posted_early: bool = False
    """Published ahead of its slot through Post now after Standard access (D6, ADR-0082)."""
    published_at: datetime | None = None
    """When Post now published it; ``None`` for a pin that went up at its slot."""
    dispatch: Dispatch | None = None
    history: tuple[PinSource, ...] = ()
    """Replaced sources, so remakes count against the scene budget."""
    remaking: Remaking | None = None

    @property
    def verified_id(self) -> str | None:
        """The only id to ask Pinterest's numbers for, or to count them by."""
        return self.pinterest_id if self.id_verified else None

    @property
    def went_up_at(self) -> datetime | None:
        """When it was published, once it is ``posted``."""
        return self.published_at or self.slot_at

    @property
    def revision(self) -> str:
        """Changes with anything Pinterest would be sent, but not with the pin's day."""
        sent = self.model_dump_json(include=_SENT)
        return hashlib.sha256(sent.encode()).hexdigest()[:16]


_SENT: Final = {
    "listing_name",
    "pattern",
    "source",
    "shows_model",
    "media",
    "title",
    "description",
    "board",
    "link",
}


def as_sent(live: Pin, sent: Pin) -> Pin:
    """``live`` with what Pinterest was sent of ``sent``, an earlier copy of it."""
    return live.model_copy(update={field: getattr(sent, field) for field in _SENT})


def moved(pin: Pin, status: PinStatus) -> Pin:
    """``pin`` at ``status``, or :class:`IllegalPinMoveError` off the status diagram."""
    if status not in _MOVES[pin.status]:
        raise IllegalPinMoveError(pin.id, pin.status, status)
    return pin.model_copy(update={"status": status})


class Turn(PinModel):
    """The message in flight in the week's thread."""

    kind: TurnKind
    sent_at: datetime
    deadline: datetime | None = None


class Upload(PinModel):
    """One post turn's CSV."""

    id: str | None = None
    """Its own for good, and in its CSV's name: the agent says by it how the upload went. ``None``
    for one sent before uploads had it."""
    csv: str
    """Workspace-relative."""
    sent_at: datetime
    pin_ids: tuple[str, ...]
    """The pins the post turn sent; once uploaded, those the agent uploaded."""
    uploaded_at: datetime | None = None
    unanswered_at: datetime | None = None
    """When the turn ran out of time without saying whether it uploaded them. Only the seller, the
    agent's late word or the pins' own times settle it."""

    @model_validator(mode="before")
    @classmethod
    def _saved_with_its_checks(cls, record: Any) -> Any:
        return _without(record, "verify_due", "checks", "verified_at")


class NeedsYou(PinModel):
    """A post turn that failed: shown on the week until a turn ends well."""

    reason: str
    at: datetime


class Readback(PinModel):
    """Monday's read of the account's boards and pins: once each Monday, so it is kept until
    next Monday's."""

    on: date
    """The Monday it is for."""
    sent_at: datetime
    done_at: datetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _saved_as_a_turn(cls, record: Any) -> Any:
        return _without(record, "error")


class PinWeek(PinModel):
    id: date
    """The week's Monday."""
    status: WeekStatus
    thread_id: str | None = None
    created_at: datetime
    slots: tuple[datetime, ...] = ()
    """US Eastern, in order; slot ``n`` is ``slots[n - 1]``."""
    shortlist: Shortlist = Shortlist()
    turn: Turn | None = None
    ready_at: datetime | None = None
    timed_out: bool = False
    uploads: tuple[Upload, ...] = ()
    reminder_sent_at: datetime | None = None
    needs_you: NeedsYou | None = None
    readback: Readback | None = None

    @model_validator(mode="before")
    @classmethod
    def _saved_during_a_verify_turn(cls, record: Any) -> Any:
        turn = record.get("turn") if isinstance(record, dict) else None
        verifying = isinstance(turn, dict) and turn.get("kind") == "verify"
        return _without(record, "turn") if verifying else record


SandboxKind = Literal["shadow", "post_now"]
SandboxOutcome = Literal["made", "failed", "skipped", "uncertain"]
"""``uncertain``: Pinterest didn't answer, and several pins there could be the copy."""


class SandboxTest(PinModel):
    """A pin's copy in Pinterest's sandbox, or why there is none."""

    id: str
    """``<pin id>-<n>``."""
    pin_id: str
    kind: SandboxKind
    """Made at the pin's slot time, or by the seller."""
    created_at: datetime
    status: SandboxOutcome
    sandbox_pin_id: str | None = None
    """Pinterest's own."""
    board: str
    error: str | None = None
    """Why it wasn't made."""
    sent: dict[str, Any] | None = None
    """What Pinterest took, less the picture."""
    slot_at: datetime | None = None
    """A shadow copy's time to be made, which ``created_at`` may be long after."""
    revision: str | None = None
    """The :attr:`Pin.revision` it is a copy of."""

    @property
    def late_by(self) -> timedelta | None:
        """How long after its slot the app made it, when that was late."""
        if self.kind != "shadow" or self.slot_at is None:
            return None
        return _late(self.slot_at, self.created_at)


SHADOW_TOLERANCE: Final = timedelta(minutes=5)
"""A shadow copy made within this of its slot is on time: the job runs once a minute and the
picture takes a while to send."""


def _late(slot_at: datetime, at: datetime) -> timedelta | None:
    return None if at <= slot_at + SHADOW_TOLERANCE else at - slot_at


class ShadowCopy(PinModel):
    """The one copy shadow posting owes an approved pin, from its approval until it is made or
    refused (ADR-0082)."""

    pin: Pin
    """As the seller approved it, without what Pinterest later said of it: this outlives a
    disconnect."""
    slot_at: datetime
    state: Literal["waiting", "made", "failed", "skipped", "uncertain"] = "waiting"
    finished_at: datetime | None = None
    by_hand: bool = False
    """The seller's Post now had already made it."""
    missed: str | None = None
    """Why the first try, or its time, passed without a copy; kept once a later try works."""

    @field_validator("pin")
    @classmethod
    def _seller_s_own(cls, pin: Pin) -> Pin:
        return pin.model_copy(update={"pinterest_id": None, "id_verified": False, "url": None})

    @property
    def is_due_by(self) -> datetime:
        return self.slot_at + SHADOW_TOLERANCE

    @property
    def is_clean(self) -> bool:
        """The app made it by itself, first time, at its slot."""
        if self.state != "made" or self.by_hand or self.missed is not None:
            return False
        return self.late_by is None

    @property
    def late_by(self) -> timedelta | None:
        """How long after its slot the app made it, when that was late."""
        return None if self.finished_at is None else _late(self.slot_at, self.finished_at)


class Board(PinModel):
    name: str
    id: str | None = None
    """Pinterest's own, once the app has seen the board there."""
    vouched: bool = False
    """The account's own, known by name only: the agent saw it there before the app read the API,
    or the app had told it from the sandbox's before a disconnect."""
    url: str | None = None
    seen_at: datetime | None = None


def same_words(one: str, other: str) -> bool:
    """Equal but for case and spacing, as Pinterest may show a title or board name."""
    return " ".join(one.casefold().split()) == " ".join(other.casefold().split())
