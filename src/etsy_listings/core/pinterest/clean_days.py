"""Whether shadow posting shows that the app can post by itself (spec, *Going live*)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from itertools import groupby
from typing import Final, Literal

from etsy_listings.core.pinterest.model import ShadowCopy
from etsy_listings.core.pinterest.slots import eastern_day

CLEAN_DAYS: Final = 3
"""How many posting days in a row the Standard request needs."""

DayOutcome = Literal["clean", "broken", "manual"]
"""``manual``: only the seller's own copies were made, which show nothing either way."""


@dataclass(frozen=True)
class CleanDays:
    count: int = 0
    """Days in a row, up to the latest, with every picture made by itself on time."""
    latest: date | None = None
    outcome: DayOutcome | None = None
    """The latest day's whose outcome is known."""


def clean_days(
    copies: Iterable[ShadowCopy], *, last_slots: Mapping[date, datetime], now: datetime
) -> CleanDays:
    """Give every copy owed, those still to come too, and each day's last slot, whatever is in it:
    a day counts only once all its slots have passed. One failure breaks the run at once."""
    counted = [c for c in copies if _day_of(c) <= eastern_day(now) and c.pin.pattern != "video"]
    counted.sort(key=lambda copy: copy.slot_at, reverse=True)
    count = 0
    latest: tuple[date, DayOutcome] | None = None
    for day, group in groupby(counted, key=_day_of):
        of_day = list(group)
        last = max(of_day[0].slot_at, last_slots.get(day, of_day[0].slot_at))
        outcome = _outcome(of_day, last, now)
        if outcome is None:
            continue
        latest = latest or (day, outcome)
        if outcome == "broken":
            break
        count += outcome == "clean"
    return CleanDays(count) if latest is None else CleanDays(count, *latest)


def _outcome(copies: list[ShadowCopy], last_slot: datetime, now: datetime) -> DayOutcome | None:
    """``None`` while the day may still go either way."""
    states = [_is_clean(copy, now) for copy in copies if not copy.by_hand]
    if False in states:
        return "broken"
    if None in states or now < last_slot:
        return None
    return "clean" if states else "manual"


def _day_of(copy: ShadowCopy) -> date:
    return eastern_day(copy.slot_at)


def _is_clean(copy: ShadowCopy, now: datetime) -> bool | None:
    """``None`` while it isn't known yet."""
    if copy.state == "waiting" and copy.missed is None and now <= copy.is_due_by:
        return None
    return copy.is_clean
