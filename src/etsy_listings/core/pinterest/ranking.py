"""Listing and pin-type rankings for the weekly brief (D3, ADR-0082; technical design, *The brief:
rankings, not numbers*): thirds by what each posted pin earned, never Pinterest numbers."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Final, Literal

from etsy_listings.core.clients.pinterest import PinDay
from etsy_listings.core.pinterest.adjust import TYPE_OF, WINDOW
from etsy_listings.core.pinterest.model import Pin
from etsy_listings.core.pinterest.stats import DAYS, DaysByPin

Rank = Literal["strong", "average", "weak", "unknown"]
LISTING_PINS: Final = 2
LISTING_WINDOW: Final = timedelta(days=DAYS)
"""A pinned listing rests 4 weeks, so it is pinned every fifth week at most: 8 weeks never hold
more than two of its pins, and only the whole 90 days hold two often enough to rank."""
TYPE_PINS: Final = 3
"""Fewer pins with data than these, in :data:`LISTING_WINDOW` or :data:`WINDOW`, stay
``unknown``."""
PIN_TYPES: Final = ("app_made", "scenes", "videos")

type _Score = tuple[Fraction, Fraction]


@dataclass(frozen=True)
class Rankings:
    """Each listing and pin type's tier for the weekly agent."""

    listings: Mapping[str, Rank]
    types: Mapping[str, Rank]

    def for_listing(self, listing_name: str) -> Rank:
        return self.listings.get(listing_name, "unknown")


def rank_pins(pins: Sequence[Pin], read: DaysByPin, *, now: datetime) -> Rankings:
    """Scores posted pins that have data in ``read`` by outbound clicks per pin, with saves per
    pin as the tie-break: listings over 90 days, pin types over 8 weeks."""
    listed = _measured(pins, read, now - LISTING_WINDOW)
    typed = _measured(pins, read, now - WINDOW)
    by_listing = _thirds(_scores(listed, lambda pin: pin.listing_name, LISTING_PINS))
    by_type = _thirds(_scores(typed, lambda pin: TYPE_OF[pin.pattern], TYPE_PINS))
    return Rankings(
        listings=by_listing,
        types={kind: by_type.get(kind, "unknown") for kind in PIN_TYPES},
    )


def _measured(
    pins: Sequence[Pin], read: DaysByPin, since: datetime
) -> list[tuple[Pin, Sequence[PinDay]]]:
    return [
        (pin, days)
        for pin in pins
        if pin.status == "posted"
        and pin.went_up_at is not None
        and pin.went_up_at >= since
        and pin.pinterest_id is not None
        and (days := read.get(pin.pinterest_id))
    ]


def _scores(
    counted: Sequence[tuple[Pin, Sequence[PinDay]]], key_of: Callable[[Pin], str], fewest: int
) -> dict[str, _Score]:
    clicks: dict[str, int] = defaultdict(int)
    saves: dict[str, int] = defaultdict(int)
    counts: dict[str, int] = defaultdict(int)
    for pin, days in counted:
        key = key_of(pin)
        counts[key] += 1
        clicks[key] += sum(day.outbound_clicks for day in days)
        saves[key] += sum(day.saves for day in days)
    return {
        key: (Fraction(clicks[key], count), Fraction(saves[key], count))
        for key, count in counts.items()
        if count >= fewest
    }


def _thirds(scores: Mapping[str, _Score]) -> dict[str, Rank]:
    """Top third ``strong``, bottom third ``weak``, middle ``average``. Tied scores share the
    midrank of their span so alphabetical order never splits a tie."""
    total = len(scores)
    if not total:
        return {}
    by_score: dict[_Score, list[str]] = defaultdict(list)
    for key, score in scores.items():
        by_score[score].append(key)
    cut = 0 if total == 1 else (total + 1) // 3
    ranked: dict[str, Rank] = {}
    index = 0
    for score in sorted(by_score, reverse=True):
        group = by_score[score]
        band = _band(index, len(group), total, cut)
        for key in group:
            ranked[key] = band
        index += len(group)
    return ranked


def _band(index: int, size: int, total: int, cut: int) -> Rank:
    twice_mid = 2 * index + size - 1
    if twice_mid <= 2 * cut - 2:
        return "strong"
    if twice_mid >= 2 * (total - cut):
        return "weak"
    return "average"
