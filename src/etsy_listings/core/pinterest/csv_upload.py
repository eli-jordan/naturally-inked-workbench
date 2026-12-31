"""What became of each bulk CSV the agent was sent (pinterest-architecture technical design, *PR 3*;
ADR-0083): an upload is sending, then uploaded, unanswered or gone, and changes together with the
attempts at its pins and its week's post turn."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final, Literal

from etsy_listings.core.clients.pinterest import Environment
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest.ledger import Attempt, PostingLedger
from etsy_listings.core.pinterest.model import (
    NeedsYou,
    Pin,
    PinModel,
    PinWeek,
    Turn,
    as_sent,
    moved,
)
from etsy_listings.core.pinterest.store import PinterestStore, pin_in, write_pin, write_week
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

UploadState = Literal["sending", "unanswered", "uploaded"]

NOT_TAKEN: Final = "Pinterest didn't take it from the upload"
LEGACY: Final = "legacy-"
"""Starts the id of an upload whose agent was told none."""


class Upload(PinModel):
    """One post turn's CSV."""

    id: str
    """Its own for good, and in its CSV's name: the agent says by it how the upload went."""
    week_id: date
    csv: str
    """Workspace-relative."""
    sent_at: datetime
    pin_ids: tuple[str, ...]
    """The pins the post turn sent; once uploaded, those the agent uploaded."""
    state: UploadState = "sending"
    """``unanswered``: the turn ran out of time without saying whether it uploaded them. Only the
    seller, the agent's late word or the pins' own times settle it."""
    ended_at: datetime | None = None
    """When it was uploaded, or when its time ran out."""


@dataclass(frozen=True)
class UnansweredUpload:
    upload: Upload
    pins: tuple[Pin, ...]
    """Those still waiting for an answer, as they were sent."""


@dataclass(frozen=True)
class UploadRefusal:
    """An agent's callback is about no upload that waits for one."""

    why: str


@dataclass(frozen=True)
class Ended:
    upload: Upload
    scheduled: tuple[Pin, ...] = ()
    left_out: tuple[Pin, ...] = ()
    """The pins the agent said it couldn't upload, as they were before."""


class UploadOverError(RefusedError):
    def __init__(self) -> None:
        super().__init__("That upload isn't waiting for this answer any more")


class CsvUploads:
    def __init__(self, workspace: Workspace) -> None:
        self._db = state_db(workspace)
        self._store = PinterestStore(workspace)
        self._ledger = PostingLedger(workspace)

    def send_locked(
        self, week: PinWeek, upload: Upload, pins: Sequence[Pin], *, deadline: datetime
    ) -> bool:
        """The upload, its pins' attempts and the week's post turn, or nothing when another poster
        has one of the pins."""
        turn = Turn(kind="post", sent_at=upload.sent_at, deadline=deadline, upload=upload.id)

        def write(conn: sqlite3.Connection) -> None:
            write_week(conn, week.model_copy(update={"turn": turn}))
            _insert(conn, upload)

        return self._ledger.attempt_together(upload.id, pins, now=upload.sent_at, also=write)

    # -- how it ended

    def answered_locked(self, upload_id: str, pin_ids: Sequence[str], *, now: datetime) -> Ended:
        """The agent's word, late or not: ``pin_ids`` are on Pinterest's schedule, as the CSV had
        them, and the upload's other pins free with the reason."""
        upload = self._found(upload_id, "sending", "unanswered")
        week = self._week(upload)
        if _is_its_turn(week, upload):
            week = week.model_copy(update={"turn": None, "needs_you": None})
        return self._uploaded(upload, week, pin_ids, now)

    def failed_locked(self, upload_id: str, reason: str, *, now: datetime) -> Ended:
        """The agent said so, or T3 Code never took the turn. The upload is forgotten, and the week
        needs the seller unless a later turn is under way."""
        upload = self._found(upload_id, "sending", "unanswered")
        week = self._week(upload)
        if week.turn is None or _is_its_turn(week, upload):
            needs_you = NeedsYou(reason=reason, at=now)
            week = week.model_copy(update={"turn": None, "needs_you": needs_you})
        return self._gone(upload, week)

    def timed_out_locked(self, week_id: date, *, now: datetime) -> Upload | None:
        """Ends the week's post turn once it is past its deadline. Its pins may be on Pinterest, so
        their attempts stay open and they aren't uploaded again unless the seller says so."""
        week = self._store.week(week_id)
        if week is None or week.turn is None or not _is_overdue(week.turn, now):
            return None
        late = self.sending(week_id)
        if late is not None:
            late = late.model_copy(update={"state": "unanswered", "ended_at": now})
        with self._db.write() as conn:
            write_week(conn, week.model_copy(update={"turn": None}))
            if late is not None:
                _update(conn, late)
        return late

    def seller_says_locked(
        self, upload_id: str, pin_ids: Sequence[str], *, uploaded: bool, now: datetime
    ) -> Ended:
        """What the seller found on Pinterest of an upload nobody answered for."""
        upload = self._found(upload_id, "unanswered")
        week = self._week(upload)
        return self._uploaded(upload, week, pin_ids, now) if uploaded else self._gone(upload, week)

    def slots_passed_locked(self, week_id: date, *, now: datetime) -> tuple[Pin, ...]:
        """The pins whose time has come of every upload but the one under way, now scheduled: the
        publish check looks for them."""
        sending = self.sending(week_id)
        under_way = None if sending is None else sending.id
        due = [
            attempt
            for attempt in self._ledger.open(Environment.PRODUCTION, "csv")
            if attempt.pin.week_id == week_id
            and (under_way is None or attempt.upload != under_way)
            and _has_come(attempt.pin.slot_at, now)
        ]
        return tuple(pin for attempt in due if (pin := self._slot_passed(attempt)) is not None)

    def _slot_passed(self, attempt: Attempt) -> Pin | None:
        scheduled: list[Pin] = []
        self._ledger.finish(
            attempt, lambda conn: scheduled.extend(_schedule(conn, attempt.pin.id, attempt.pin))
        )
        return scheduled[0] if scheduled else None

    def _uploaded(
        self, upload: Upload, week: PinWeek, pin_ids: Sequence[str], now: datetime
    ) -> Ended:
        changes = {"pin_ids": tuple(pin_ids), "state": "uploaded", "ended_at": now}
        done = upload.model_copy(update=changes)
        sent = {attempt.pin.id: attempt.pin for attempt in self._attempts(upload.id)}
        scheduled: list[Pin] = []
        left_out: list[Pin] = []

        def write(conn: sqlite3.Connection) -> None:
            write_week(conn, week)
            _update(conn, done)
            for pin_id in pin_ids:
                scheduled.extend(_schedule(conn, pin_id, sent.get(pin_id)))
            for pin_id in sorted(set(upload.pin_ids) - set(pin_ids)):
                left_out.extend(_leave_out(conn, pin_id))

        self._ledger.finish_together(upload.id, upload.pin_ids, write)
        return Ended(done, tuple(scheduled), tuple(left_out))

    def _gone(self, upload: Upload, week: PinWeek) -> Ended:
        def write(conn: sqlite3.Connection) -> None:
            write_week(conn, week)
            conn.execute("DELETE FROM pinterest_uploads WHERE id = ?", (upload.id,))

        self._ledger.finish_together(upload.id, upload.pin_ids, write)
        return Ended(upload)

    # -- asking

    def sending(self, week_id: date) -> Upload | None:
        """The one the week's post turn names."""
        week = self._store.week(week_id)
        if week is None or week.turn is None or week.turn.upload is None:
            return None
        return self._upload(week.turn.upload)

    def waiting(self, week_id: date) -> tuple[UnansweredUpload, ...]:
        """Those nobody has said the outcome of, the oldest first, with their pins still waiting
        for it."""
        found = (
            UnansweredUpload(upload, tuple(each.pin for each in self._attempts(upload.id)))
            for upload in self._of(week_id)
            if upload.state == "unanswered"
        )
        return tuple(each for each in found if each.pins)

    def named(self, week_id: date, upload_id: str | None) -> Upload | UploadRefusal:
        """The one an agent's callback is about, if nobody has said it was uploaded. Only an agent
        that was told no id goes without."""
        open_ = [upload for upload in self._of(week_id) if upload.state != "uploaded"]
        meant = [
            upload
            for upload in open_
            if (_is_legacy(upload) if upload_id is None else upload.id == upload_id)
        ]
        if meant:
            return meant[-1]
        told = [upload.id for upload in open_ if not _is_legacy(upload)]
        return UploadRefusal(_why_refused(upload_id, told))

    def state(self, upload_id: str) -> UploadState | None:
        upload = self._upload(upload_id)
        return None if upload is None else upload.state

    def last_unanswered_at(self, week_id: date) -> datetime | None:
        return self._last_ended(week_id, "unanswered")

    def last_uploaded_at(self, week_id: date) -> datetime | None:
        return self._last_ended(week_id, "uploaded")

    def _last_ended(self, week_id: date, state: UploadState) -> datetime | None:
        ended = (upload.ended_at for upload in self._of(week_id) if upload.state == state)
        return max((at for at in ended if at is not None), default=None)

    def _upload(self, upload_id: str) -> Upload | None:
        return self._db.record(Upload, f"{_SELECT} WHERE id = ?", upload_id)

    def _of(self, week_id: date) -> list[Upload]:
        sql = f"{_SELECT} WHERE week_id = ? ORDER BY rowid"
        return self._db.records(Upload, sql, week_id.isoformat())

    def _found(self, upload_id: str, *states: UploadState) -> Upload:
        upload = self._upload(upload_id)
        if upload is None or upload.state not in states:
            raise UploadOverError
        return upload

    def _week(self, upload: Upload) -> PinWeek:
        week = self._store.week(upload.week_id)
        assert week is not None  # the table's foreign key
        return week

    def _attempts(self, upload_id: str) -> list[Attempt]:
        attempts = self._ledger.open(Environment.PRODUCTION, "csv")
        return [attempt for attempt in attempts if attempt.upload == upload_id]


_SELECT: Final = "SELECT payload_json FROM pinterest_uploads"


def _why_refused(upload_id: str | None, open_: Sequence[str]) -> str:
    if not open_:
        return "no upload is waiting: the app sends a post turn first"
    named = "give --upload, from the turn's brief"
    if upload_id is not None:
        named = f"{upload_id} isn't waiting to hear how it went"
    return f"{named}: the week's open uploads are {', '.join(open_)}"


def _is_its_turn(week: PinWeek, upload: Upload) -> bool:
    """Only then does the upload's end change the turn: a later one may be under way."""
    return week.turn is not None and week.turn.upload == upload.id


def _is_overdue(turn: Turn, now: datetime) -> bool:
    return turn.kind == "post" and _has_come(turn.deadline, now)


def _has_come(at: datetime | None, now: datetime) -> bool:
    return at is not None and now >= at


def _is_legacy(upload: Upload) -> bool:
    return upload.id.startswith(LEGACY)


def _insert(conn: sqlite3.Connection, upload: Upload) -> None:
    conn.execute(
        "INSERT INTO pinterest_uploads (id, week_id, sent_at, state, payload_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            upload.id,
            upload.week_id.isoformat(),
            upload.sent_at.isoformat(),
            upload.state,
            upload.model_dump_json(),
        ),
    )


def _update(conn: sqlite3.Connection, upload: Upload) -> None:
    conn.execute(
        "UPDATE pinterest_uploads SET state = ?, payload_json = ? WHERE id = ?",
        (upload.state, upload.model_dump_json(), upload.id),
    )


def _schedule(conn: sqlite3.Connection, pin_id: str, sent: Pin | None) -> list[Pin]:
    """The pin as the CSV had it, or none when it is already past its time. It is there, so an
    earlier refusal doesn't stand."""
    live = pin_in(conn, pin_id)
    if live is None or live.status != "approved":
        return []
    pin = moved(as_sent(live, sent or live), "scheduled").model_copy(update={"error": None})
    write_pin(conn, pin)
    return [pin]


def _leave_out(conn: sqlite3.Connection, pin_id: str) -> list[Pin]:
    """The pin as it was, or none when nothing is to upload any more."""
    pin = pin_in(conn, pin_id)
    if pin is None or pin.status != "approved":
        return []
    write_pin(conn, pin.model_copy(update={"error": NOT_TAKEN}))
    return [pin]
