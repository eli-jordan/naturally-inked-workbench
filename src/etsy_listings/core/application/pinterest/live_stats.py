"""Pinterest's numbers for the last 90 days, read once a day (D2, ADR-0082). They live in memory
and in one cache file; Pinterest's rules on keeping its data mean neither outlives a day."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ValidationError

from etsy_listings.core.application.pinterest.config import read_pinterest
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.inventory import Production
from etsy_listings.core.clients.pinterest import (
    Environment,
    PinDay,
    PinterestClient,
    PinterestError,
    PinterestSignedOutError,
)
from etsy_listings.core.clock import utc_now
from etsy_listings.core.errors import INTERNAL_ERROR_MESSAGE, UserFacingError
from etsy_listings.core.pinterest.stats import first_day, posted_on
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.atomic import write_bytes_atomic
from etsy_listings.core.workspace.workspace import Workspace

KEEP: Final = timedelta(days=1)
READ_AGAIN: Final = timedelta(hours=23)
"""Before :data:`KEEP` runs out, so the numbers don't vanish while the next read takes its minutes
or has to try twice."""
RETRY: Final = timedelta(minutes=30)
CALL_GAP_SECONDS: Final = 1.1
"""Pinterest allows 60 analytics calls a minute."""
NOT_FOUND: Final = 404


class StatsRead(BaseModel, extra="forbid", frozen=True):
    """One complete read, as the cache file holds it."""

    read_at: AwareDatetime
    start: date
    end: date
    pins: dict[str, tuple[PinDay, ...]]
    """By Pinterest's own pin id."""


@dataclass(frozen=True)
class StatsStatus:
    connected: bool
    """The app may read: there is a production sign-in and Pinterest hasn't refused it."""
    loading: bool
    """No numbers yet, and a read is running or about to."""
    read_at: datetime | None
    pins: int
    error: str | None
    """Why the last read failed."""


@dataclass(frozen=True)
class _Failure:
    at: datetime
    reason: str


class _CutShortError(Exception):
    """The server is stopping, or the seller disconnected."""


class LiveStats:
    """The only reader and writer of the cache file."""

    def __init__(
        self,
        workspace: Workspace,
        connection: PinterestConnection,
        *,
        now: Callable[[], datetime] = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
        pause: Callable[[float], object] | None = None,
    ) -> None:
        self._workspace = workspace
        self._connection = connection
        self._now = now
        self._monotonic = monotonic
        self._stopping = threading.Event()
        self._pause = pause or self._stopping.wait
        self._lock = threading.Lock()
        self._held: StatsRead | None = None
        self._failure: _Failure | None = None
        self._reading = False
        self._asked = False
        self._forgotten = 0
        """How many times :meth:`forget` ran: a read begun before the last one is dropped."""

    def start(self) -> None:
        """Takes a cache file less than a day old, and deletes any other."""
        path = self._workspace.pinterest_stats_file()
        with self._lock:
            try:
                held = StatsRead.model_validate_json(path.read_bytes())
            except (OSError, ValidationError):
                held = None
            self._held = held
            self._drop_old_locked()

    def stop(self) -> None:
        self._stopping.set()

    def zone(self) -> ZoneInfo:
        """The Pinterest account's, whose days its numbers are counted in."""
        return ZoneInfo(read_pinterest(self._workspace).model.posting.account_time_zone)

    def today(self) -> date:
        return self._now().astimezone(self.zone()).date()

    def numbers(self) -> StatsRead | None:
        """The last complete read, while it is less than a day old."""
        with self._lock:
            return self._fresh_locked()

    def status(self) -> StatsStatus:
        connected = self._may_read()
        with self._lock:
            held = self._fresh_locked()
            waiting = connected and (self._reading or self._failure is None)
            return StatsStatus(
                connected=connected,
                loading=held is None and waiting,
                read_at=None if held is None else held.read_at,
                pins=0 if held is None else len(held.pins),
                error=None if self._failure is None else self._failure.reason,
            )

    def expire(self) -> None:
        """Drops the numbers and their file at a day old, or once the sign-in is gone."""
        if not self._connection.has_token(Environment.PRODUCTION):
            self.forget()
            return
        with self._lock:
            self._drop_old_locked()

    def refresh(self) -> None:
        """The seller signed in: the next :meth:`read_if_due` reads."""
        with self._lock:
            self._failure = None
            self._asked = True

    def forget(self) -> None:
        with self._lock:
            self._forgotten += 1
            self._held = None
            self._failure = None
            self._delete_file_locked()

    def read_if_due(self) -> None:
        self.expire()
        if not self._connection.may_check(now=self._now()):
            return
        with self._lock:
            if not self._due_locked():
                return
            self._reading, self._asked = True, False
            begun = self._forgotten
        client = self._connection.client(Environment.PRODUCTION)
        try:
            read = self._read(client, begun)
            with client.committing():
                self._keep(read, begun)
        except (_CutShortError, PinterestSignedOutError):
            with self._lock:
                self._delete_file_locked()
        except Exception as exc:
            self._failed(exc)
            if not isinstance(exc, UserFacingError):
                raise
        finally:
            with self._lock:
                self._reading = False

    def _may_read(self) -> bool:
        return self._connection.can_read(Environment.PRODUCTION)

    def _due_locked(self) -> bool:
        now = self._now()
        if self._failure is not None and now - self._failure.at < RETRY:
            return False
        return self._asked or self._held is None or now - self._held.read_at >= READ_AGAIN

    def _read(self, client: PinterestClient, begun: int) -> StatsRead:
        read_at, zone, today = self._now(), self.zone(), self.today()
        start = first_day(today)
        Production(self._workspace, self._connection, now=read_at).refresh_exclusions()
        pins: dict[str, tuple[PinDay, ...]] = {}
        next_call = self._monotonic()
        for pin_id in self._pins_since(start, zone):
            if (wait := next_call - self._monotonic()) > 0:
                self._pause(wait)
            self._check_wanted(begun)
            next_call = self._monotonic() + CALL_GAP_SECONDS
            pins[pin_id] = _days(client, pin_id, start, today)
        return StatsRead(read_at=read_at, start=start, end=today, pins=pins)

    def _pins_since(self, start: date, zone: ZoneInfo) -> list[str]:
        store = PinterestStore(self._workspace)
        sandbox = store.sandbox_pin_ids()
        return [
            pin.pinterest_id
            for pin in store.pins_with(("posted",))
            if pin.pinterest_id
            and pin.pinterest_id not in sandbox
            and (day := posted_on(pin, zone))
            and day >= start
        ]

    def _check_wanted(self, begun: int) -> None:
        # A call without the token would tell the seller to sign in, just after they disconnected.
        signed_in = self._connection.has_token(Environment.PRODUCTION)
        if self._stopping.is_set() or self._forgotten != begun or not signed_in:
            raise _CutShortError

    def _keep(self, read: StatsRead, begun: int) -> None:
        with self._lock:
            if self._forgotten != begun:
                return
            self._held = read
            self._failure = None
            path = self._workspace.pinterest_stats_file()
            write_bytes_atomic(path, read.model_dump_json().encode("utf-8"))

    def _failed(self, exc: Exception) -> None:
        reason = str(exc) if isinstance(exc, UserFacingError) else INTERNAL_ERROR_MESSAGE
        with self._lock:
            self._failure = _Failure(self._now(), reason)
            self._delete_file_locked()

    def _fresh_locked(self) -> StatsRead | None:
        held = self._held
        return held if held is not None and self._now() - held.read_at < KEEP else None

    def _drop_old_locked(self) -> None:
        if self._fresh_locked() is None:
            self._held = None
            self._delete_file_locked()

    def _delete_file_locked(self) -> None:
        self._workspace.pinterest_stats_file().unlink(missing_ok=True)


def _days(client: PinterestClient, pin_id: str, start: date, end: date) -> tuple[PinDay, ...]:
    """The pin's days; none for a pin deleted on Pinterest, which would fail every read."""
    try:
        return tuple(client.pin_analytics(pin_id, start, end))
    except PinterestError as exc:
        if exc.status == NOT_FOUND:
            return ()
        raise
