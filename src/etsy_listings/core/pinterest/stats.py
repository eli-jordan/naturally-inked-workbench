"""Pin stats over a range of days, from each pin's daily numbers as Pinterest's API answers them
(D2, ADR-0082). Pinterest keeps 90 days, and so do these. Its days are UTC, whatever zone the
account is in."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Final, Literal

from etsy_listings.core.clients.pinterest import PinDay
from etsy_listings.core.pinterest.adjust import TYPE_OF
from etsy_listings.core.pinterest.model import Pin

DAYS: Final = 90
MOST_DAILY_BARS: Final = 31
"""A longer range draws a bar a week."""
TOP: Final = 5

Granularity = Literal["day", "week"]
DaysByPin = Mapping[str, Sequence[PinDay]]
"""By Pinterest's own pin id."""


@dataclass
class Totals:
    impressions: int = 0
    saves: int = 0
    pin_clicks: int = 0
    outbound_clicks: int = 0


@dataclass
class Bar:
    start: date
    """The day, or the week's Monday, which may be before the range."""
    clicks: dict[str, int] = field(
        default_factory=lambda: {"app_made": 0, "scenes": 0, "videos": 0}
    )
    pending: bool = False
    """Pinterest is still counting at least one of its days."""


@dataclass
class Stats(Totals):
    pins: int = 0
    """Pins posted in the range."""
    granularity: Granularity = "day"
    series: list[Bar] = field(default_factory=list)
    pending_days: list[date] = field(default_factory=list)
    estimated_days: list[date] = field(default_factory=list)
    """Days Pinterest answered with an estimate."""
    top: list[tuple[Pin, int]] = field(default_factory=list)
    """The pins with the most outbound clicks in the range, most first."""


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def stats_day(at: datetime) -> date:
    return at.astimezone(UTC).date()


def first_day(today: date) -> date:
    """The oldest day stats go back to."""
    return today - timedelta(days=DAYS - 1)


def posted_on(pin: Pin) -> date | None:
    if pin.status != "posted" or pin.went_up_at is None:
        return None
    return stats_day(pin.went_up_at)


def add_days(totals: Totals, days: Iterable[PinDay]) -> None:
    for day in days:
        totals.impressions += day.impressions
        totals.saves += day.saves
        totals.pin_clicks += day.pin_clicks
        totals.outbound_clicks += day.outbound_clicks


def clicks_since(pins: Sequence[Pin], read: DaysByPin, since: date) -> dict[str, int]:
    """Each read pin's outbound clicks from ``since`` on, by this app's pin id."""
    return {
        pin.id: _clicks(day for day in read[pin.pinterest_id] if day.date >= since)
        for pin in pins
        if pin.pinterest_id is not None and pin.pinterest_id in read
    }


def pin_stats(pins: Sequence[Pin], read: DaysByPin, start: date, end: date) -> Stats:
    """``pins`` over the days ``start`` to ``end``."""
    found = Stats(granularity=_granularity(start, end))
    bars = _empty_bars(start, end, found.granularity)
    earned: list[tuple[Pin, int]] = []
    pending: set[date] = set()
    estimated: set[date] = set()
    for pin in pins:
        days = _within(read.get(pin.pinterest_id or "", ()), start, end)
        add_days(found, days)
        _add_clicks(bars, pin, days, found.granularity)
        pending.update(day.date for day in days if day.is_pending)
        estimated.update(day.date for day in days if day.is_estimate)
        earned.append((pin, _clicks(days)))
    found.pins = sum(_posted_within(pin, start, end) for pin in pins)
    found.series = list(bars.values())
    found.pending_days = sorted(pending)
    found.estimated_days = sorted(estimated)
    found.top = _top(earned)
    return found


def _clicks(days: Iterable[PinDay]) -> int:
    return sum(day.outbound_clicks for day in days)


def _within(days: Iterable[PinDay], start: date, end: date) -> list[PinDay]:
    return [day for day in days if start <= day.date <= end]


def _posted_within(pin: Pin, start: date, end: date) -> bool:
    posted = posted_on(pin)
    return posted is not None and start <= posted <= end


def _top(earned: Sequence[tuple[Pin, int]]) -> list[tuple[Pin, int]]:
    ranked = sorted(earned, key=lambda item: (-item[1], item[0].id))
    return [(pin, clicks) for pin, clicks in ranked[:TOP] if clicks > 0]


def _granularity(start: date, end: date) -> Granularity:
    return "day" if (end - start).days < MOST_DAILY_BARS else "week"


def _bar_of(day: date, granularity: Granularity) -> date:
    return day if granularity == "day" else monday(day)


def _empty_bars(start: date, end: date, granularity: Granularity) -> dict[date, Bar]:
    each = (start + timedelta(days=n) for n in range((end - start).days + 1))
    return {bar: Bar(bar) for bar in (_bar_of(day, granularity) for day in each)}


def _add_clicks(
    bars: Mapping[date, Bar], pin: Pin, days: Sequence[PinDay], granularity: Granularity
) -> None:
    for day in days:
        bar = bars[_bar_of(day.date, granularity)]
        bar.clicks[TYPE_OF[pin.pattern]] += day.outbound_clicks
        bar.pending = bar.pending or day.is_pending
