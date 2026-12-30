"""Posting a pin week by bulk CSV (technical design, *Posting*, *Notifications*, *Timed jobs*;
ADR-0079): the ``pinterest_turns`` job's post turns, the missed pins, the Sunday reminder, and
the agent's ``week uploaded``, which confirms the upload. ``checks`` then finds each pin on
Pinterest once its time comes (ADR-0082).

A post turn that fails, or that T3 Code won't take, sets the week's ``needs_you``: the page shows
its reason with Try again, and the job tries again by itself after
:data:`RETRY_AFTER`."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Final

from etsy_listings.core.application.pinterest.config import read_pinterest
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.inventory import (
    boards_to_confirm,
    without_sandbox_boards_locked,
)
from etsy_listings.core.application.pinterest.locks import lock_reason
from etsy_listings.core.application.pinterest.weeks import (
    DIDNT_POST,
    FAILED_TITLES,
    WEEK_LOCK,
    AgentAnswer,
    FieldError,
    PinterestPushes,
    existing_pin,
    existing_week,
    fail_post,
    host_words,
    open_upload,
    pin_path,
    run_folder,
    sending_upload,
    turn_brief,
    turn_refusal,
    upload_refusal,
    use_variant,
)
from etsy_listings.core.clients.pinterest import Environment
from etsy_listings.core.clients.t3 import T3Client
from etsy_listings.core.config.pinterest import PinterestSettings
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.pinterest.bulk_csv import bulk_csv, pages_path
from etsy_listings.core.pinterest.ledger import Claim, PostingLedger
from etsy_listings.core.pinterest.model import (
    NeedsYou,
    Pin,
    PinModel,
    PinStatus,
    PinWeek,
    Turn,
    Upload,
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
_NOT_TAKEN: Final = "Pinterest didn't take it from the upload"
_LATE: Final = (
    "The agent didn't say in time whether it uploaded these pins, so they may be on Pinterest "
    "already. Check there, then Try again to upload them again."
)
"""Shown with Try again, which is the seller saying that they aren't there."""


class Uploaded(PinModel):
    pins: tuple[str, ...]
    """The pins the agent uploaded: all of the post turn's, or the ones it could."""
    upload: str | None = None
    """Which upload, as the turn's brief names it."""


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
    claims = PostingLedger(workspace).claims(Environment.PRODUCTION)
    claimed = {claim.pin.week_id for claim in claims}
    for week in store.weeks():
        if week.status in _POSTING or week.id in claimed:
            _run_week(workspace, sending, week.id, now)


def _run_week(workspace: Workspace, sending: Sending, week_id: date, now: datetime) -> None:
    store, pushes = sending.store, sending.pushes
    with WEEK_LOCK:
        week = existing_week(store, week_id)
        overdue = _overdue(workspace, week, now)
        week = _advanced(workspace, overdue or week, now)
    # What was overdue may have been settled by its pins' times.
    if overdue is not None and week.needs_you is not None:
        pushes.send(workspace, FAILED_TITLES["post"], _LATE, now=now)
    if _may_send(week, now):
        _send_turn(workspace, sending, week, now=now)
    _remind(workspace, store, pushes, week, now=now)


def _advanced(workspace: Workspace, week: PinWeek, now: datetime) -> PinWeek:
    """Pins whose time came: unapproved ones missed, approved ones too late for an upload missed
    with the reason. Then the week's own status."""
    store, ledger = PinterestStore(workspace), PostingLedger(workspace)
    _end_waits(ledger, week, now)
    claimed = {claim.pin.id for claim in ledger.claims(Environment.PRODUCTION)}
    for pin in store.pins(week.id):
        if pin.id not in claimed and (changed := _timed(pin, now)) is not pin:
            store.put_pin(changed)
    week = _without_answered(ledger, week)
    pins = store.pins(week.id)
    status = _week_status(week, pins, now, waiting=any(pin.id in claimed for pin in pins))
    if status != week.status:
        week = week.model_copy(update={"status": status})
        store.put_week(week)
    return week


def _end_waits(ledger: PostingLedger, week: PinWeek, now: datetime) -> None:
    """The pins of an upload nobody answered for: from its time the publish check finds out."""
    sending = sending_upload(week)
    under_way = () if sending is None else sending.pin_ids
    for claim in ledger.claims(Environment.PRODUCTION):
        slot = claim.pin.slot_at
        if claim.kind != "csv" or claim.pin.week_id != week.id or claim.pin.id in under_way:
            continue
        if slot is not None and now >= slot:
            ledger.finish_post(claim, moved(claim.pin, "scheduled"))


def _without_answered(ledger: PostingLedger, week: PinWeek) -> PinWeek:
    """The week without the banner about an upload none of whose pins still waits."""
    if week.needs_you is None or week.needs_you.reason != _LATE or _is_unanswered(ledger, week):
        return week
    week = week.model_copy(update={"needs_you": None})
    ledger.end_upload(week, released=None)
    return week


def _is_unanswered(ledger: PostingLedger, week: PinWeek) -> bool:
    waiting = {c.pin.id for c in ledger.claims(Environment.PRODUCTION) if c.unanswered is not None}
    return any(waiting & set(upload.pin_ids) for upload in week.uploads)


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


def _overdue(workspace: Workspace, week: PinWeek, now: datetime) -> PinWeek | None:
    """A post turn past its deadline ends, but its pins may be on Pinterest: they keep their
    claims, so that they aren't uploaded again unless the seller says so."""
    turn = week.turn
    if turn is None or turn.kind != "post":
        return None
    if turn.deadline is None or now < turn.deadline:
        return None
    ledger, upload = PostingLedger(workspace), sending_upload(week)
    update: dict[str, object] = {"turn": None, "needs_you": NeedsYou(reason=_LATE, at=now)}
    if upload is not None:
        for claim in ledger.claims(Environment.PRODUCTION):
            if claim.pin.id in upload.pin_ids:
                ledger.update(claim.model_copy(update={"unanswered": _LATE}))
        late = upload.model_copy(update={"unanswered_at": now})
        update["uploads"] = (*week.uploads[:-1], late)
    week = week.model_copy(update=update)
    ledger.end_upload(week, released=None)
    return week


def _may_send(week: PinWeek, now: datetime) -> bool:
    if week.thread_id is None or week.turn is not None:
        return False
    return week.needs_you is None or now >= week.needs_you.at + RETRY_AFTER


def _just_uploaded(week: PinWeek, now: datetime) -> bool:
    times = [upload.uploaded_at for upload in week.uploads if upload.uploaded_at is not None]
    return bool(times) and now < max(times) + RETRY_AFTER


def _in_time(pin: Pin, now: datetime) -> bool:
    return (
        pin.status == "approved"
        and not pin.posted_early
        and pin.slot_at is not None
        and pin.slot_at - now >= LEAD
    )


def _postable(week: PinWeek, pins: Sequence[Pin], now: datetime) -> list[Pin]:
    """The approved pins to upload once the last approval is 10 minutes old, else none. One
    Pinterest just refused waits, or it would go up again in every turn until its time."""
    resting = _just_uploaded(week, now)
    ready = [p for p in pins if _in_time(p, now) and not (resting and p.error is not None)]
    last = max((p.approved_at for p in ready if p.approved_at is not None), default=None)
    return ready if last is None or now - last >= DEBOUNCE else []


def _send_turn(workspace: Workspace, sending: Sending, week: PinWeek, *, now: datetime) -> None:
    store, settings, ledger = sending.store, sending.settings, PostingLedger(workspace)
    with WEEK_LOCK:
        week = existing_week(store, week.id)
        if not _may_send(week, now):
            return
        claimed = {claim.pin.id for claim in ledger.claims(Environment.PRODUCTION)}
        unsure = boards_to_confirm(workspace, sending.connection)
        pins = store.pins(week.id)
        free = [pin for pin in pins if pin.id not in claimed and pin.board not in unsure]
        pins = without_sandbox_boards_locked(store, _postable(week, free, now))
        if not pins:
            return
        upload, brief = _post_brief(workspace, sending, week, pins, now=now)
        deadline = now + timedelta(minutes=settings.agent.timeout_minutes)
        turn = Turn(kind="post", sent_at=now, deadline=deadline)
        week = week.model_copy(update={"turn": turn, "uploads": (*week.uploads, upload)})
        # Before the send: a turn T3 Code has may upload the pins, whatever becomes of the app.
        if not ledger.begin_upload(week, [_csv_claim(pin, upload, now) for pin in pins]):
            return
    assert week.thread_id is not None
    run = sending.t3.send(week.thread_id, brief + host_words())
    if run.outcome in _MAY_HAVE_STARTED:
        return
    refusal = turn_refusal(run, "post turn")
    _log.warning("pin week %s: %s", week.id, refusal)
    with WEEK_LOCK:
        week = existing_week(store, week.id)
        if (failed := open_upload(week, upload.id)) is not None:
            fail_post(workspace, week, failed, refusal, now)
    body = "T3 Code didn't take the post turn"
    sending.pushes.send(workspace, FAILED_TITLES["post"], body, now=now)


_MAY_HAVE_STARTED: Final = ("started", "timed_out")


def _csv_claim(pin: Pin, upload: Upload, now: datetime) -> Claim:
    return Claim(
        environment=Environment.PRODUCTION,
        kind="csv",
        pin=pin,
        claimed_at=now,
        sent_at=now,
        upload=upload.id,
    )


def _post_brief(
    workspace: Workspace, sending: Sending, week: PinWeek, pins: Sequence[Pin], *, now: datetime
) -> tuple[Upload, str]:
    """Writes ``upload-<n>.csv`` and its media list ``upload-<n>.json``, and returns the upload
    and the post turn's brief."""
    run = run_folder(workspace, week.id)
    run.mkdir(parents=True, exist_ok=True)
    number = len(list(run.glob("upload-*.csv"))) + 1
    keywords = _keywords(sending.store, pins)
    posting = sending.settings.posting
    upload = f"upload-{number}"
    csv_file = run / f"{upload}.csv"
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
    (run / f"{upload}.json").write_bytes(json.dumps(listing, indent=2).encode("utf-8"))
    brief = turn_brief(
        workspace,
        "post",
        week.id,
        f"Upload: {upload}, the file {upload}.csv ({len(pins)} pins), its media listed in "
        f"{upload}.json.\n"
        f"End this turn with `etsy-listings pinterest week uploaded --week {week.id} "
        f"--upload {upload} --pins {','.join(p.id for p in pins)}` (the pins you uploaded), or "
        f"with `etsy-listings pinterest turn failed --week {week.id} --upload {upload} "
        '--reason "…"`',
    )
    relative = csv_file.relative_to(workspace.root).as_posix()
    pin_ids = tuple(pin.id for pin in pins)
    return Upload(id=upload, csv=relative, sent_at=now, pin_ids=pin_ids), brief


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
    store, ledger = PinterestStore(workspace), PostingLedger(workspace)
    with WEEK_LOCK:
        week = existing_week(store, week_id)
        if (upload := open_upload(week, uploaded.upload)) is None:
            unknown = FieldError(field="upload", message=upload_refusal(week, uploaded.upload))
            return AgentAnswer(ok=False, errors=(unknown,))
        if (refusal := _pins_refusal(store, upload, uploaded.pins)) is not None:
            return AgentAnswer(ok=False, errors=(FieldError(field="pins", message=refusal),))
        sent = _as_sent(store, ledger, uploaded.pins)
        done = upload.model_copy(
            update={"pin_ids": uploaded.pins, "uploaded_at": now, "unanswered_at": None}
        )
        update: dict[str, object] = {
            "uploads": tuple(done if each is upload else each for each in week.uploads)
        }
        if upload.unanswered_at is None:
            update["turn"] = None
        ledger.end_upload(
            week.model_copy(update=update),
            [moved(pin, "scheduled").model_copy(update={"error": None}) for pin in sent],
            released=upload,
        )
        refused = _refuse(store, set(upload.pin_ids) - set(uploaded.pins))
        for pin in sent:
            use_variant(store, pin, now)
        week = existing_week(store, week_id)
        if not _is_unanswered(ledger, week):
            store.put_week(week.model_copy(update={"needs_you": None}))
    for pin in refused:
        body = f"{pin.title}: {_NOT_TAKEN}"
        pushes.send(workspace, DIDNT_POST, body, now=now, path=pin_path(pin.id))
    return AgentAnswer(ok=True)


def _as_sent(store: PinterestStore, ledger: PostingLedger, pin_ids: Sequence[str]) -> list[Pin]:
    """The pins as the CSV had them, but for any already past their time."""
    sent = []
    for pin_id in pin_ids:
        claim = ledger.claim_on(Environment.PRODUCTION, pin_id)
        pin = store.pin(pin_id) if claim is None else claim.pin
        if pin is not None and pin.status == "approved":
            sent.append(pin)
    return sent


def _refuse(store: PinterestStore, left_out: Iterable[str]) -> list[Pin]:
    """The pins newly refused; one refused before has had its push."""
    refused = []
    for pin_id in sorted(left_out):
        pin = store.pin(pin_id)
        if pin is None or pin.status != "approved":
            continue
        if pin.error is None:
            refused.append(pin)
        store.put_pin(pin.model_copy(update={"error": _NOT_TAKEN}))
    return refused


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
# Try again


def retry_week(workspace: Workspace, week_id: date) -> PinWeek:
    """The posting-needs-you banner's Try again: the job sends the turn on its next run. Pins
    whose upload nobody answered for go in it too, as the seller has looked for them."""
    store = PinterestStore(workspace)
    with WEEK_LOCK:
        week = existing_week(store, week_id)
        unanswered = [upload for upload in week.uploads if upload.unanswered_at is not None]
        update = {
            "needs_you": None,
            "uploads": tuple(upload for upload in week.uploads if upload not in unanswered),
        }
        week = week.model_copy(update=update)
        store.put_week(week)
        for upload in unanswered:
            PostingLedger(workspace).end_upload(week, released=upload)
    return week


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
