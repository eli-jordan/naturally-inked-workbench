"""The Chrome extension's endpoints (technical design, *Chrome extension*; ADR-0066;
extension-updates.md). The extension's service worker reports what it sees on Etsy
Messages; the app applies it through the transition table. The extension sends on Etsy only
the messages the seller approved in the app (ADR-0080): ``/outbox/...`` claims and reports
them.

Every request but ``/version`` and a send's report must carry the app's build in
``X-Extension-Version``; another build gets 409, so a stale extension reloads instead of
writing (*No silent drift*). Before any build there is nothing to compare, and nothing is
refused.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Query, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from etsy_listings.core.application.orders import attachments, ship_by
from etsy_listings.core.application.orders.buyer_replies import Captured
from etsy_listings.core.application.orders.proofs import (
    Sent,
)
from etsy_listings.core.application.receipts import outbox, panel, reports, send_watch, sent
from etsy_listings.core.application.receipts import shown as receipts
from etsy_listings.core.application.receipts.outbox import Outgoing
from etsy_listings.core.application.receipts.receipt import load
from etsy_listings.core.application.receipts.reports import SentReport
from etsy_listings.core.application.receipts.sendable import PanelKind
from etsy_listings.core.browser_extension import CaptureReport, Health, built_version, report_health
from etsy_listings.core.clock import utc_now
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api import app_state
from etsy_listings.server.api.app_state import App, Shop
from etsy_listings.server.api.proof_attachments import approved_with, proof_attachments
from etsy_listings.server.api.schemas import (
    AttachmentSaved,
    CapturedMessages,
    ExtensionNeedsYou,
    ExtensionOrder,
    ExtensionShipBy,
    ExtensionVersion,
    NeedsYouOrder,
    OutboxClaim,
    OutboxFailed,
    OutboxSend,
    OutboxSent,
    SendWatch,
    ShipByMoved,
    StaleBuild,
    StaleExtension,
    from_object,
)

VERSION_HEADER = "X-Extension-Version"
STALE = "Extension out of date, reloading"
"""extension-updates.md: what the app shows until the versions match."""


def _same_build(
    request: Request,
    stamp: Annotated[str | None, Header(alias=VERSION_HEADER)] = None,
) -> None:
    expected = built_version(app_state.services(request).extension_dir)
    if expected is not None and stamp != expected:
        stale = StaleBuild(message=STALE, expected=expected, got=stamp)
        raise HTTPException(status_code=409, detail=stale.model_dump())


router = APIRouter(prefix="/api/extension", tags=["extension"])
checked = APIRouter(
    dependencies=[Depends(_same_build)],
    responses={
        409: {"model": StaleExtension, "description": "The request came from another build"}
    },
)


@router.get("/version")
def extension_version(services: App) -> ExtensionVersion:
    """The built extension's stamp, which the extension reloads itself to match, and whether
    this app is a buyer simulator, whose pages the extension uses in place of Etsy's."""
    return ExtensionVersion(
        version=built_version(services.extension_dir), simulator=services.simulator is not None
    )


@checked.post("/health")
def extension_health(workspace: Shop, services: App, report: CaptureReport) -> Health:
    """A capture's counts; zero messages, or an empty inbox, raises the alert."""
    return report_health(
        workspace,
        report,
        version=built_version(services.extension_dir),
        at=utc_now(),
    )


_NO_RECORD = "No custom order or follow-up with that receipt"


@checked.get("/needs-you")
def extension_needs_you(workspace: Shop) -> ExtensionNeedsYou:
    """The orders waiting on the seller, for the toolbar popup's *Waiting on you* list: each
    as the Orders page's *Needs you* group lists it."""
    waiting = receipts.waiting_on_seller(workspace, now=utc_now())
    return ExtensionNeedsYou(
        orders=[
            NeedsYouOrder(
                receipt=shown.receipt.receipt,
                buyer_first_name=shown.receipt.buyer_first_name,
                label=shown.label,
                message=shown.followed.progress.due if shown.followed else None,
            )
            for shown in waiting
        ]
    )


@checked.get("/send-watch")
def extension_send_watch(workspace: Shop) -> SendWatch:
    """Polled every minute: what to check after sends the extension couldn't see, and the
    messages the seller approved for it to send. Each poll marks the extension
    online."""
    now = utc_now()
    outbox.seen(workspace, now=now)
    watching = send_watch.watching(workspace, now=now)
    sends = [_outbox_send(workspace, o) for o in outbox.approved(workspace, now=now)]
    return from_object(SendWatch, watching, outbox=sends)


def _outbox_send(workspace: Workspace, outgoing: Outgoing) -> OutboxSend:
    found = load(workspace, outgoing.receipt)
    to = outgoing.ship_by_to
    return from_object(
        OutboxSend,
        outgoing,
        conversation_id=found.conversation_id if found else None,
        ship_by_to=int(to.timestamp()) if to else None,
        attachments=approved_with(workspace, outgoing),
        since=int(outgoing.looked_for_since.timestamp()),
    )


@checked.post("/outbox/{receipt}/claim")
def claim_outbox(workspace: Shop, receipt: int) -> OutboxClaim:
    """The extension starts sending the order's approved message, as it reads now; a second
    claim is refused, so it goes once."""
    claimed = outbox.claim(workspace, receipt, now=utc_now())
    assert claimed.claim is not None, "a claimed message names its claim"
    return OutboxClaim(send=_outbox_send(workspace, claimed), claim=claimed.claim)


@router.post("/outbox/{receipt}/sent", status_code=204)
def outbox_sent(workspace: Shop, receipt: int, body: OutboxSent) -> None:
    """The approved message, read back from the conversation, moves the order as the kind the
    seller approved; a ship-by date Etsy took is recorded. Without a message read back, the
    extension checks the order's conversation each minute and its read places the message. Taken
    from any build: the message went, whatever the app was updated to meanwhile."""
    said = (
        sent.SellerMessage(message_id=body.message_id, text=body.text, at=body.at)
        if body.message_id
        else None
    )
    outbox.report_sent(workspace, receipt, body.claim, said, now=utc_now())


@router.post("/outbox/{receipt}/failed", status_code=204)
def outbox_failed(workspace: Shop, receipt: int, body: OutboxFailed) -> None:
    """The extension couldn't send it: the order's timeline says why, and the seller decides.
    Taken from any build, as a send is."""
    outbox.report_failed(
        workspace,
        receipt,
        body.claim,
        body.error,
        maybe_sent=body.maybe_sent,
        now=utc_now(),
    )


@checked.get("/orders/{receipt}")
def extension_order(
    workspace: Shop,
    receipt: int,
    message: Annotated[PanelKind | None, Query()] = None,
) -> ExtensionOrder:
    """The panel's state for the order: the filled message, the proof's images and the
    buyer's latest reply. ``message`` is the kind a send button handed off. The custom order
    shows until it ships and the follow-up from then on, unless the hand-off is the other's."""
    shown = panel.panel(workspace, receipt, message, now=utc_now())
    if shown is None:
        raise HTTPException(status_code=404, detail=_NO_RECORD)
    return from_object(
        ExtensionOrder,
        shown,
        order_url=f"/orders/{shown.receipt}",
        attachments=proof_attachments(workspace, shown.proof) if shown.proof else [],
    )


@checked.get("/orders/{receipt}/ship-by")
def extension_ship_by(workspace: Shop, receipt: int, to: int) -> ExtensionShipBy:
    """The note to the buyer Etsy's *Update ship by date* dialog is filled with. ``to`` is the
    new date as Etsy writes its dates, in epoch seconds."""
    date = datetime.fromtimestamp(to, UTC)
    return ExtensionShipBy(to=to, note=ship_by.buyer_note(workspace, receipt, date, at=utc_now()))


@checked.post("/orders/{receipt}/ship-by")
def extension_ship_by_moved(workspace: Shop, receipt: int, body: ShipByMoved) -> ShipByMoved:
    """The seller pressed the dialog's button, so Etsy has the new date and sent the note."""
    date = datetime.fromtimestamp(body.to, UTC)
    ship_by.record_extension(workspace, receipt, date, at=utc_now())
    outbox.withdraw(workspace, receipt, outbox.SHIP_BY, now=utc_now())
    return body


@checked.post("/messages")
def capture_messages(workspace: Shop, body: CapturedMessages) -> Captured:
    """Messages read from the buyer's conversation, deduplicated by Etsy message id. The
    custom order's log keeps them all; a new buyer reply is read in the custom order's words
    before it ships, and in the follow-up's after (ADR-0070)."""
    captured = reports.record_captured(
        workspace,
        body.receipt,
        body.messages,
        at=utc_now(),
        conversation_id=body.conversation_id,
        history_complete=body.history_complete,
    )
    if captured is None:
        raise HTTPException(status_code=404, detail=_NO_RECORD)
    return captured


@checked.post("/attachments")
async def save_attachment(
    workspace: Shop,
    receipt: Annotated[int, Form()],
    message_id: Annotated[str, Form()],
    url: Annotated[str, Form()],
    image: UploadFile,
) -> AttachmentSaved:
    """A photo from a buyer's message, downloaded by the extension (Etsy's image URLs need its
    session). An order that needs a clearer photo takes it as its photo and checks it again;
    any other order records it on the timeline."""
    data = await image.read()
    order = await run_in_threadpool(
        attachments.save_attachment,
        workspace,
        receipt,
        message=message_id,
        url=url,
        image=data,
        at=utc_now(),
    )
    return AttachmentSaved(status=order.status)


@checked.post("/sent")
def message_sent(workspace: Shop, body: SentReport) -> Sent:
    """The seller pressed Send on Etsy. The message's kind is the panel's while the words read
    alike its draft, else the draft of what the order could send now that they read alike
    (ADR-0070): a follow-up is marked sent; on a custom order a proof moves it to Proof sent
    and starts the reply clock, a reminder or an answer moves it on, anything else is logged.
    A message the order's status doesn't take is logged with a warning."""
    sent = reports.record_sent(workspace, body, now=utc_now())
    if sent is None:
        raise HTTPException(status_code=404, detail=_NO_RECORD)
    return sent


router.include_router(checked)
