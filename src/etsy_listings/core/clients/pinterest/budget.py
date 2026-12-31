"""How many calls Pinterest has had from the app today, and when the next may leave: Trial access
allows 1,000 a day, and each kind of call so many a minute (ADR-0082)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final, Literal

from pydantic import AwareDatetime, BaseModel

from etsy_listings.core.clients.pinterest.models import PinterestBudgetSpentError
from etsy_listings.core.clients.pinterest.tokens import utcnow
from etsy_listings.core.workspace.sqlite import KV_PINTEREST_CALLS
from etsy_listings.core.workspace.state_kv import KvStore
from etsy_listings.core.workspace.workspace import Workspace

CallKind = Literal["analytics", "read", "write"]
"""Pinterest's ``org_analytics``, ``org_read`` and ``org_write``. Buying a token is a write."""


@dataclass(frozen=True)
class _Limit:
    daily: int
    """The day's calls, of every kind, at which this kind stops."""
    apart: timedelta
    """Between two calls of this kind, which keeps them under Pinterest's limit a minute."""


LIMITS: Final[dict[CallKind, _Limit]] = {
    # The later a kind stops, the more it matters: stats leave 250 calls for the checks and
    # posting, and the checks leave 50 for posting and the sign-ins.
    "analytics": _Limit(700, timedelta(seconds=1.1)),  # 60 a minute
    "read": _Limit(900, timedelta(seconds=0.07)),  # 1,000 a minute
    "write": _Limit(950, timedelta(seconds=0.7)),  # 100 a minute
}
_LONGEST_QUEUE: Final = timedelta(minutes=1)
"""A turn further off than this was given before the PC's clock went back."""


class CallCount(BaseModel, extra="forbid", frozen=True):
    day: date
    count: int = 0
    next_at: dict[CallKind, AwareDatetime] = {}


_STORE = KvStore(KV_PINTEREST_CALLS, CallCount, warn="counting today's calls from 0")


class DailyCalls:
    """One count for both environments and every process, starting again at midnight UTC."""

    def __init__(
        self,
        workspace: Workspace,
        *,
        now: Callable[[], datetime] = utcnow,
        pause: Callable[[float], object] = time.sleep,
    ) -> None:
        self._workspace = workspace
        self._now = now
        self._pause = pause

    def today(self) -> int:
        return self._today(_STORE.read_or_none(self._workspace)).count

    def take(self, kind: CallKind) -> None:
        """Before each request that leaves, a repeated one too: counts it and waits for its turn,
        or refuses and counts nothing once the day has had ``kind``'s limit."""
        now, limit = self._now(), LIMITS[kind]

        def taken(found: CallCount) -> CallCount:
            today = self._today(found)
            if today.count >= limit.daily:
                raise PinterestBudgetSpentError(_spent(kind, today.count))
            due = today.next_at.get(kind, now)
            turn = max(now, due) if due - now <= _LONGEST_QUEUE else now
            next_at = {**today.next_at, kind: turn + limit.apart}
            return today.model_copy(update={"count": today.count + 1, "next_at": next_at})

        count = _STORE.update(self._workspace, lambda: self._today(None), taken)
        wait = (count.next_at[kind] - limit.apart - now).total_seconds()
        if wait > 0:
            self._pause(wait)

    def _today(self, found: CallCount | None) -> CallCount:
        day = self._now().astimezone(UTC).date()
        if found is None or found.day == day:
            return found or CallCount(day=day)
        return CallCount(day=day, next_at=found.next_at)


def _spent(kind: CallKind, count: int) -> str:
    stops = {
        "analytics": "stops reading stats",
        "read": "stops looking there",
        "write": "makes no more",
    }
    return (
        f"The app has made {count} of the 1,000 calls Pinterest takes in a day and "
        f"{stops[kind]}. The count starts again at midnight UTC."
    )
