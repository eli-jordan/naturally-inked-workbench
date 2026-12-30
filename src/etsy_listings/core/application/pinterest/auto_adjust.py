"""Auto-adjust after Monday's read-back (technical design, *Auto-adjust*), from the numbers
:class:`LiveStats` holds."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from etsy_listings.core.application.pinterest.config import read_pinterest
from etsy_listings.core.application.pinterest.live_stats import LiveStats, StatsRead
from etsy_listings.core.pinterest.adjust import WINDOW, adjust, mix_shares, read_auto, write_auto
from etsy_listings.core.pinterest.stats import clicks_since
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace


def adjust_if_due(workspace: Workspace, live: LiveStats) -> None:
    """Auto-adjust, once for each finished read-back, as soon as the numbers are in memory."""
    read = live.numbers()
    if read is None:
        return
    store = PinterestStore(workspace)
    done = [w.readback.sent_at for w in store.weeks() if w.readback and w.readback.done_at]
    auto = read_auto(workspace)
    if not done or (auto is not None and auto.at >= max(done)):
        return
    _run_adjust(workspace, store, read, live.zone(), max(done))


def _run_adjust(
    workspace: Workspace, store: PinterestStore, read: StatsRead, zone: ZoneInfo, now: datetime
) -> None:
    """Auto-adjust from where each value stands: the last automatic one while auto is on,
    else the hand-set one."""
    settings = read_pinterest(workspace).model
    auto = read_auto(workspace)
    per_week = settings.schedule.pins_per_week
    scenes = min(settings.mix.scenes_per_week, per_week)
    hand_mix = mix_shares(
        scenes=scenes,
        videos=min(settings.mix.videos_per_week, per_week - scenes),
        per_week=per_week,
    )
    shares = auto.shares if auto and settings.balance.auto else settings.balance.shares
    mix = auto.mix if auto and settings.mix.auto else hand_mix
    pins = store.pins_with(("posted",))
    earned = clicks_since(pins, read.pins, (now - WINDOW).astimezone(zone).date())
    write_auto(workspace, adjust(pins, earned, shares, mix, now=now))
