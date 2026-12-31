"""Pinterest's numbers for the last 90 days, read once a day (D2, ADR-0082). They live in memory
and in one cache file; Pinterest's rules on keeping its data mean neither outlives a day."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final

from pydantic import AwareDatetime, BaseModel, ValidationError

from etsy_listings.core.application.pinterest.checks import (
    can_look_for_links,
    links_due,
    recover_links,
)
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.lookup import Lookup
from etsy_listings.core.clients.pinterest import (
    Environment,
    PinDay,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
    PinterestSignedOutError,
)
from etsy_listings.core.clock import utc_now
from etsy_listings.core.errors import INTERNAL_ERROR_MESSAGE, UserFacingError
from etsy_listings.core.pinterest import auth_state
from etsy_listings.core.pinterest.identity import AccountIdentity
from etsy_listings.core.pinterest.retention import delete_stats
from etsy_listings.core.pinterest.stats import first_day, posted_on, stats_day
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.atomic import write_bytes_atomic
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

KEEP: Final = timedelta(days=1)
READ_AGAIN: Final = timedelta(hours=23)
"""Before :data:`KEEP` runs out, so the numbers don't vanish while the next read takes its minutes
or has to try twice."""
RETRY: Final = timedelta(minutes=30)
NOT_FOUND: Final = 404


class StatsRead(BaseModel, extra="forbid", frozen=True):
    """One complete read, as the cache file holds it. Every number in it was read within a day of
    ``read_at``, under the production sign-in whose ``generation`` is ``sign_in``: once that has
    ended it counts for nothing, as numbers or as the start of another read."""

    sign_in: int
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
    ) -> None:
        self._workspace = workspace
        self._connection = connection
        self._now = now
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._held: StatsRead | None = None
        self._partial: StatsRead | None = None
        """The pins that did answer before the last read was cut short, which the next one goes
        on from: starting again each time could spend the day's calls and never end."""
        self._failure: _Failure | None = None
        self._reading = False
        self._asked = False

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

    def today(self) -> date:
        """The day Pinterest is counting now."""
        return stats_day(self._now())

    def numbers(self) -> StatsRead | None:
        """The last complete read, while it is less than a day old and its sign-in lasts."""
        with self._lock:
            return self._fresh_locked()

    def complete(self) -> StatsRead | None:
        """:meth:`numbers`, once they have every pin whose id is verified, and every other has been
        looked for since the seller signed in and isn't on Pinterest."""
        read = self.numbers()
        return read if read is not None and self._has_every_pin(read) else None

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
        """The seller signed in: the next :meth:`read_if_due` reads, and one under way for the
        sign-in before is dropped."""
        with self._lock:
            self._failure = None
            self._partial = None
            self._asked = True

    def forget(self) -> None:
        with self._lock:
            self._held = None
            self._partial = None
            self._failure = None
            self._delete_file_locked()

    def read_if_due(self) -> None:
        """The day's read, or, when a pin's id has been found since, that pin's numbers."""
        self.expire()
        if not self._connection.may_check(now=self._now()):
            return
        with self._lock:
            if self._is_waiting_locked():
                return
            base = self._base_locked()
            if base is self._held and not self._finds_more(base):
                return
            self._reading, self._asked = True, False
        client = self._connection.client(Environment.PRODUCTION)
        try:
            read = self._read(client, base)
            with client.committing():
                self._keep(read)
        except (_CutShortError, PinterestSignedOutError):
            with self._lock:
                self._delete_file_locked()
        except Exception as exc:
            self._failed(exc, base.sign_in)
            if not isinstance(exc, UserFacingError):
                raise
        finally:
            with self._lock:
                self._reading = False

    def _may_read(self) -> bool:
        return self._connection.can_read(Environment.PRODUCTION)

    def _is_waiting_locked(self) -> bool:
        return self._failure is not None and self._now() - self._failure.at < RETRY

    def _base_locked(self) -> StatsRead:
        """What to add the missing pins to: the numbers held, a read cut short today, or nothing."""
        now, today, sign_in = self._now(), self.today(), self._sign_in()
        held, partial = self._fresh_locked(), self._partial
        if held is not None and not self._asked and now - held.read_at < READ_AGAIN:
            return held
        if partial is not None and partial.sign_in == sign_in and partial.end == today:
            return partial
        return StatsRead(sign_in=sign_in, read_at=now, start=first_day(today), end=today, pins={})

    def _sign_in(self) -> int:
        return auth_state.read(self._workspace, Environment.PRODUCTION).generation

    def _has_every_pin(self, read: StatsRead) -> bool:
        return not links_due(self._workspace, now=self._now()) and not self._unread(read)

    def _finds_more(self, read: StatsRead) -> bool:
        """Than ``read`` has. A pin that can't be told yet is no reason to read each minute."""
        now = self._now()
        return can_look_for_links(self._workspace, self._connection, now=now) or bool(
            self._unread(read)
        )

    def _read(self, client: PinterestClient, base: StatsRead) -> StatsRead:
        # Pinterest refuses a day before the first, which the numbers held may start on.
        start = max(base.start, first_day(self.today()))
        pins = dict(base.pins)
        try:
            lookup = Lookup(self._workspace, self._connection, clock=self._now)
            recover_links(lookup)
            _refresh_exclusions(lookup)
            for pin_id in self._unread(base):
                self._check_wanted(base.sign_in)
                pins[pin_id] = _days(client, pin_id, start, base.end)
        finally:
            read = base.model_copy(update={"pins": pins})
            with self._lock:
                if self._sign_in() == base.sign_in:
                    self._partial = read
        return read

    def _unread(self, read: StatsRead) -> list[str]:
        """The ids of the pins posted in the days of ``read`` that it doesn't have."""
        store = PinterestStore(self._workspace)
        sandbox = AccountIdentity(self._workspace).sandbox_pin_ids()
        return [
            pin.verified_id
            for pin in store.pins_with(("posted",))
            if pin.verified_id
            and pin.verified_id not in sandbox
            and pin.verified_id not in read.pins
            and (day := posted_on(pin))
            and read.start <= day <= read.end
        ]

    def _check_wanted(self, sign_in: int) -> None:
        # A call without the token would tell the seller to sign in, just after they disconnected.
        signed_in = self._connection.has_token(Environment.PRODUCTION)
        if self._stopping.is_set() or self._sign_in() != sign_in or not signed_in:
            raise _CutShortError

    def _keep(self, read: StatsRead) -> None:
        with self._lock:
            if self._sign_in() != read.sign_in:
                return
            self._held = read
            self._partial = None
            self._failure = None
            path = self._workspace.pinterest_stats_file()
            write_bytes_atomic(path, read.model_dump_json().encode("utf-8"))

    def _failed(self, exc: Exception, sign_in: int) -> None:
        reason = str(exc) if isinstance(exc, UserFacingError) else INTERNAL_ERROR_MESSAGE
        with self._lock:
            if self._sign_in() == sign_in:  # or a new one would wait for the old one's failure
                self._failure = _Failure(self._now(), reason)
            self._delete_file_locked()

    def _fresh_locked(self) -> StatsRead | None:
        held = self._held
        if held is None or held.sign_in != self._sign_in():
            return None
        return held if self._now() - held.read_at < KEEP else None

    def _drop_old_locked(self) -> None:
        if self._partial is not None and self._now() - self._partial.read_at >= KEEP:
            self._partial = None
        if self._fresh_locked() is None:
            self._held = None
            self._delete_file_locked()

    def _delete_file_locked(self) -> None:
        delete_stats(self._workspace)


def _refresh_exclusions(lookup: Lookup) -> None:
    """Before the numbers are read. They are asked for verified ids alone, so a sandbox that can't
    be listed is no reason to go without."""
    try:
        lookup.fresh_sandbox()
    except (PinterestError, PinterestAuthError) as exc:
        _log.warning("couldn't list the sandbox before reading the numbers: %s", exc)


def _days(client: PinterestClient, pin_id: str, start: date, end: date) -> tuple[PinDay, ...]:
    """The pin's days; none for a pin deleted on Pinterest, which would fail every read."""
    try:
        return tuple(client.pin_analytics(pin_id, start, end))
    except PinterestError as exc:
        if exc.status == NOT_FOUND:
            return ()
        raise
