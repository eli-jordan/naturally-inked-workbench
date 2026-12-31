"""What shadow posting has shown so far (spec, *Going live*): of the days ``pinterest.yaml`` set it
to run, in and after them."""

from __future__ import annotations

from datetime import date, datetime

from etsy_listings.core.application.pinterest.config import read_shadow
from etsy_listings.core.pinterest.clean_days import CleanDays, clean_days
from etsy_listings.core.pinterest.model import ShadowCopy
from etsy_listings.core.pinterest.shadow_copies import ShadowCopies
from etsy_listings.core.pinterest.slots import eastern_day
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace


def trial_copies(workspace: Workspace) -> list[ShadowCopy]:
    """Every copy owed or done, the earliest slot first."""
    shadow = read_shadow(workspace)
    copies = ShadowCopies(workspace).all()
    return [copy for copy in copies if shadow.covers(eastern_day(copy.slot_at))]


def trial_clean_days(workspace: Workspace, now: datetime) -> CleanDays | None:
    """``None`` before the first copy is due."""
    copies = trial_copies(workspace)
    if not any(copy.slot_at <= now for copy in copies):
        return None
    last_slots: dict[date, datetime] = {}
    for week in PinterestStore(workspace).weeks():
        for slot in week.slots:
            day = eastern_day(slot)
            last_slots[day] = max(slot, last_slots.get(day, slot))
    return clean_days(copies, last_slots=last_slots, now=now)
