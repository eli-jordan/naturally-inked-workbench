"""``core/pinterest/shortlist.py``: which listings a pin week may use, why, in what order, and
how many of each reason (technical design, *The shortlist*; spec, *Which listings get
pinned*)."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from itertools import chain
from typing import Any

import pytest

from etsy_listings.core.config.pinterest import (
    BalanceSettings,
    Occasion,
    PinterestSettings,
    ScheduleSettings,
    Shares,
)
from etsy_listings.core.pinterest.model import SeasonalOccasion, Shortlist
from etsy_listings.core.pinterest.occasions import ListingText
from etsy_listings.core.pinterest.shortlist import Candidate, build_shortlist, quotas
from etsy_listings.core.pinterest.signals import ListingSignals
from etsy_listings.core.pinterest.slots import EASTERN

WEEK = date(2026, 12, 7)
MONDAY = datetime(2026, 12, 7, tzinfo=EASTERN)


def _occasion(name: str, rule: dict[str, object], lead_days: int, keyword: str) -> Occasion:
    given = {"id": keyword, "name": name, "rule": rule, "lead_days": lead_days}
    return Occasion.model_validate({**given, "keywords": [keyword]})


OCCASIONS = (
    _occasion("Christmas", {"kind": "fixed", "month": 12, "day": 25}, 60, "christmas"),
    _occasion("New Year's Eve", {"kind": "fixed", "month": 12, "day": 31}, 30, "nye"),
    _occasion("Easter", {"kind": "easter"}, 30, "easter"),
)
EVEN = Shares(seasonal=34, new=33, best=33)

_ids = iter(range(4_600_000_000, 4_700_000_000))


def _candidate(
    name: str, *, title: str = "Plain tee", deployed: bool = True, age: int = 400, **signals: Any
) -> Candidate:
    """A listing created ``age`` days before the week."""
    created = MONDAY.astimezone(UTC) - timedelta(days=age)
    given = {"etsy_id": next(_ids) if deployed else None, "active": deployed, **signals}
    return Candidate(
        ListingText(name=name, title=title, tags=(), section=None),
        ListingSignals(created_at=created, **given),
    )


def _sold(name: str, units: int, **signals: Any) -> Candidate:
    return _candidate(name, units_sold=units, **signals)


def _christmas(name: str, **signals: Any) -> Candidate:
    return _candidate(name, title="Christmas tee", **signals)


def _shortlist(
    *candidates: Candidate,
    slots: int = 7,
    shares: Shares = EVEN,
    last_pinned: dict[str, datetime] | None = None,
) -> Shortlist:
    settings = PinterestSettings(
        schedule=ScheduleSettings(pins_per_week=slots),
        balance=BalanceSettings(auto=False, shares=shares),
        occasions=OCCASIONS,
    )
    return build_shortlist(WEEK, settings, candidates, last_pinned or {})


def _names(shortlist: Shortlist) -> list[str]:
    return [entry.listing_name for entry in shortlist.entries]


def test_quotas_round_by_the_largest_remainder_and_a_tie_goes_to_the_earlier_reason() -> None:
    assert quotas(7, Shares(seasonal=45, new=35, best=20)) == {"seasonal": 3, "best": 1, "new": 3}
    assert quotas(3, Shares()) == {"seasonal": 2, "best": 1, "new": 0}


def test_only_active_deployed_listings_not_pinned_in_the_last_28_days_are_eligible() -> None:
    evening = MONDAY + timedelta(hours=20)

    shortlist = _shortlist(
        _sold("inactive", 5, active=False),
        _sold("undeployed", 5, deployed=False),
        _sold("pinned-27-days-ago", 5),
        _sold("pinned-29-days-ago", 5),
        last_pinned={
            "pinned-27-days-ago": evening - timedelta(days=27),
            "pinned-29-days-ago": evening - timedelta(days=29),
        },
    )

    assert _names(shortlist) == ["pinned-29-days-ago"]


def test_each_reason_and_its_detail() -> None:
    shortlist = _shortlist(
        _christmas("christmas-tree"),
        _candidate("fresh", age=59),
        _sold("seller", 2),
        _candidate("old-and-unsold", age=61),
        _candidate("easter-bunny", title="Easter bunny tee"),
    )

    by_name = {entry.listing_name: entry for entry in shortlist.entries}
    taken = {name: entry.taken_as for name, entry in by_name.items()}
    assert taken == {"christmas-tree": "seasonal", "fresh": "new", "seller": "best"}
    assert by_name["christmas-tree"].reasons.seasonal == (
        SeasonalOccasion(id="christmas", name="Christmas", day=date(2026, 12, 25), days_until=18),
    )
    assert by_name["fresh"].reasons.created_at == MONDAY.astimezone(UTC) - timedelta(days=59)
    assert by_name["seller"].reasons.units_sold == 2


def test_each_reason_ranks_its_listings() -> None:
    ranked = [
        _christmas("xmas-3", units_sold=3),
        _christmas("xmas-1", units_sold=1),
        _candidate("nye", title="NYE tee"),
        _sold("best-9", 9),
        _sold("best-3-many-views", 3, views=90),
        _sold("best-3-few-views", 3, views=10),
        _sold("best-1-faves", 1, views=5, favourites=9),
        _sold("best-1", 1, views=5),
        _candidate("new-2", age=2),
        _candidate("new-30", age=30),
    ]

    shortlist = _shortlist(*reversed(ranked), slots=5, shares=Shares(seasonal=60, new=20, best=20))

    assert _names(shortlist) == [candidate.listing.name for candidate in ranked]


def test_a_short_reason_passes_its_quota_on_seasonal_then_best_then_new() -> None:
    seasonal = [_christmas(f"xmas-{n}") for n in range(2)]
    best = [_sold(f"best-{n}", 10 - n) for n in range(10)]
    new = [_candidate(f"new-{n}", age=n + 1) for n in range(10)]

    shortlist = _shortlist(*seasonal, *best, *new, slots=5, shares=Shares())

    taken = Counter(entry.taken_as for entry in shortlist.entries)
    assert taken == {"seasonal": 2, "best": 10, "new": 3}
    assert shortlist.quotas == {"seasonal": 2, "best": 2, "new": 1}


def test_a_short_last_reason_passes_its_quota_back_round() -> None:
    best = [_sold(f"best-{n}", 20 - n) for n in range(20)]

    shortlist = _shortlist(*best, slots=4, shares=Shares(seasonal=10, new=80, best=10))

    assert len(shortlist.entries) == 12
    assert shortlist.quotas == {"seasonal": 0, "best": 4, "new": 0}


def test_a_listing_with_two_reasons_is_taken_once_under_the_first() -> None:
    [entry] = _shortlist(_christmas("xmas-seller", units_sold=4, age=3)).entries

    assert (entry.taken_as, entry.reasons.kinds) == ("seasonal", ("seasonal", "best", "new"))


@pytest.mark.parametrize("slots", [3, 7, 10])
def test_the_shortlist_holds_three_listings_a_slot(slots: int) -> None:
    kinds = [
        (_christmas(f"xmas-{n}"), _sold(f"best-{n}", n + 1), _candidate(f"new-{n}", age=n + 1))
        for n in range(40)
    ]

    names = _names(_shortlist(*chain(*kinds), slots=slots, shares=Shares()))

    assert len(names) == len(set(names)) == 3 * slots
