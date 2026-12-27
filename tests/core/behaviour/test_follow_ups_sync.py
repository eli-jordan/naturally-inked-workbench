"""The receipts job and the follow-ups sync against fake Etsy receipts, Printify orders and Etsy
reviews, as **Sync orders** runs them: every paid order is taken in (ADR-0070, *One intake*),
learns its shipment, delivery and review, and a sync step that fails leaves the others to run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.follow_ups.sync import (
    SyncSources,
    SyncState,
    printify_ship,
    sync_follow_ups,
    sync_state,
)
from etsy_listings.core.application.orders.intake import FIRST_LOOKBACK, take_in_receipts
from etsy_listings.core.clients.etsy.fakes import FakeEtsyReceiptClient, FakeEtsyReviewClient
from etsy_listings.core.clients.etsy.receipts import (
    Receipt,
    ReceiptShipment,
    Transaction,
    TransactionVariation,
)
from etsy_listings.core.clients.etsy.reviews import ShopReview
from etsy_listings.core.clients.printify import PrintifyApiError
from etsy_listings.core.clients.printify.fakes import FakePrintifyOrderClient
from etsy_listings.core.clients.printify.orders import (
    Order,
    OrderLineItem,
    OrderMetadata,
    Shipment,
)
from etsy_listings.core.engine.stages.etsy_target import ETSY_LISTING_ID_KEY
from etsy_listings.core.follow_ups import FollowUp, SentOrSkipped
from etsy_listings.core.orders.model import CustomPart, PrintifyShip, Variant
from etsy_listings.core.orders.store import OrderStore
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING, a_lock, set_etsy_shop_id, set_shop_id
from tests.support.follow_ups import FollowUps, stored_receipts

ETSY_SHOP = 67961328
PRINTIFY_SHOP = 28877318
RECEIPT = 4270000001
TRANSACTION = 5100000001
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
HOUR, DAY = timedelta(hours=1), timedelta(days=1)


def _epoch(at: datetime) -> int:
    return int(at.timestamp())


def _receipt(
    receipt_id: int = RECEIPT, *, ordered: datetime = NOW - 2 * DAY, **fields: object
) -> Receipt:
    sold = Transaction(
        transaction_id=TRANSACTION + receipt_id % 10, title="Duck Debugging Tee, Gift"
    )
    defaults: dict[str, object] = {
        "receipt_id": receipt_id,
        "status": "Paid",
        "is_paid": True,
        "name": "Sam Rivera",
        "buyer_user_id": 900,
        "created_timestamp": _epoch(ordered),
        "updated_timestamp": _epoch(NOW - timedelta(minutes=5)),
        "transactions": (sold,),
    }
    return Receipt.model_validate({**defaults, **fields})


def _shipped(at: datetime, carrier: str = "UPS", **fields: object) -> Receipt:
    shipment = ReceiptShipment(
        carrier_name=carrier, tracking_code="1Z999AA1", shipment_notification_timestamp=_epoch(at)
    )
    return _receipt(status="Completed", is_shipped=True, shipments=(shipment,), **fields)


def _due(at: datetime) -> tuple[Transaction, ...]:
    return (Transaction(transaction_id=TRANSACTION, title="Tee", expected_ship_date=_epoch(at)),)


def _printify(order_id: str = "po-1", **fields: object) -> Order:
    known = {
        "id": order_id,
        "status": "in-production",
        "metadata": OrderMetadata(shop_order_id=str(RECEIPT)),
        "created_at": "2026-12-01 10:00:00+00:00",
    }
    return Order.model_validate({**known, **fields})


def _parcel(order_id: str = "po-1", *, delivered: datetime | None) -> Order:
    parcel = Shipment(
        carrier="usps",
        number="1Z999AA1",
        url="https://easyordertracking.aftership.com/1Z999AA1",
        delivered_at=f"{delivered:%Y-%m-%d %H:%M:%S}+00:00" if delivered else None,
    )
    return _printify(order_id, shipments=(parcel,))


def _making(*items: dict[str, str], order_id: str = "po-1", status: str = "in-production") -> Order:
    known = {"id": "i", "blueprint_id": 1, "print_provider_id": 1, "variant_id": 1}
    lines = tuple(OrderLineItem.model_validate(known | item) for item in items)
    return _printify(order_id, status=status, line_items=lines)


def _no_photos(url: str) -> bytes:
    raise AssertionError(f"no custom listing here, so no photo to fetch: {url}")


class Shop:
    """Etsy and Printify as the sync reads them, and the orders it leaves behind."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.etsy = FakeEtsyReceiptClient()
        self.printify = FakePrintifyOrderClient()
        self.reviews = FakeEtsyReviewClient()
        self.follow_ups = FollowUps(workspace)

    def receipt(self, *receipts: Receipt) -> None:
        for receipt in receipts or (_receipt(),):
            self.etsy.seed_receipt(ETSY_SHOP, receipt)

    def made(self, *orders: Order) -> None:
        for order in orders:
            self.printify.seed_order(PRINTIFY_SHOP, order)

    def reviewed(self, rating: int, text: str = "", at: datetime = NOW) -> None:
        review = ShopReview(
            transaction_id=TRANSACTION + 1,
            rating=rating,
            review=text,
            created_timestamp=_epoch(at),
        )
        self.reviews.seed_review(ETSY_SHOP, review)

    def sync(self, after: timedelta = timedelta()) -> SyncState:
        """The receipts job, then the follow-ups sync."""
        now = NOW + after
        take_in_receipts(self.workspace, self.etsy, fetch_photo=_no_photos, now=lambda: now)
        sources = SyncSources(orders=self.printify, reviews=self.reviews)
        return sync_follow_ups(self.workspace, sources, now=now)

    def found(self, receipt: int = RECEIPT) -> FollowUp:
        return self.follow_ups.require(receipt)


@pytest.fixture
def shop(workspace_root: Path) -> Shop:
    set_etsy_shop_id(workspace_root, ETSY_SHOP)
    set_shop_id(workspace_root, PRINTIFY_SHOP)
    return Shop(Workspace.discover(root_override=workspace_root))


def test_a_paid_order_is_followed_up(shop: Shop) -> None:
    shop.receipt()

    state = shop.sync()

    found = shop.found()
    assert (found.buyer_first_name, found.buyer_user_id, found.shipped_at) == ("Sam", 900, None)
    assert [(i.transaction_id, i.title) for i in found.items] == [
        (TRANSACTION + 1, "Duck Debugging Tee, Gift")
    ]
    assert (state.synced_at, state.error) == (NOW, None)


@pytest.mark.parametrize(
    ("account", "greeted"),
    [("Judy", "Judy"), (None, "Monica")],
    ids=["named-account", "account-without-a-name"],
)
def test_the_buyer_is_greeted_by_their_etsy_account_name_when_it_has_one(
    shop: Shop, account: str | None, greeted: str
) -> None:
    if account:
        shop.etsy.seed_user(900, first_name=account)
    shop.receipt(_receipt(name="Monica Gift-Recipient"))

    shop.sync()
    shop.sync(HOUR)

    assert shop.found().buyer_first_name == greeted
    assert shop.etsy.users_asked == [900], "asked once"


@pytest.mark.parametrize("later", [HOUR, 3 * DAY], ids=["next-sync", "receipt-no-longer-listed"])
def test_a_refused_name_lookup_keeps_the_ship_to_name_until_a_later_sync(
    shop: Shop, later: timedelta
) -> None:
    shop.etsy.seed_user(900, first_name="Judy")
    shop.receipt()
    shop.etsy.refuse_users = True

    assert shop.sync().error is None
    assert shop.found().buyer_first_name == "Sam"

    shop.etsy.refuse_users = False
    shop.sync(later)
    assert shop.found().buyer_first_name == "Judy"


def test_items_carry_the_buyers_choices_their_listing_and_the_ship_by_date(shop: Shop) -> None:
    a_lock(remote={ETSY_LISTING_ID_KEY: "555"}).write(shop.workspace.lock_file(FIXTURE_LISTING))
    ship_by = NOW + 3 * DAY
    sold = Transaction(
        transaction_id=TRANSACTION,
        listing_id=555,
        title="Duck Debugging Tee, Gift",
        quantity=2,
        expected_ship_date=_epoch(ship_by),
        variations=(
            TransactionVariation(property_id=200, formatted_name="Color", formatted_value="Ivory"),
            TransactionVariation(
                property_id=62809790395, formatted_name="Size", formatted_value="L"
            ),
        ),
    )
    other = Transaction(transaction_id=TRANSACTION + 5, listing_id=999, title="Mug")
    shop.receipt(_receipt(transactions=(sold, other)))

    shop.sync()

    assert [(i.listing, i.variant, i.quantity) for i in shop.found().items] == [
        (FIXTURE_LISTING, "Ivory · L", 2),
        (None, None, 1),
    ]
    assert shop.found().ship_by == ship_by


def test_an_unpaid_receipt_is_left_until_it_is_paid(shop: Shop) -> None:
    shop.receipt(_receipt(status="Payment Processing", is_paid=False))

    shop.sync()

    assert stored_receipts(shop.workspace) == []


def test_a_shipment_records_the_parcel_and_its_carriers_page(shop: Shop) -> None:
    shipped = NOW - 3 * HOUR
    shop.receipt(_shipped(shipped))

    shop.sync()

    found = shop.found()
    assert found.shipped_at == shipped
    assert [(p.number, p.carrier, p.url) for p in found.parcels] == [
        ("1Z999AA1", "UPS", "https://www.ups.com/track?tracknum=1Z999AA1")
    ]
    assert found.message("shipped") == SentOrSkipped()


def test_a_shipment_learned_of_days_late_skips_the_shipped_message(shop: Shop) -> None:
    shop.receipt(_shipped(NOW - 5 * DAY, ordered=NOW - 8 * DAY))

    shop.sync()

    assert shop.found().message("shipped").skipped == "late"


def test_printify_reports_the_delivery_and_a_tracking_page_etsy_lacks(shop: Shop) -> None:
    delivered = NOW - 6 * HOUR
    shop.receipt(_shipped(NOW - 2 * DAY, carrier="other"))
    shop.made(_parcel(delivered=delivered))

    shop.sync()

    found = shop.found()
    assert found.delivered_at == delivered
    assert found.parcels[0].url == "https://easyordertracking.aftership.com/1Z999AA1"
    assert found.message("delivered") == SentOrSkipped()


@pytest.mark.parametrize("arrived", [(), (_parcel("po-0", delivered=NOW - 8 * HOUR),)])
def test_an_order_with_a_parcel_still_on_its_way_is_not_delivered(
    shop: Shop, arrived: tuple[Order, ...]
) -> None:
    shop.receipt(_shipped(NOW - 2 * DAY))
    shop.made(*arrived, _parcel(delivered=None))

    shop.sync()

    assert shop.found().delivered_at is None


def test_a_regular_order_learns_its_printify_order_and_keeps_it(shop: Shop) -> None:
    """Printify synced the order from Etsy: the order page can name and link it, as a custom
    order's own create does."""
    shop.receipt()
    shop.made(_printify(app_order_id="1234.5"))
    shop.sync()
    shop.made(_printify("po-second", created_at="2026-12-02 10:00:00+00:00"))

    for after in (timedelta(), HOUR):
        shop.sync(after)
        order = OrderStore(shop.workspace).require(RECEIPT)
        assert (order.printify_order_id, order.printify_order_label) == ("po-1", "1234.5")


def test_a_custom_order_keeps_the_printify_order_it_made(shop: Shop) -> None:
    """A custom order's id is its own create's, written when the create is (``printify_orders``):
    the sync leaves it to that path."""
    shop.receipt()
    shop.sync()
    variant = Variant(colour="Ivory", size="L")
    custom = CustomPart(receipt=RECEIPT, listing="western-pet-portrait-tee", variant=variant)
    store = OrderStore(shop.workspace)
    store.update(RECEIPT, lambda order: order.model_copy(update={"custom": custom}))
    shop.made(_printify())

    shop.sync(HOUR)

    assert store.require(RECEIPT).printify_order_id is None


def test_the_first_sync_skips_messages_for_orders_long_delivered(shop: Shop) -> None:
    """A month of history comes in on day one, and nobody gets a stale message."""
    shop.receipt(_shipped(NOW - 20 * DAY, ordered=NOW - 24 * DAY))
    shop.made(_parcel(delivered=NOW - 14 * DAY))

    shop.sync()

    assert [shop.found().message(k).skipped for k in ("shipped", "delivered")] == ["late", "late"]
    assert shop.reviews.calls == [(ETSY_SHOP, _epoch(NOW - 24 * DAY))]


def test_a_review_is_matched_by_its_transaction(shop: Shop) -> None:
    shop.receipt(_shipped(NOW - DAY))
    shop.reviewed(5, " Love it ", at=NOW - HOUR)

    shop.sync()

    review = shop.found().review
    assert (review.rating, review.text, review.at) == (5, "Love it", NOW - HOUR)


def test_a_cancelled_order_is_marked_once(shop: Shop) -> None:
    shop.receipt(_receipt(status="Canceled", is_paid=True))

    shop.sync()
    shop.sync(HOUR)

    assert shop.found().cancelled_at == NOW


def test_the_watermark_reads_from_an_hour_before_the_last_sync(shop: Shop) -> None:
    shop.receipt(_receipt(updated_timestamp=_epoch(NOW - FIRST_LOOKBACK + HOUR)))
    shop.sync()
    shop.receipt(_receipt(4270000002, updated_timestamp=_epoch(NOW - 2 * HOUR)))

    shop.sync(HOUR)

    assert stored_receipts(shop.workspace) == [RECEIPT]


def test_a_failing_step_is_recorded_and_the_others_still_run(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_args: object) -> list[Order]:
        raise ConnectionError("Printify is down")

    monkeypatch.setattr(shop.printify, "orders_since", down)
    shop.receipt(_shipped(NOW - DAY))
    shop.reviewed(4)

    state = shop.sync()

    assert state.error == "Printify orders: Printify is down"
    assert shop.found().review.rating == 4
    assert sync_state(shop.workspace) == state


def test_without_an_etsy_shop_nothing_is_read(ws: Workspace) -> None:
    sources = SyncSources(orders=FakePrintifyOrderClient(), reviews=FakeEtsyReviewClient())

    assert sync_follow_ups(ws, sources, now=NOW).error == "No Etsy shop is set up yet."


@pytest.mark.parametrize("known_before", [False, True], ids=["new", "from-before-gifts-were-read"])
def test_a_gift_keeps_both_names(shop: Shop, *, known_before: bool) -> None:
    shop.etsy.seed_user(900, first_name="Judy", last_name="Rivera")
    shop.receipt(_receipt(name="Monica Bell", is_gift=True))
    shop.sync()
    if known_before:
        unread = {"is_gift": None, "recipient_name": None, "buyer_name": None}
        OrderStore(shop.workspace).update(RECEIPT, lambda o: o.model_copy(update=unread))
        shop.sync(3 * DAY)

    found = shop.found()
    names = (found.buyer_name, found.recipient_name, found.is_gift)
    assert names == ("Judy Rivera", "Monica Bell", True)


def test_a_date_moved_on_etsy_is_found_near_the_ship_by_date(shop: Shop) -> None:
    first, later = NOW + 3 * DAY, NOW + 8 * DAY
    shop.receipt(_receipt(transactions=_due(first)))
    shop.sync()
    shop.receipt(_receipt(transactions=_due(later)))

    shop.sync(2 * DAY)

    found = shop.found()
    assert found.due_to_ship == later
    assert (found.ship_by_change.original, found.ship_by_change.to) == (first, later)


def test_shipping_keeps_the_ship_by_date_etsy_replaces(shop: Shop) -> None:
    due, shipped = NOW + 3 * DAY, NOW + DAY
    shop.receipt(_receipt(transactions=_due(due)))
    shop.sync()
    updated = _epoch(shipped)
    shop.receipt(_receipt(transactions=_due(shipped), is_shipped=True, updated_timestamp=updated))

    for hours in (1, 2):
        shop.sync(DAY + hours * HOUR)

    found = shop.found()
    assert (found.shipped_at, found.ship_by, found.ship_by_change) == (shipped, due, None)


def test_the_last_unshipped_item_says_when_printify_ships_the_order(shop: Shop) -> None:
    shop.receipt()
    shop.made(
        _making(
            {"estimated_ship_at": "2026-12-08T00:00:00.000Z"},
            {"estimated_ship_at": "2026-12-10T00:00:00.000Z"},
            {"fulfilled_at": "2026-12-04 10:00:00+00:00"},
        )
    )

    shop.sync()

    expected = PrintifyShip(status="in-production", ships_at=datetime(2026, 12, 10, tzinfo=UTC))
    assert shop.found().printify_ship == expected


@pytest.mark.parametrize(
    ("made", "status"),
    [
        ([], None),
        ([_making({})], "in-production"),
        ([_making({}, status="fulfilled")], "fulfilled"),
        ([_making({}), _making({}, order_id="po-2", status="has-issues")], "has-issues"),
    ],
    ids=["no order", "no estimate", "shipped", "one of two has a problem"],
)
def test_what_printify_says_of_an_order_without_a_date(
    made: list[Order], status: str | None
) -> None:
    assert printify_ship(made) == PrintifyShip(status=status)


def test_an_order_whose_estimate_cant_be_read_is_named_and_the_rest_are_read(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(shop_id: int, order_id: str) -> Order | None:
        raise PrintifyApiError(500, code=None, reason="down")

    monkeypatch.setattr(shop.printify, "get_order", refuse)
    shop.receipt(_receipt(), _receipt(RECEIPT + 1))
    shop.made(_making({}))

    assert f"#{RECEIPT}" in shop.sync().error
    assert shop.found().printify_ship is None
    assert shop.found(RECEIPT + 1).printify_ship == PrintifyShip(status=None)
