"""Auto-adjust after Monday's read-back (technical design, *Auto-adjust*), from the numbers
:class:`LiveStats` holds."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from etsy_listings.core.application.pinterest.config import read_pinterest
from etsy_listings.core.application.pinterest.live_stats import LiveStats, StatsRead
from etsy_listings.core.pinterest.adjust import (
    WINDOW,
    AutoValues,
    Measured,
    Reasons,
    Standing,
    adjust,
    explain,
    measured,
    mix_shares,
    read_auto,
    write_auto,
)
from etsy_listings.core.pinterest.model import Pin
from etsy_listings.core.pinterest.stats import clicks_since, stats_day
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace


def adjust_if_due(workspace: Workspace, live: LiveStats) -> None:
    """Auto-adjust, once for each finished read-back, as soon as every pin it counts has its
    numbers in memory. When more pins turn up later, that read-back's answer is worked out again
    from where the values stood before it."""
    read = live.complete()
    if read is None:
        return
    store = PinterestStore(workspace)
    done = [w.readback.sent_at for w in store.weeks() if w.readback and w.readback.done_at]
    if not done:
        return
    at, auto = max(done), read_auto(workspace)
    counted = _measured(store.pins_with(("posted",)), read, at)
    if auto is None or auto.at < at:
        start = _standing(workspace, auto)
    elif auto.before is not None and {pin.id for pin, _ in counted} - set(auto.pins):
        start = _standing(workspace, auto.before)
    else:
        return
    write_auto(workspace, adjust(counted, start, now=at))


def automatic(workspace: Workspace, live: LiveStats) -> tuple[AutoValues, Reasons] | None:
    """The values and why, in numbers while the app holds them."""
    auto = read_auto(workspace)
    if auto is None:
        return None
    read = live.complete()
    if read is None:
        return auto, explain(auto, None)
    pins = PinterestStore(workspace).pins_with(("posted",))
    return auto, explain(auto, _measured(pins, read, auto.at))


def _measured(pins: Sequence[Pin], read: StatsRead, at: datetime) -> Measured:
    return measured(pins, clicks_since(pins, read.pins, stats_day(at - WINDOW)), at=at)


def _standing(workspace: Workspace, automatic: Standing | None) -> Standing:
    """Where each value stands: the last automatic one while auto is on, else the hand-set one."""
    settings = read_pinterest(workspace).model
    per_week = settings.schedule.pins_per_week
    scenes = min(settings.mix.scenes_per_week, per_week)
    hand_mix = mix_shares(
        scenes=scenes,
        videos=min(settings.mix.videos_per_week, per_week - scenes),
        per_week=per_week,
    )
    return Standing(
        shares=automatic.shares if automatic and settings.balance.auto else settings.balance.shares,
        mix=automatic.mix if automatic and settings.mix.auto else hand_mix,
    )
