"""Order follow-ups (order follow-ups spec, *Order page*): one order's shipped message,
delivered check-in and review request, and what the seller does with them. Nothing here sends
on Etsy: the seller approves a message on the order's timeline and the extension sends it
(``orders``' outbox routes). Each action answers with the order page (ADR-0074);
the Orders page lists follow-ups with the orders (``order_list``)."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from etsy_listings.core.application import message_files
from etsy_listings.core.application.follow_ups import actions
from etsy_listings.core.application.follow_ups.messages import draft, preview
from etsy_listings.core.application.follow_ups.templates import FOLLOW_UP_MESSAGES
from etsy_listings.core.application.receipts import outbox, readings
from etsy_listings.core.clock import utc_now
from etsy_listings.core.config.follow_ups import (
    FOLLOW_UP_KINDS,
    FOLLOW_UP_PLACEHOLDERS,
    FOLLOW_UP_TITLES,
    FollowUpKind,
)
from etsy_listings.core.follow_ups.model import FollowUp, Reading
from etsy_listings.core.orders.store import OrderStore
from etsy_listings.server.api.app_state import Shop
from etsy_listings.server.api.message_files import MessageFileBody, file_body
from etsy_listings.server.api.message_previews import MessagePreview, message_preview
from etsy_listings.server.api.order_page import OrderPage, order_page

router = APIRouter(prefix="/api/follow-ups", tags=["follow-ups"])


class FollowUpKindBody(BaseModel):
    kind: FollowUpKind


class ReadingBody(BaseModel):
    reading: Reading


class FollowUpTemplate(BaseModel):
    """One message's packaged default, which its shop-default file starts as."""

    kind: FollowUpKind
    title: str
    default_ref: str
    """The shop default file, used while ``settings.yaml`` names no other."""
    default_text: str


class FollowUpPlaceholder(BaseModel):
    name: str
    label: str


class FollowUpPreviewBody(BaseModel):
    text: str


class FollowUpMessages(BaseModel):
    """What the Follow-up messages tab needs beside ``settings.yaml``'s ``follow_ups`` section:
    the packaged defaults and the common-copy files the messages can use."""

    templates: list[FollowUpTemplate]
    files: list[MessageFileBody]
    """Every common-copy file that serves a follow-up; ``settings.yaml``'s
    ``follow_ups.<kind>.ref`` picks one per message."""
    placeholders: list[FollowUpPlaceholder]


@router.get("/messages")
def follow_up_messages(workspace: Shop) -> FollowUpMessages:
    return FollowUpMessages(
        templates=[
            FollowUpTemplate(
                kind=k,
                title=FOLLOW_UP_TITLES[k],
                default_ref=FOLLOW_UP_MESSAGES.default_refs[k],
                default_text=FOLLOW_UP_MESSAGES.default_body(k),
            )
            for k in FOLLOW_UP_KINDS
        ],
        files=[file_body(f) for f in message_files.list_files(FOLLOW_UP_MESSAGES, workspace)],
        placeholders=[
            FollowUpPlaceholder(name=n, label=label) for n, label in FOLLOW_UP_PLACEHOLDERS.items()
        ],
    )


@router.post("/messages/preview")
def preview_follow_up_message(workspace: Shop, body: FollowUpPreviewBody) -> MessagePreview:
    """``text`` filled for a sample order, signed as ``settings.yaml`` says, by the rule drafts
    use: a line whose placeholder is empty is left out."""
    return message_preview(preview(workspace, body.text))


@router.post("/{receipt}/sent")
def mark_sent(workspace: Shop, receipt: int, body: FollowUpKindBody) -> OrderPage:
    """**Mark as sent**: the seller sent it some other way than through the extension. The
    timeline keeps the message as drafted now, until the extension reads it on Etsy."""
    f = FollowUp.of(OrderStore(workspace).require(receipt))
    text = draft(workspace, f, body.kind, workspace.capture_settings().follow_ups)
    actions.mark_sent_by_hand(workspace, receipt, body.kind, text=text, at=utc_now())
    outbox.withdraw(workspace, receipt, body.kind, now=utc_now())
    return order_page(workspace, receipt)


@router.post("/{receipt}/skip")
def skip(workspace: Shop, receipt: int, body: FollowUpKindBody) -> OrderPage:
    actions.skip(workspace, receipt, body.kind)
    outbox.withdraw(workspace, receipt, body.kind, now=utc_now())
    return order_page(workspace, receipt)


@router.post("/{receipt}/prepare-review-request")
def prepare_review_request(workspace: Shop, receipt: int) -> OrderPage:
    """Prepare the review request while an order is waiting for a reply."""
    actions.prepare_review_request(workspace, receipt, at=utc_now())
    return order_page(workspace, receipt)


@router.post("/{receipt}/unskip")
def unskip(workspace: Shop, receipt: int, body: FollowUpKindBody) -> OrderPage:
    """Undo a skip."""
    actions.unskip(workspace, receipt, body.kind)
    return order_page(workspace, receipt)


@router.post("/{receipt}/reading")
def read_as(workspace: Shop, receipt: int, body: ReadingBody) -> OrderPage:
    """The seller's reading of the buyer's reply: *happy* queues the review request, and any
    other closes the order."""
    readings.read_as_seller(
        workspace, receipt, "follow_up", body.reading, message=None, at=utc_now()
    )
    return order_page(workspace, receipt)
