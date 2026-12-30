"""Auto-adjust from clicks (technical design, *Auto-adjust*; spec, *Which listings get pinned*):
after each read-back the What to pin balance leans toward the reasons, and the mix toward the pin
types, whose pins posted in the last 8 weeks earned more outbound clicks a pin.

:func:`adjust` is pure over the pins and their clicks. ``kv_state`` keeps the shares it answers
(``KV_PINTEREST_AUTO``) and never a number of Pinterest's, which may not outlive a day
(ADR-0082): :func:`explain` works out why from the numbers held now. ``pinterest.yaml`` keeps only
the hand-set values."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from pydantic import BaseModel, Field, model_validator

from etsy_listings.core.config.pinterest import PinterestSettings, Shares
from etsy_listings.core.pinterest.model import REASON_ORDER, Pattern, Pin
from etsy_listings.core.pinterest.shortlist import largest_remainder
from etsy_listings.core.workspace.sqlite import KV_PINTEREST_AUTO
from etsy_listings.core.workspace.state_kv import KvStore
from etsy_listings.core.workspace.workspace import Workspace

WINDOW: Final = timedelta(weeks=8)
MIN_CLICKS: Final = 20
"""Fewer outbound clicks than this in :data:`WINDOW` moves nothing: too few to tell."""
MOST_MOVE: Final = 10
LOWEST, HIGHEST = 10, 70
"""Every share stays between these percentages (spec)."""
_WHOLE: Final = 100
SAME: Final = 1.1
"""A ratio of clicks a pin under this reads as about the same, not "1×"."""
_TYPES: Final = ("app_made", "scenes", "videos")
TYPE_OF: Final[dict[Pattern, str]] = {
    # The pin types the mix and Pin stats count by.
    "mockup": "app_made",
    "artwork": "app_made",
    "model": "scenes",
    "flatlay": "scenes",
    "video": "videos",
}
_NAMES: Final = {
    "seasonal": "seasonal pins",
    "new": "new listings",
    "best": "best sellers",
    "app_made": "app-made pins",
    "scenes": "AI scenes",
    "videos": "videos",
}


class MixShares(BaseModel, extra="forbid", frozen=True):
    """The mix as percentages, so it survives a change of pins per week."""

    app_made: int = Field(ge=0, le=100)
    scenes: int = Field(ge=0, le=100)
    videos: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def whole(self) -> MixShares:
        if self.app_made + self.scenes + self.videos != _WHOLE:
            raise ValueError("the mix's shares don't total 100%")
        return self


class Standing(BaseModel, extra="forbid", frozen=True):
    """A balance and a mix."""

    shares: Shares
    mix: MixShares


class AutoValues(Standing):
    """``KV_PINTEREST_AUTO``: the latest read-back's automatic balance and mix."""

    at: datetime
    enough: bool = True
    """There were clicks enough to move anything."""
    before: Standing | None = None
    """What they were moved from."""
    pins: tuple[str, ...] = ()
    """This app's ids of the pins that counted: when more of them can be read later, the same
    read-back is worked out again from ``before``."""


type Measured = Sequence[tuple[Pin, int]]
"""Pins that count, each with its outbound clicks."""


@dataclass(frozen=True)
class Reasons:
    """Why the automatic values are what they are, as Settings says it."""

    balance: str
    mix: str


_STORE = KvStore(KV_PINTEREST_AUTO, AutoValues, warn="using the hand-set values")


def read_auto(workspace: Workspace) -> AutoValues | None:
    return _STORE.read_or_none(workspace)


def write_auto(workspace: Workspace, values: AutoValues) -> None:
    _STORE.write(workspace, values, updated_at=values.at)


def measured(pins: Sequence[Pin], earned: Mapping[str, int], *, at: datetime) -> Measured:
    """The pins posted in the 8 weeks before the read-back at ``at``. ``earned`` is each pin's
    outbound clicks by its id; a pin without any there wasn't read."""
    return [
        (pin, earned[pin.id])
        for pin in pins
        if pin.status == "posted"
        and pin.went_up_at
        and at - WINDOW <= pin.went_up_at <= at
        and pin.id in earned
    ]


def adjust(counted: Measured, start: Standing, *, now: datetime) -> AutoValues:
    """The balance and mix after a read-back at ``now``, from where they stand (the last
    automatic values, else the hand-set ones). Each moves only on evidence of its own: a pin the
    seller chose has no reason, so it counts for the mix alone."""
    enough = sum(clicks for _, clicks in counted) >= MIN_CLICKS
    shares, mix = start.shares, start.mix
    if enough:
        shares = Shares.model_validate(_moved(shares.model_dump(), _by_reason(counted)))
        mix = MixShares.model_validate(_moved(mix.model_dump(), _by_type(counted)))
    return AutoValues(
        at=now,
        enough=enough,
        shares=shares,
        mix=mix,
        before=Standing(shares=start.shares, mix=start.mix),
        pins=tuple(sorted(pin.id for pin, _ in counted)),
    )


_TOO_FEW: Final = (
    f"Fewer than {MIN_CLICKS} outbound clicks in 8 weeks, which is too few to move anything"
)
_FROM_CLICKS: Final = "Set from the outbound clicks on the last 8 weeks' pins"
_NO_EVIDENCE: Final = "None of the clicks in 8 weeks were on pins that count here, so it stays"


def explain(auto: AutoValues, counted: Measured | None) -> Reasons:
    """``counted`` as :func:`measured` answers it for ``auto.at`` from the numbers held now, or
    ``None`` while none are."""
    if not auto.enough:
        return Reasons(_TOO_FEW, _TOO_FEW)
    if counted is None:
        return Reasons(_FROM_CLICKS, _FROM_CLICKS)
    return Reasons(
        balance=_reason(_by_reason(counted), REASON_ORDER), mix=_reason(_by_type(counted), _TYPES)
    )


def _by_reason(counted: Measured) -> dict[str, float]:
    return _per_pin(counted, lambda pin: pin.reasons.kinds)


def _by_type(counted: Measured) -> dict[str, float]:
    return _per_pin(counted, lambda pin: (TYPE_OF[pin.pattern],))


def _per_pin(counted: Measured, keys: Callable[[Pin], Sequence[str]]) -> dict[str, float]:
    """Clicks per pin for each key; a pin under two keys counts half to each, as half a pin."""
    clicks: dict[str, float] = {}
    pins: dict[str, float] = {}
    for pin, count in counted:
        held = keys(pin)
        for key in held:
            clicks[key] = clicks.get(key, 0) + count / len(held)
            pins[key] = pins.get(key, 0) + 1 / len(held)
    return {key: clicks[key] / pins[key] for key in clicks}


def _moved(current: Mapping[str, int], per_pin: Mapping[str, float]) -> dict[str, int]:
    """Each share toward its key's part of the clicks per pin, by at most 10 points, then kept
    within 10–70 and at 100 in all. A key with no pins keeps its share as its target."""
    total = sum(per_pin.values())
    if total == 0:
        return dict(current)
    held = sum(current[k] for k in per_pin)
    target = {k: held * per_pin[k] / total if k in per_pin else current[k] for k in current}
    largest = max(abs(target[k] - current[k]) for k in current)
    # Scaling every move alike keeps the total at 100 while the largest moves 10.
    scale = min(1.0, MOST_MOVE / largest) if largest else 0.0
    want = {k: current[k] + (target[k] - current[k]) * scale for k in current}
    return _settled(want, _bounds(current))


def _bounds(current: Mapping[str, int]) -> dict[str, tuple[int, int]]:
    """Each share's range: within 10 points of where it stands and within 10–70."""
    bounds = {
        k: (
            max(LOWEST, min(share - MOST_MOVE, HIGHEST)),
            min(HIGHEST, max(share + MOST_MOVE, LOWEST)),
        )
        for k, share in current.items()
    }
    if sum(lo for lo, _ in bounds.values()) <= _WHOLE <= sum(hi for _, hi in bounds.values()):
        return bounds
    # A hand-set share far outside 10–70 can't get inside in one 10-point move.
    return dict.fromkeys(current, (LOWEST, HIGHEST))


def _settled(want: Mapping[str, float], bounds: Mapping[str, tuple[int, int]]) -> dict[str, int]:
    """Whole percentages within their bounds totalling 100: each point added or taken goes to
    the share furthest from what it wants."""
    shares = {k: min(max(round(v), bounds[k][0]), bounds[k][1]) for k, v in want.items()}
    while (gap := _WHOLE - sum(shares.values())) != 0:
        step = 1 if gap > 0 else -1
        room = [k for k in shares if bounds[k][0] <= shares[k] + step <= bounds[k][1]]
        key = max(room, key=lambda k: (want[k] - shares[k]) * step)
        shares[key] += step
    return shares


def _reason(per_pin: Mapping[str, float], order: Sequence[str]) -> str:
    """ "Seasonal pins earned 3× the clicks of best sellers in 8 weeks"."""
    ranked = sorted((k for k in order if k in per_pin), key=lambda k: -per_pin[k])
    if not ranked or per_pin[ranked[0]] == 0:
        return _NO_EVIDENCE
    top = ranked[0]
    head = _NAMES[top][0].upper() + _NAMES[top][1:]
    if len(ranked) == 1:
        return f"Only {_NAMES[top]} have clicks to compare in 8 weeks"
    bottom = ranked[-1]
    if per_pin[bottom] == 0:
        each = f"{per_pin[top]:.1f}".removesuffix(".0")
        return f"{head} earned {each} clicks a pin in 8 weeks; {_NAMES[bottom]} earned none"
    ratio = per_pin[top] / per_pin[bottom]
    if ratio < SAME:
        return f"{head} and {_NAMES[bottom]} earned about the same clicks a pin in 8 weeks"
    times = f"{ratio:.1f}".removesuffix(".0")
    return f"{head} earned {times}× the clicks of {_NAMES[bottom]} in 8 weeks"


def mix_shares(*, scenes: int, videos: int, per_week: int) -> MixShares:
    """The hand-set mix as percentages, largest remainders taking the rounding."""
    counts = {"app_made": per_week - scenes - videos, "scenes": scenes, "videos": videos}
    return MixShares.model_validate(largest_remainder(counts, per_week, 100))


def mix_slots(mix: MixShares, per_week: int) -> tuple[int, int]:
    """AI-scene and video slots of ``per_week``; at least one pin a week stays app-made."""
    slots = largest_remainder(mix.model_dump(), 100, per_week)
    if slots["app_made"] == 0:
        biggest = max(("scenes", "videos"), key=lambda k: slots[k])
        slots[biggest] -= 1
        slots["app_made"] = 1
    return slots["scenes"], slots["videos"]


def effective(settings: PinterestSettings, auto: AutoValues | None) -> PinterestSettings:
    """``settings`` with the automatic balance and mix wherever auto-adjust is on and a
    read-back has given them: what the shortlist and ``mix.json`` use."""
    if auto is None:
        return settings
    update: dict[str, object] = {}
    if settings.balance.auto:
        update["balance"] = settings.balance.model_copy(update={"shares": auto.shares})
    if settings.mix.auto:
        scenes, videos = mix_slots(auto.mix, settings.schedule.pins_per_week)
        update["mix"] = settings.mix.model_copy(
            update={"scenes_per_week": scenes, "videos_per_week": videos}
        )
    return settings.model_copy(update=update)
