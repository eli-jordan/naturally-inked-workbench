"""Whether shadow posting shows that the app can post by itself (spec, *Going live*)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from itertools import groupby

from etsy_listings.core.pinterest.model import ShadowCopy
from etsy_listings.core.pinterest.slots import eastern_day


def clean_days(copies: Iterable[ShadowCopy], *, now: datetime) -> int:
    """How many posting days in a row, up to the latest, had every picture made by itself on
    time. A day without one, or with only the seller's own, neither counts nor breaks the run,
    and nor does the latest day while it still may end well."""
    counted = [
        copy
        for copy in copies
        if _day_of(copy) <= eastern_day(now) and copy.pin.pattern != "video" and not copy.by_hand
    ]
    counted.sort(key=lambda copy: copy.slot_at, reverse=True)
    streak = 0
    for _day, of_day in groupby(counted, key=_day_of):
        states = [_is_clean(copy, now) for copy in of_day]
        if False in states:
            break
        streak += None not in states
    return streak


def _day_of(copy: ShadowCopy) -> date:
    return eastern_day(copy.slot_at)


def _is_clean(copy: ShadowCopy, now: datetime) -> bool | None:
    """``None`` while it isn't known yet."""
    if copy.state == "waiting" and copy.missed is None and now <= copy.is_due_by:
        return None
    return copy.is_clean
