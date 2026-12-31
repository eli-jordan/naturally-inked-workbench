"""Every attempt at posting a pin, from before it is sent until its outcome is saved (ADR-0083).

Pinterest's Create Pin has no idempotency key, so a create whose answer never came may have made
the pin: what is about to be sent is on record before it goes."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import uuid4

from etsy_listings.core.clients.pinterest import ApiPin, Environment
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest.matching import SETTLE, Found, Match, Several
from etsy_listings.core.pinterest.model import Candidate, Dispatch, Pin, PinModel, as_sent
from etsy_listings.core.pinterest.store import pin_in, write_pin
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

AttemptKind = Literal["shadow", "post_now", "csv"]
type InTransaction = Callable[[sqlite3.Connection], None]

LOOKS_APART: Final = timedelta(seconds=30)
"""Pinterest lists a new pin within about 2 seconds, but one listing without it proves little."""
LOST_TRACK: Final = (
    "Pinterest was disconnected before the app knew whether this was posted. Look on Pinterest"
)


class ClaimedError(RefusedError):
    """Another poster has the pin, or nobody knows yet whether the last one posted it."""

    def __init__(self, pin_id: str) -> None:
        super().__init__(
            f"The app is still finding out whether Pinterest already has pin {pin_id}. "
            "Try again in a few minutes."
        )


class Attempt(PinModel):
    """One try at posting one pin in one environment, until its outcome is known."""

    id: str
    """Its own for good. Only this ends it."""
    environment: Environment
    kind: AttemptKind
    pin: Pin
    """What was sent. It is never written over the live pin."""
    claimed_at: datetime
    sent_at: datetime | None = None
    """When a create left for Pinterest; none has while it is unset."""
    board_id: str | None = None
    """The pin's board, once there is one: a create sent without it was the board's."""
    unanswered: str | None = None
    """Why nobody knows yet whether it was posted. A CSV's attempts don't say: its upload does."""
    upload: str | None = None
    """The CSV upload it is in, by its id."""
    before: tuple[str, ...] = ()
    """The pins like it that Pinterest listed just before the create, by Pinterest's id: none of
    them is what it made."""
    absent_at: datetime | None = None
    """When a listing of the sandbox first didn't have it."""
    review: str | None = None
    """Why only the seller can tell whether a real pin was posted. It isn't looked for again."""
    candidates: tuple[Candidate, ...] = ()
    """The pins it could be, when that is because there are several."""
    forgotten: bool = False
    """Its sign-in was given up: of a copy it made, only the id is kept."""

    @property
    def dispatch(self) -> Dispatch:
        """What tells its pin from others like it, once the attempt is over."""
        return Dispatch(
            sent_at=self.sent_at or self.claimed_at, board_id=self.board_id, before=self.before
        )

    def is_unsettled(self, now: datetime) -> bool:
        """A create whose poster has gone, whether it heard no answer or the app stopped before
        one came, and that the app can still look for."""
        if self.kind == "csv" or self.review is not None:
            return False
        return self.unanswered is not None or now >= self.dispatch.sent_at + SETTLE


@dataclass(frozen=True)
class Made:
    pin: ApiPin


@dataclass(frozen=True)
class NotMade:
    pass


@dataclass(frozen=True)
class NotYet:
    """One look without it, so it needs another."""


@dataclass(frozen=True)
class AskSeller:
    """One look without it, on a route that may not repeat."""


type Verdict = Made | Several | NotMade | NotYet | AskSeller


class PostingLedger:
    def __init__(self, workspace: Workspace) -> None:
        self._db = state_db(workspace)

    def attempt(
        self, kind: AttemptKind, environment: Environment, pin: Pin, *, now: datetime
    ) -> Attempt:
        """Takes the pin for one poster, or raises :class:`ClaimedError`."""
        attempt = Attempt(
            id=uuid4().hex, environment=environment, kind=kind, pin=pin, claimed_at=now
        )
        with self._db.write() as conn:
            _open(conn, attempt)
        return attempt

    def attempt_together(
        self, upload: str, pins: Sequence[Pin], *, now: datetime, also: InTransaction
    ) -> bool:
        """Every pin of a CSV and ``also``, or nothing when another poster has one of them."""
        try:
            with self._db.write() as conn:
                for pin in pins:
                    attempt = Attempt(
                        id=uuid4().hex,
                        environment=Environment.PRODUCTION,
                        kind="csv",
                        pin=pin,
                        claimed_at=now,
                        sent_at=now,
                        upload=upload,
                    )
                    _open(conn, attempt)
                also(conn)
        except ClaimedError:
            return False
        return True

    # -- what is known of it, saved before and after each call

    def listed(self, attempt: Attempt, like_it: Iterable[str]) -> Attempt:
        """The pins like it, by Pinterest's id, that are there before anything is sent."""
        return self._update(attempt, before=tuple(like_it))

    def sending(self, attempt: Attempt, *, now: datetime, board_id: str | None = None) -> Attempt:
        """Called before each create: the board's, then with ``board_id`` the pin's."""
        return self._update(attempt, sent_at=now, board_id=board_id)

    def unanswered(self, attempt: Attempt, why: str) -> Attempt:
        return self._update(attempt, unanswered=why)

    def ask_seller(
        self, attempt: Attempt, why: str, candidates: tuple[Candidate, ...] = ()
    ) -> Attempt:
        """The app looks no more: the seller says what became of it, and which of ``candidates`` it
        is."""
        return self._update(attempt, review=why, candidates=candidates)

    def judge(
        self,
        attempt: Attempt,
        match: Match,
        *,
        looked_at: datetime,
        may_repeat: bool,
    ) -> Verdict:
        """What became of a create without an answer. Only with ``may_repeat`` may the app decide
        by itself that a pin that was sent wasn't made: after a second listing without it,
        :data:`LOOKS_APART` after the first. ``looked_at``: when the listing that ``match``
        comes from was begun."""
        if attempt.sent_at is None:
            return NotMade()
        if isinstance(match, Found):
            return Made(match.pin)
        if isinstance(match, Several):
            return match
        if not may_repeat:
            # The pin itself never left while its board had no answer.
            return NotMade() if attempt.board_id is None else AskSeller()
        if attempt.absent_at is None:
            self._update(attempt, absent_at=looked_at)
            return NotYet()
        return NotMade() if looked_at >= attempt.absent_at + LOOKS_APART else NotYet()

    def _update(self, attempt: Attempt, **changes: object) -> Attempt:
        """``attempt`` as it is on record, changed: a disconnect meanwhile may have altered what
        becomes of it. One that has ended stays so."""
        with self._db.write() as conn:
            row = conn.execute(f"{_SELECT} WHERE {_THIS_ONE}", _key(attempt)).fetchone()
            held = attempt if row is None else Attempt.model_validate_json(row[0])
            changed = held.model_copy(update=changes)
            conn.execute(
                f"UPDATE pinterest_claims SET payload_json = ? WHERE {_THIS_ONE}",
                (changed.model_dump_json(), *_key(attempt)),
            )
        return changed

    # -- ending it

    def finish(self, attempt: Attempt, write: InTransaction) -> bool:
        """``write`` and the end of the attempt in one transaction. False, writing nothing, when
        this attempt has already ended."""
        with self._db.write() as conn:
            if not _end(conn, attempt):
                return False
            write(conn)
        return True

    def release(self, attempt: Attempt) -> bool:
        """Gives the pin up, with nothing to save of it."""
        return self.finish(attempt, lambda _conn: None)

    def finish_together(self, upload: str, pin_ids: Iterable[str], write: InTransaction) -> None:
        """``write``, and the end of what ``upload`` took of ``pin_ids``, in one transaction."""
        with self._db.write() as conn:
            conn.executemany(
                "DELETE FROM pinterest_claims WHERE environment = ? AND pin_id = ? "
                "AND json_extract(payload_json, '$.upload') = ?",
                [(Environment.PRODUCTION, pin_id, upload) for pin_id in pin_ids],
            )
            write(conn)

    # -- asking

    def open(self, environment: Environment, kind: AttemptKind | None = None) -> list[Attempt]:
        """The oldest first."""
        sql = f"{_SELECT} WHERE environment = ? ORDER BY rowid"
        found = self._db.records(Attempt, sql, environment)
        return [attempt for attempt in found if kind is None or attempt.kind == kind]

    def on(self, environment: Environment, pin_id: str) -> Attempt | None:
        sql = f"{_SELECT} WHERE environment = ? AND pin_id = ?"
        return self._db.record(Attempt, sql, environment, pin_id)


def save_outcome(conn: sqlite3.Connection, attempt: Attempt, change: Callable[[Pin], Pin]) -> None:
    """``change`` to the pin as it is now, with what Pinterest was sent: the pin may have lost its
    ids or its new board since the attempt began."""
    if (live := pin_in(conn, attempt.pin.id)) is not None:
        write_pin(conn, change(as_sent(live, attempt.pin)))


def forget_in(conn: sqlite3.Connection) -> None:
    """The creates whose outcome isn't known when a disconnect gives up their sign-in: of a copy
    only its id is kept once it is found, and a real pin is the seller's to look for."""
    conn.execute(
        "UPDATE pinterest_claims SET payload_json = "
        "json_set(payload_json, '$.forgotten', json('true')) WHERE environment = 'sandbox'"
    )
    # The review text of a live post, whose board and look-alikes were known by id.
    conn.execute(
        "UPDATE pinterest_claims SET payload_json = json_remove("
        "json_set(payload_json, '$.review', ?), '$.board_id', '$.before', "
        "'$.candidates') "
        "WHERE environment = 'production' AND "
        "json_extract(payload_json, '$.kind') = 'post_now'",
        (LOST_TRACK,),
    )


_SELECT: Final = "SELECT payload_json FROM pinterest_claims"
_THIS_ONE: Final = "environment = ? AND pin_id = ? AND json_extract(payload_json, '$.id') = ?"


def _key(attempt: Attempt) -> tuple[str, str, str]:
    return (attempt.environment, attempt.pin.id, attempt.id)


def _open(conn: sqlite3.Connection, attempt: Attempt) -> None:
    """Raises :class:`ClaimedError`, which rolls the transaction back, when the pin has one."""
    values = (attempt.environment, attempt.pin.id, attempt.model_dump_json())
    sql = (
        "INSERT INTO pinterest_claims (environment, pin_id, payload_json) VALUES (?, ?, ?) "
        "ON CONFLICT(environment, pin_id) DO NOTHING"
    )
    if conn.execute(sql, values).rowcount == 0:
        raise ClaimedError(attempt.pin.id)


def _end(conn: sqlite3.Connection, attempt: Attempt) -> bool:
    sql = f"DELETE FROM pinterest_claims WHERE {_THIS_ONE}"
    return conn.execute(sql, _key(attempt)).rowcount == 1
