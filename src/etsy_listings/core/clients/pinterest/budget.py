"""How many calls Pinterest has had from the app today: Trial access allows 1,000 a day
(ADR-0082)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime

from pydantic import BaseModel

from etsy_listings.core.clients.pinterest.models import PinterestBudgetSpentError
from etsy_listings.core.clients.pinterest.tokens import utcnow
from etsy_listings.core.workspace.sqlite import KV_PINTEREST_CALLS
from etsy_listings.core.workspace.state_kv import KvStore
from etsy_listings.core.workspace.workspace import Workspace

ANALYTICS_LIMIT = 900
"""Where analytics stop, so that upload checks and posting have the day's last 100 calls."""


class CallCount(BaseModel, extra="forbid", frozen=True):
    day: date
    count: int = 0


_STORE = KvStore(KV_PINTEREST_CALLS, CallCount, warn="counting today's calls from 0")


class DailyCalls:
    """One count for both environments, starting again at midnight UTC."""

    def __init__(self, workspace: Workspace, *, now: Callable[[], datetime] = utcnow) -> None:
        self._workspace = workspace
        self._now = now

    def today(self) -> int:
        return self._today(_STORE.read_or_none(self._workspace)).count

    def spend(self, calls: int = 1, *, limit: int | None = None) -> None:
        """Counts ``calls``, or refuses and counts nothing if that would pass ``limit``."""

        def counted(found: CallCount) -> CallCount:
            today = self._today(found)
            count = today.count + calls
            if limit is not None and count > limit:
                raise PinterestBudgetSpentError(
                    f"The app has made {today.count} of today's calls to Pinterest and stops "
                    f"reading stats at {limit}. The count starts again at midnight UTC."
                )
            return today.model_copy(update={"count": count})

        _STORE.update(self._workspace, lambda: self._today(None), counted)

    def _today(self, found: CallCount | None) -> CallCount:
        day = self._now().astimezone(UTC).date()
        return found if found is not None and found.day == day else CallCount(day=day)
