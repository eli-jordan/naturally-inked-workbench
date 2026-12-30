"""Posting a pin week by bulk CSV (technical design, *Posting*, *Notifications*, *Timed jobs*;
ADR-0079): the ``pinterest_turns`` job's post turns, the missed pins, the Sunday reminder, and
the agent's ``week uploaded``, which confirms the upload. ``checks`` then finds each pin on
Pinterest once its time comes (ADR-0082).

A post turn that fails, or that T3 Code won't take, sets the week's ``needs_you``: the page shows
its reason with Try again, and the job tries again by itself after
:data:`RETRY_AFTER`. An upload nobody answered for in time is apart from that: its pins may be on
Pinterest already, so they stay out of every later upload until the seller says about that one
upload what became of it (:func:`answer_upload`), or their time comes."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Final
from uuid import uuid4

from etsy_listings.core.application.pinterest.config import read_pinterest
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.inventory import (
    sign_ins,
    without_sandbox_boards_locked,
)
from etsy_listings.core.application.pinterest.locks import WEEK_LOCK, lock_reason
from etsy_listings.core.application.pinterest.weeks import (
    DIDNT_POST,
    FAILED_TITLES,
    AgentAnswer,
    FieldError,
    PinterestPushes,
    existing_pin,
    existing_week,
    host_words,
    pin_path,
    run_folder,
    turn_brief,
    turn_refusal,
    use_variant_locked,
)
from etsy_listings.core.clients.pinterest import Environment
from etsy_listings.core.clients.t3 import T3Client
from etsy_listings.core.config.pinterest import PinterestSettings
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest.bulk_csv import bulk_csv, pages_path
from etsy_listings.core.pinterest.csv_upload import (
    NOT_TAKEN,
    CsvUploads,
    Upload,
    UploadOverError,
    UploadRefusal,
)
from etsy_listings.core.pinterest.identity import AccountIdentity
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.model import (
    Pin,
    PinModel,
    PinStatus,
    PinWeek,
    moved,
)
from etsy_listings.core.pinterest.slots import EASTERN
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

LEAD: Final = timedelta(hours=3)
"""Pinterest can take about 2 hours to process a bulk CSV (spikes, S3), so a pin goes in an
upload only while its slot is more than 3 hours away."""
DEBOUNCE: Final = timedelta(minutes=10)
"""A run of approvals goes in one upload: the post turn waits this long after the last."""
RETRY_AFTER: Final = timedelta(minutes=30)
"""How long a failed post turn, or a pin Pinterest refused, waits before the job tries again by
itself, so an agent facing a signed-out Chrome isn't sent a turn every minute. Try again skips the
wait."""
SHOWN_AFTER: Final = timedelta(days=7)
"""How long after its slot a pin not found on Pinterest keeps its week on the page."""
_POSTING: Final = ("ready", "running")
TOO_LATE: Final = (
    "Less than 3 hours before its time: too late for Pinterest to schedule it from a CSV"
)
_NOT_APPROVED: Final = "Its time passed before it was approved"
_LATE: Final = (
    "The agent didn't say in time whether it uploaded {pins}, so they may be on Pinterest "
    "already. Check your scheduled pins there, then confirm on the Pinterest page."
)


class Uploaded(PinModel):
    pins: tuple[str, ...]
    """The pins the agent uploaded: all of the post turn's, or the ones it could."""
    upload: str | None = None
    """Which upload, as the turn's brief names it."""


class UploadAnswer(PinModel):
    """What the seller found on Pinterest for one upload nobody answered for."""

    upload: str
    pins: tuple[str, ...]
    """The pins the seller was asked about: the answer is for these and no others."""
    uploaded: bool
    """They are on Pinterest's schedule. Otherwise none is, and they go up again."""


@dataclass(frozen=True)
class Sending:
    """What sending a turn needs besides the week."""

    connection: PinterestConnection
    store: PinterestStore
    t3: T3Client
    pushes: PinterestPushes
    settings: PinterestSettings


# ---------------------------------------------------------------------------
# The job


def run_turns(
    workspace: Workspace,
    connection: PinterestConnection,
    t3: T3Client,
    pushes: PinterestPushes,
    *,
    now: datetime,
) -> None:
    """Every posting week's minute: its overdue turn, its pins' times, then its next turn and
    the reminder. A week that ended goes on while the outcome of an upload isn't known."""
    store = PinterestStore(workspace)
    settings = read_pinterest(workspace).model
    sending = Sending(connection, store, t3, pushes, settings)
    attempts = PostingLedger(workspace).open(Environment.PRODUCTION)
    going_up = {attempt.pin.week_id for attempt in attempts}
    for week in store.weeks():
        if week.status in _POSTING or week.id in going_up:
            _run_week(workspace, sending, week.id, now)


def _run_week(workspace: Workspace, sending: Sending, week_id: date, now: datetime) -> None:
    store, pushes, uploads = sending.store, sending.pushes, CsvUploads(workspace)
    with WEEK_LOCK:
        late = uploads.timed_out_locked(week_id, now=now)
        week = _advanced_locked(workspace, existing_week(store, week_id), now)
        # Its pins' times may have settled what was late.
        waiting = [each.pins for each in uploads.waiting(week_id) if each.upload == late]
    for pins in waiting:
        body = _LATE.format(pins=_counted(pins))
        pushes.send(workspace, FAILED_TITLES["post"], body, now=now)
    if _may_send(uploads, week, now):
        _send_turn(workspace, sending, week, now=now)
    _remind(workspace, store, pushes, week, now=now)


def _advanced_locked(workspace: Workspace, week: PinWeek, now: datetime) -> PinWeek:
    """Pins whose time came: unapproved ones missed, approved ones too late for an upload missed
    with the reason. Then the week's own status."""
    store, ledger = PinterestStore(workspace), PostingLedger(workspace)
    CsvUploads(workspace).slots_passed_locked(week.id, now=now)
    going_up = {attempt.pin.id for attempt in ledger.open(Environment.PRODUCTION)}
    for pin in store.pins(week.id):
        if pin.id not in going_up and (changed := _timed(pin, now)) is not pin:
            store.put_pin(changed)
    pins = store.pins(week.id)
    status = _week_status(week, pins, now, waiting=any(pin.id in going_up for pin in pins))
    if status != week.status:
        week = week.model_copy(update={"status": status})
        store.put_week(week)
    return week


def _counted(pins: Sequence[Pin]) -> str:
    return "1 pin" if len(pins) == 1 else f"{len(pins)} pins"


def _timed(pin: Pin, now: datetime) -> Pin:
    if pin.slot_at is None:
        return pin
    if pin.status == "uploading":  # saved while an agent's turn still confirmed uploads
        return moved(pin, "scheduled")
    if pin.status == "pending" and now >= pin.slot_at:
        return moved(pin, "dropped").model_copy(update={"error": _NOT_APPROVED})
    if pin.status == "approved" and pin.slot_at - now < LEAD:
        return moved(pin, "dropped").model_copy(update={"error": TOO_LATE})
    return pin


def _week_status(week: PinWeek, pins: Sequence[Pin], now: datetime, *, waiting: bool) -> str:
    """Running from its Monday, US Eastern; done once every slot has passed, no pin may still turn
    up on Pinterest and none is ``waiting`` for the outcome of its post. One of those keeps a week
    going that had ended."""
    monday = datetime.combine(week.id, time(), tzinfo=EASTERN)
    if week.status == "ready" and now >= monday:
        return "running"
    if waiting or any(_may_turn_up(pin, now) for pin in pins):
        return "running" if week.status == "done" else week.status
    if week.status == "running" and all(now >= slot for slot in week.slots):
        return "done"
    return week.status


def _may_turn_up(pin: Pin, now: datetime) -> bool:
    if pin.status != "scheduled" or pin.slot_at is None:
        return False
    return now < pin.slot_at + SHOWN_AFTER


def _may_send(uploads: CsvUploads, week: PinWeek, now: datetime) -> bool:
    if week.thread_id is None or week.turn is not None:
        return False
    failed = None if week.needs_you is None else week.needs_you.at
    return not any(_is_recent(at, now) for at in (failed, uploads.last_unanswered_at(week.id)))


def _is_recent(at: datetime | None, now: datetime) -> bool:
    return at is not None and now < at + RETRY_AFTER


def _in_time(pin: Pin, now: datetime) -> bool:
    return (
        pin.status == "approved"
        and not pin.posted_early
        and pin.slot_at is not None
        and pin.slot_at - now >= LEAD
    )


def _postable(pins: Sequence[Pin], now: datetime, *, uploaded_at: datetime | None) -> list[Pin]:
    """The approved pins to upload once the last approval is 10 minutes old, else none. One
    Pinterest just refused waits, or it would go up again in every turn until its time."""
    resting = _is_recent(uploaded_at, now)
    ready = [p for p in pins if _in_time(p, now) and not (resting and p.error is not None)]
    last = max((p.approved_at for p in ready if p.approved_at is not None), default=None)
    return ready if last is None or now - last >= DEBOUNCE else []


def _send_turn(workspace: Workspace, sending: Sending, week: PinWeek, *, now: datetime) -> None:
    store, settings, uploads = sending.store, sending.settings, CsvUploads(workspace)
    with WEEK_LOCK:
        week = existing_week(store, week.id)
        if not _may_send(uploads, week, now):
            return
        attempts = PostingLedger(workspace).open(Environment.PRODUCTION)
        going_up = {attempt.pin.id for attempt in attempts}
        boards = AccountIdentity(workspace).upload_check(sign_ins(sending.connection))
        pins = store.pins(week.id)
        free = [pin for pin in pins if pin.id not in going_up and not boards.why_held(pin)]
        ready = _postable(free, now, uploaded_at=uploads.last_uploaded_at(week.id))
        pins = without_sandbox_boards_locked(workspace, ready)
        if not pins:
            return
        upload, brief = _post_brief(workspace, sending, week, pins, now=now)
        deadline = now + timedelta(minutes=settings.agent.timeout_minutes)
        # Before the send: a turn T3 Code has may upload the pins, whatever becomes of the app.
        if not uploads.send_locked(week, upload, pins, deadline=deadline):
            return
    assert week.thread_id is not None
    run = sending.t3.send(week.thread_id, brief + host_words())
    if run.outcome in _MAY_HAVE_STARTED:
        return
    refusal = turn_refusal(run, "post turn")
    _log.warning("pin week %s: %s", week.id, refusal)
    with WEEK_LOCK:
        if isinstance(uploads.named(week.id, upload.id), Upload):
            uploads.failed_locked(upload.id, refusal, now=now)
    body = "T3 Code didn't take the post turn"
    sending.pushes.send(workspace, FAILED_TITLES["post"], body, now=now)


_MAY_HAVE_STARTED: Final = ("started", "timed_out")


def _post_brief(
    workspace: Workspace, sending: Sending, week: PinWeek, pins: Sequence[Pin], *, now: datetime
) -> tuple[Upload, str]:
    """Writes ``upload-<id>.csv`` and its media list ``upload-<id>.json``, and returns the upload
    and the post turn's brief. The id is never used again, whatever becomes of the files: a late
    word about one upload can't be taken for another's."""
    run = run_folder(workspace, week.id)
    run.mkdir(parents=True, exist_ok=True)
    keywords = _keywords(sending.store, pins)
    posting = sending.settings.posting
    upload = uuid4().hex
    csv_file = run / f"upload-{upload}.csv"
    csv_file.write_bytes(bulk_csv(pins, keywords, posting).encode("utf-8"))
    base = posting.pages_url.rstrip("/") + "/"
    media = [
        {"from": str(workspace.root / file), "to": pages_path(file, week.id), "url": ""}
        for pin in pins
        for file in (pin.media.file, pin.media.cover)
        if file is not None
    ]
    for item in media:
        item["url"] = base + item["to"]
    listing = {
        "week": week.id.isoformat(),
        "upload": upload,
        "csv": str(csv_file),
        "pins": [pin.id for pin in pins],
        "pages_repo": posting.pages_repo,
        "pages_url": posting.pages_url,
        "pages_clone": posting.pages_clone,
        "media": media,
    }
    (run / f"upload-{upload}.json").write_bytes(json.dumps(listing, indent=2).encode("utf-8"))
    brief = turn_brief(
        workspace,
        "post",
        week.id,
        f"Upload: {upload}, the file {csv_file.name} ({_counted(pins)}), its media listed in "
        f"upload-{upload}.json.\n"
        f"End this turn with `etsy-listings pinterest week uploaded --week {week.id} "
        f"--upload {upload} --pins {','.join(p.id for p in pins)}` (the pins you uploaded), or "
        f"with `etsy-listings pinterest turn failed --week {week.id} --upload {upload} "
        '--reason "…"`',
    )
    relative = csv_file.relative_to(workspace.root).as_posix()
    pin_ids = tuple(pin.id for pin in pins)
    return Upload(id=upload, week_id=week.id, csv=relative, sent_at=now, pin_ids=pin_ids), brief


def _keywords(store: PinterestStore, pins: Sequence[Pin]) -> dict[str, tuple[str, ...]]:
    found: dict[str, tuple[str, ...]] = {}
    for pin in pins:
        variant = store.variant(pin.listing_name, pin.variant_id)
        if variant is not None:
            found[pin.id] = variant.keywords
    return found


def _remind(
    workspace: Workspace,
    store: PinterestStore,
    pushes: PinterestPushes,
    week: PinWeek,
    *,
    now: datetime,
) -> None:
    """Once, from Sunday 6 pm on the PC's clock until the week's Monday, while any pin still
    waits for review (spec, *Review*)."""
    sunday = datetime.combine(week.id - timedelta(days=1), time(18)).astimezone()
    monday = datetime.combine(week.id, time()).astimezone()
    if week.reminder_sent_at is not None or not sunday <= now < monday:
        return
    waiting = sum(p.status == "pending" for p in store.pins(week.id))
    if not waiting:
        return
    with WEEK_LOCK:
        store.put_week(existing_week(store, week.id).model_copy(update={"reminder_sent_at": now}))
    noun = "pin" if waiting == 1 else "pins"
    pushes.send(workspace, "Pinterest", f"{waiting} Pinterest {noun} still to review", now=now)


# ---------------------------------------------------------------------------
# The agent's answers


def week_uploaded(
    workspace: Workspace,
    pushes: PinterestPushes,
    week_id: date,
    uploaded: Uploaded,
    *,
    now: datetime,
) -> AgentAnswer:
    """Ends a post turn: the pins Pinterest accepted are scheduled and their variants used. The
    seller hears of each one left out; it stays approved, for a later turn. A turn whose time ran
    out may still say so, and what is scheduled is what its CSV had."""
    store, uploads = PinterestStore(workspace), CsvUploads(workspace)
    with WEEK_LOCK:
        existing_week(store, week_id)
        upload = uploads.named(week_id, uploaded.upload)
        if isinstance(upload, UploadRefusal):
            return AgentAnswer(ok=False, errors=(FieldError(field="upload", message=upload.why),))
        if (refusal := _pins_refusal(store, upload, uploaded.pins)) is not None:
            return AgentAnswer(ok=False, errors=(FieldError(field="pins", message=refusal),))
        ended = uploads.answered_locked(upload.id, uploaded.pins, now=now)
        for pin in ended.scheduled:
            use_variant_locked(store, pin, now)
    for pin in ended.left_out:
        if pin.error is None:  # one refused before has had its push
            body = f"{pin.title}: {NOT_TAKEN}"
            pushes.send(workspace, DIDNT_POST, body, now=now, path=pin_path(pin.id))
    return AgentAnswer(ok=True)


_REPORTABLE: Final[tuple[PinStatus, ...]] = ("approved", "scheduled", "posted")


def _pins_refusal(store: PinterestStore, upload: Upload, pins: Sequence[str]) -> str | None:
    if not pins:
        return "name the pins you uploaded"
    strays = [p for p in pins if p not in upload.pin_ids]
    if strays:
        return f"the post turn didn't send {', '.join(strays)}: it sent {', '.join(upload.pin_ids)}"
    gone = [p for p in pins if (pin := store.pin(p)) is None or pin.status not in _REPORTABLE]
    if gone:
        return f"{', '.join(gone)} isn't approved any more"
    return None


# ---------------------------------------------------------------------------
# The seller's answers


def retry_week(workspace: Workspace, week_id: date) -> PinWeek:
    """The posting-needs-you banner's Try again: the job sends the turn on its next run. An upload
    nobody answered for keeps its pins, as this says nothing of it."""
    store = PinterestStore(workspace)
    with WEEK_LOCK:
        week = existing_week(store, week_id).model_copy(update={"needs_you": None})
        store.put_week(week)
    return week


def answer_upload(
    workspace: Workspace, week_id: date, answer: UploadAnswer, *, now: datetime
) -> PinWeek:
    """The seller looked at their scheduled pins for one upload that nobody answered for: its pins
    are scheduled, or else free to go up again. Every other upload stays as it is."""
    store, uploads = PinterestStore(workspace), CsvUploads(workspace)
    with WEEK_LOCK:
        existing_week(store, week_id)
        waiting = {each.upload.id: each.pins for each in uploads.waiting(week_id)}
        asked = waiting.get(answer.upload)
        if asked is None or {pin.id for pin in asked} != set(answer.pins):
            raise UploadOverError
        ended = uploads.seller_says_locked(
            answer.upload, answer.pins, uploaded=answer.uploaded, now=now
        )
        for pin in ended.scheduled:
            use_variant_locked(store, pin, now)
        return existing_week(store, week_id)


def retry_pin(workspace: Workspace, pin_id: str) -> Pin:
    """A pin Pinterest refused: its error cleared, for the next post turn."""
    store = PinterestStore(workspace)
    with WEEK_LOCK:
        pin = existing_pin(store, pin_id)
        if pin.status != "approved" or pin.error is None or lock_reason(workspace, pin_id):
            raise RefusedError(f"pin {pin_id} didn't fail to post")
        pin = pin.model_copy(update={"error": None})
        store.put_pin(pin)
    return pin
