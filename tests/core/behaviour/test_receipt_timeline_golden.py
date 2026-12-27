"""Every order's timeline from its log and its conversation (ADR-0070, *Consequences*): a seeded
workspace, one regular order through its review and one custom order through shipping with its
follow-ups, built through the jobs and actions that record each fact, shows the entries the
order page showed when the follow-up's facts were derived from its fields, each message once."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.follow_ups import actions
from etsy_listings.core.application.follow_ups.sync import SyncSources, sync_follow_ups
from etsy_listings.core.application.orders.intake import take_in_receipts
from etsy_listings.core.application.receipts import receipt as receipts
from etsy_listings.core.application.receipts.timeline import receipt_timeline
from etsy_listings.core.clients.etsy.fakes import FakeEtsyReceiptClient, FakeEtsyReviewClient
from etsy_listings.core.clients.etsy.receipts import Receipt, ReceiptShipment, Transaction
from etsy_listings.core.clients.etsy.reviews import ShopReview
from etsy_listings.core.clients.printify.fakes import FakePrintifyOrderClient
from etsy_listings.core.clients.printify.orders import Order, OrderMetadata, Shipment
from etsy_listings.core.orders import CustomPart, ReceiptFields, Variant, transitions
from etsy_listings.core.orders.events import OrderPlaced
from etsy_listings.core.orders.model import Item, Parcel, new_event
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import (
    FIXTURE_LISTING,
    set_etsy_shop_id,
    set_follow_up_message,
    set_shop_id,
)
from tests.support.custom_order import BoughtOrder, custom_shop
from tests.support.orders import advance_to

ETSY_SHOP = 67961328
PRINTIFY_SHOP = 28877318
REGULAR = 4270000001
CUSTOM = 4269902218
ORDERED = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
DELIVERED = "Printify reported it delivered"
CHOSE = "You chose to ask for a review before the buyer replied"
PROOF = "Here's your proof"
ON_ITS_WAY = "It's on its way"
ARRIVED = "Did it arrive?"
ASKED = "Would you leave a review?"


def _epoch(at: datetime) -> int:
    return int(at.timestamp())


def _at(days: float) -> datetime:
    return ORDERED + timedelta(days=days)


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    set_etsy_shop_id(workspace_root, ETSY_SHOP)
    set_shop_id(workspace_root, PRINTIFY_SHOP)
    for kind, text in (("shipped", ON_ITS_WAY), ("delivered", ARRIVED), ("review-request", ASKED)):
        set_follow_up_message(workspace_root, kind, text)
    return custom_shop(workspace_root, messages={"proof": {"text": PROOF}})


def _receipt(receipt_id: int, *, updated: datetime, **fields: object) -> Receipt:
    defaults: dict[str, object] = {
        "receipt_id": receipt_id,
        "status": "Paid",
        "is_paid": True,
        "name": "Sam Rivera",
        "buyer_user_id": 900,
        "created_timestamp": _epoch(ORDERED),
        "updated_timestamp": _epoch(updated),
        "transactions": (
            Transaction(
                transaction_id=5100000001, title="Duck Debugging Tee", quantity=2, listing_id=1
            ),
        ),
    }
    return Receipt.model_validate({**defaults, **fields})


def _printify(receipt_id: int, delivered: datetime) -> Order:
    return Order(
        id=f"po-{receipt_id}",
        status="fulfilled",
        metadata=OrderMetadata(shop_order_id=str(receipt_id)),
        created_at=f"{ORDERED:%Y-%m-%d %H:%M:%S}+00:00",
        shipments=(
            Shipment(
                carrier="usps",
                number="1Z999AA1",
                url="https://easyordertracking.aftership.com/1Z999AA1",
                delivered_at=f"{delivered:%Y-%m-%d %H:%M:%S}+00:00",
            ),
        ),
    )


def _review(transaction: int, *, rating: int, text: str | None, at: datetime) -> ShopReview:
    return ShopReview(
        transaction_id=transaction, rating=rating, review=text, created_timestamp=_epoch(at)
    )


def _no_photos(url: str) -> bytes:
    raise AssertionError(url)


def _regular_order(workspace: Workspace) -> BoughtOrder:
    order = BoughtOrder(workspace, REGULAR)
    etsy = FakeEtsyReceiptClient()
    printify = FakePrintifyOrderClient()
    reviews = FakeEtsyReviewClient()
    sources = SyncSources(orders=printify, reviews=reviews)

    def sync(now: datetime) -> None:
        take_in_receipts(workspace, etsy, fetch_photo=_no_photos, now=lambda: now)
        sync_follow_ups(workspace, sources, now=now)

    etsy.seed_receipt(ETSY_SHOP, _receipt(REGULAR, updated=_at(0)))
    sync(_at(0.1))
    shipment = ReceiptShipment(
        carrier_name="UPS", tracking_code="1Z999AA1", shipment_notification_timestamp=_epoch(_at(2))
    )
    shipped = _receipt(
        REGULAR, updated=_at(2), status="Completed", is_shipped=True, shipments=(shipment,)
    )
    etsy.seed_receipt(ETSY_SHOP, shipped)
    sync(_at(2.1))
    order.reported("s1", ON_ITS_WAY, _at(2.2), kind="shipped")
    printify.seed_order(PRINTIFY_SHOP, _printify(REGULAR, _at(5)))
    sync(_at(5.1))
    order.reported("s2", ARRIVED, _at(6), kind="delivered")
    actions.prepare_review_request(workspace, REGULAR, at=_at(7))
    order.reported("s3", ASKED, _at(7.1), kind="review-request")
    order.said("m1", "Done, love it", _at(8))
    reviews.seed_review(ETSY_SHOP, _review(5100000001, rating=5, text="Lovely tee", at=_at(9)))
    sync(_at(9.1))
    return order


def _custom_order(workspace: Workspace) -> BoughtOrder:
    order = BoughtOrder(workspace, CUSTOM)
    store = order.store
    part = CustomPart(
        receipt=CUSTOM, listing=FIXTURE_LISTING, variant=Variant(colour="Ivory", size="M")
    )
    fields = ReceiptFields(
        receipt=CUSTOM,
        ordered_at=ORDERED,
        buyer_first_name="Lena",
        items=[Item(transaction_id=5100000002, title="Pet Portrait Tee")],
    )
    placed = new_event(OrderPlaced(colour="Ivory", size="M", photos=1), ORDERED)
    transitions.intake(store, part, at=ORDERED, fields=fields, events=[placed])
    advance_to(store, CUSTOM, "awaiting_review", at=ORDERED)
    order.reported("s1", PROOF, _at(1), kind="proof")
    order.said("m1", "Love it, print it", _at(1.5))
    settings = workspace.capture_settings().custom_designs
    transitions.reply_classified(
        store, CUSTOM, classification="approval", at=_at(1.6), settings=settings
    )
    transitions.print_file_ready(store, CUSTOM, at=_at(2))
    transitions.printify_status(store, CUSTOM, status="on_hold", printify_order_id="p1", at=_at(2))
    transitions.shipment(store, CUSTOM, parcel=Parcel(carrier="USPS", number="9400"), at=_at(4))
    order.reported("s2", ON_ITS_WAY, _at(4.1), kind="shipped")
    printify = FakePrintifyOrderClient()
    printify.seed_order(PRINTIFY_SHOP, _printify(CUSTOM, _at(7)))
    reviews = FakeEtsyReviewClient()
    sources = SyncSources(printify, reviews)
    sync_follow_ups(workspace, sources, now=_at(7.1))
    order.reported("s3", ARRIVED, _at(8), kind="delivered")
    order.said("m2", "It's perfect", _at(8.5))
    reviews.seed_review(ETSY_SHOP, _review(5100000002, rating=4, text=None, at=_at(10)))
    sync_follow_ups(workspace, sources, now=_at(10.1))
    return order


def _shown(order: BoughtOrder) -> list[tuple[object, ...]]:
    """When and what each entry says, after its kind and who it is from."""
    found = receipts.load(order.workspace, order.receipt)
    assert found is not None
    return [
        ((e.kind, e.who, e.icon), e.at, e.title, e.detail, e.message, e.tag)
        for e in receipt_timeline(order.workspace, found)
        if not e.hidden
    ]


APP = ("status", "App", "app")
YOU = ("seller_message", "You", "seller")
SAM = ("buyer_message", "Sam", "buyer")
LENA = ("buyer_message", "Lena", "buyer")


def test_a_regular_order_through_its_review_shows_the_same_entries(workspace: Workspace) -> None:
    assert _shown(_regular_order(workspace)) == [
        (("order", "Sam", "etsy"), _at(0), "Ordered", "×2", None, None),
        (APP, _at(2), "Shipped with UPS", "1Z999AA1", None, None),
        (YOU, _at(2.2), None, None, ON_ITS_WAY, "Shipped note"),
        (APP, _at(5), "Delivered", DELIVERED, None, None),
        (YOU, _at(6), None, None, ARRIVED, "Check-in"),
        (YOU, _at(7), CHOSE, None, None, None),
        (YOU, _at(7.1), None, None, ASKED, "Review request"),
        (SAM, _at(8), None, None, "Done, love it", None),
        (SAM, _at(9), "Left a review ★★★★★", "Lovely tee", None, None),
    ]


def test_a_custom_order_shipped_with_follow_ups_shows_the_same_entries(
    workspace: Workspace,
) -> None:
    assert _shown(_custom_order(workspace)) == [
        (("order", "Etsy", "etsy"), ORDERED, "Order placed", "Ivory · M · 1 photo", None, None),
        (YOU, _at(1), None, None, PROOF, None),
        (LENA, _at(1.5), None, None, "Love it, print it", None),
        (YOU, _at(4.1), None, None, ON_ITS_WAY, "Shipped note"),
        (APP, _at(7), "Delivered", DELIVERED, None, None),
        (YOU, _at(8), None, None, ARRIVED, "Check-in"),
        (LENA, _at(8.5), None, None, "It's perfect", None),
        (LENA, _at(10), "Left a review ★★★★", None, None, None),
    ]
