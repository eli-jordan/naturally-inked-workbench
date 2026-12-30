"""Pin stats from each pin's days (D2; technical design, *What reads the numbers*): totals, a bar
a day or a week, the top pins and the days Pinterest is still counting."""

from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

from etsy_listings.core.clients.pinterest import PinDay
from etsy_listings.core.pinterest.model import Pattern, Pin
from etsy_listings.core.pinterest.stats import Stats, pin_stats

from tests.support.pinterest import evening, make_pin
from tests.support.pinterest_stats import day

ZONE = ZoneInfo("America/New_York")
MONDAY = date(2026, 12, 7)
SUNDAY = date(2026, 12, 27)


def _pin(n: int, pattern: Pattern = "mockup", slot: date = MONDAY) -> Pin:
    return make_pin(
        n, status="posted", pattern=pattern, pinterest_id=f"pin-{n}", slot_at=evening(slot)
    )


PINS = [
    _pin(1),
    _pin(2, "video", MONDAY + timedelta(days=8)),
    _pin(3, "model", date(2026, 11, 30)),
]
DAYS = {
    "pin-1": [
        day(date(2026, 12, 6), 50, impressions=500),
        day(MONDAY, 2, impressions=100, saves=1),
        day(date(2026, 12, 14), 3, impressions=150, saves=2),
    ],
    "pin-2": [day(date(2026, 12, 14), 4), day(date(2026, 12, 26), 9, pending=True)],
    "pin-3": [day(SUNDAY, 1, pending=True, impressions=10)],
}


def _stats(start: date = MONDAY, end: date = SUNDAY, days: dict[str, list[PinDay]] = DAYS) -> Stats:
    return pin_stats(PINS, days, start, end, zone=ZONE)


def test_a_range_totals_only_its_own_days() -> None:
    found = _stats()

    assert (found.impressions, found.saves, found.outbound_clicks) == (260, 3, 19)
    # The pins posted in the range: the third went up the week before.
    assert found.pins == 2


def test_a_bar_a_day_splits_the_clicks_by_type_and_marks_pending_days() -> None:
    found = _stats()

    assert (found.granularity, len(found.series)) == ("day", 21)
    bars = {bar.start: (bar.clicks, bar.pending) for bar in found.series}
    assert bars[date(2026, 12, 14)] == ({"app_made": 3, "scenes": 0, "videos": 4}, False)
    assert bars[date(2026, 12, 8)] == ({"app_made": 0, "scenes": 0, "videos": 0}, False)
    assert bars[SUNDAY] == ({"app_made": 0, "scenes": 1, "videos": 0}, True)
    assert found.pending_days == [date(2026, 12, 26), SUNDAY]


def test_31_days_draw_daily_and_32_weekly_from_each_monday() -> None:
    end = SUNDAY

    assert _stats(end - timedelta(days=30), end).granularity == "day"
    weekly = _stats(end - timedelta(days=31), end)

    assert weekly.granularity == "week"
    # Nov 26 is a Thursday: its bar is that week's, with only the range's days in it.
    assert [bar.start for bar in weekly.series] == [
        date(2026, 11, 23) + timedelta(weeks=n) for n in range(5)
    ]
    assert [sum(bar.clicks.values()) for bar in weekly.series] == [0, 50, 2, 7, 10]
    assert [bar.pending for bar in weekly.series] == [False, False, False, False, True]


def test_the_top_5_pins_are_ranked_by_outbound_clicks() -> None:
    pins = [_pin(n) for n in range(1, 8)]
    days = {f"pin-{n}": [day(MONDAY, clicks)] for n, clicks in enumerate([3, 9, 0, 5, 5, 1, 2], 1)}

    found = pin_stats(pins, days, MONDAY, SUNDAY, zone=ZONE)

    assert [(pin.pinterest_id, clicks) for pin, clicks in found.top] == [
        ("pin-2", 9),
        ("pin-4", 5),
        ("pin-5", 5),
        ("pin-1", 3),
        ("pin-7", 2),
    ]
