"""``core/pinterest/occasions.py``: each occasion's day for a year, its active window, whether a
pin week is in season, and which listings match it (technical design, *Occasions and
matching*)."""

from __future__ import annotations

from datetime import date

import pytest

from etsy_listings.core.config.pinterest import Occasion
from etsy_listings.core.pinterest.occasions import (
    ListingText,
    in_season,
    matches,
    next_occurrence,
    occurrence,
)

Rule = dict[str, object]
EASTER: Rule = {"kind": "easter"}
MOTHERS_DAY: Rule = {"kind": "nth_weekday", "month": 5, "weekday": "sun", "n": 2}
THANKSGIVING: Rule = {"kind": "nth_weekday", "month": 11, "weekday": "thu", "n": 4}
BLACK_FRIDAY: Rule = {**THANKSGIVING, "offset_days": 1}
MEMORIAL_DAY: Rule = {"kind": "nth_weekday", "month": 5, "weekday": "mon", "n": -1}
NYE: Rule = {"kind": "fixed", "month": 12, "day": 31}
VALENTINES: Rule = {"kind": "fixed", "month": 2, "day": 14}
BLACK_HISTORY: Rule = {"kind": "month", "month": 2}


def _occasion(rule: Rule, lead_days: int = 30, **fields: object) -> Occasion:
    return Occasion.model_validate(
        {"id": "o", "name": "O", "rule": rule, "lead_days": lead_days, **fields}
    )


@pytest.mark.parametrize(
    ("rule", "days"),
    [
        (EASTER, [date(2027, 3, 28), date(2028, 4, 16)]),
        (MOTHERS_DAY, [date(2027, 5, 9), date(2028, 5, 14)]),
        (THANKSGIVING, [date(2027, 11, 25), date(2028, 11, 23)]),
        (BLACK_FRIDAY, [date(2027, 11, 26), date(2028, 11, 24)]),
        (MEMORIAL_DAY, [date(2027, 5, 31), date(2028, 5, 29)]),
        (VALENTINES, [date(2027, 2, 14), date(2028, 2, 14)]),
    ],
)
def test_each_rule_s_day_in_2027_and_2028(rule: Rule, days: list[date]) -> None:
    assert [occurrence(_occasion(rule), day.year).day for day in days] == days


def test_an_occasion_is_active_from_its_lead_until_its_last_day() -> None:
    valentines = occurrence(_occasion(VALENTINES, 45), 2027)
    # A leap year: the month's window ends on February 29.
    month = occurrence(_occasion(BLACK_HISTORY, 30), 2028)

    assert (valentines.start, valentines.day) == (date(2026, 12, 31), date(2027, 2, 14))
    assert (month.start, month.first, month.day) == (
        date(2028, 1, 2),
        date(2028, 2, 1),
        date(2028, 2, 29),
    )


@pytest.mark.parametrize(
    ("rule", "lead_days", "week", "window"),
    [
        # The pin week of Monday 2026-12-28 runs to Sunday 2027-01-03, across the year end.
        (NYE, 30, date(2026, 12, 28), (date(2026, 12, 1), date(2026, 12, 31))),
        (NYE, 30, date(2027, 1, 4), None),
        # The window opens on Sunday 2027-12-26, that week's last day.
        (NYE, 5, date(2027, 12, 20), (date(2027, 12, 26), date(2027, 12, 31))),
        (NYE, 5, date(2027, 12, 13), None),
        # Valentine's Day 2027 is Sunday 2027-02-14, its week's last day.
        (VALENTINES, 0, date(2027, 2, 8), (date(2027, 2, 14), date(2027, 2, 14))),
        (VALENTINES, 0, date(2027, 2, 15), None),
        # Next year's window opens on New Year's Eve.
        (VALENTINES, 45, date(2026, 12, 28), (date(2026, 12, 31), date(2027, 2, 14))),
        (BLACK_HISTORY, 30, date(2027, 2, 22), (date(2027, 1, 2), date(2027, 2, 28))),
        (BLACK_HISTORY, 30, date(2027, 3, 1), None),
    ],
)
def test_a_week_that_touches_an_occasion_s_window_is_in_season(
    rule: Rule, lead_days: int, week: date, window: tuple[date, date] | None
) -> None:
    found = in_season(_occasion(rule, lead_days), week)

    assert (found and (found.start, found.day)) == window


def test_the_next_occurrence_is_this_years_until_its_day_has_passed() -> None:
    valentines = _occasion(VALENTINES, 60)

    assert next_occurrence(valentines, date(2026, 2, 14)).day == date(2026, 2, 14)
    assert next_occurrence(valentines, date(2026, 2, 15)).day == date(2027, 2, 14)


SHOP = (
    ListingText("canyon-sunset", "Grand Canyon Sunset Tee", ("canyon", "hiking"), "Artistic"),
    ListingText("nye-2027", "Cheers to 2027 Shirt", ("NYE party", "new year"), None),
    ListingText("party-tee", "Happy New Year Party Shirt", (), "New Years Eve"),
    ListingText("space-cat", "Space Cat Tee", ("cat", "galaxy"), "Geek Humor"),
)
BY_SECTION, BY_KEYWORD = {"sections": ("New Years Eve",)}, {"keywords": ("nye",)}


@pytest.mark.parametrize(
    ("fields", "matched"),
    [
        (BY_SECTION, {"party-tee": "Section New Years Eve"}),
        # A keyword is a whole word: "nye" inside "canyon" must not match.
        (BY_KEYWORD, {"nye-2027": "Keyword nye"}),
        # A keyword of two words matches a title in any case.
        (
            {"keywords": ("NEW YEAR",)},
            {"nye-2027": "Keyword NEW YEAR", "party-tee": "Keyword NEW YEAR"},
        ),
        (
            {**BY_KEYWORD, "always": ("space-cat",)},
            {"nye-2027": "Keyword nye", "space-cat": "Always"},
        ),
        ({**BY_SECTION, **BY_KEYWORD, "never": ("party-tee",)}, {"nye-2027": "Keyword nye"}),
        ({"always": ("space-cat",), "never": ("space-cat",)}, {}),
    ],
)
def test_the_listings_an_occasion_matches_and_why(
    fields: dict[str, object], matched: dict[str, str]
) -> None:
    found = matches(_occasion(NYE, **fields), SHOP)

    assert {match.listing.name: match.reason for match in found} == matched
