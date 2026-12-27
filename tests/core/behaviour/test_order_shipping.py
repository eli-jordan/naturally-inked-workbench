"""The ``printify_orders`` job (technical design, *Print files and fulfilment*, *Timed work*;
design.md, *Etsy order lifecycle*; plan PR 17): it follows each Printify order to in production
and shipped, and pushes each distinct tracking number to Etsy once with
``createReceiptShipment`` and the carrier map. Printify reports one shipment per line item,
repeating the number (spike 3), and each push emails the buyer, so a repeat is never pushed."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.follow_ups.sync import SyncSources, sync_follow_ups
from etsy_listings.core.application.orders.intake import take_in_receipts
from etsy_listings.core.application.orders.shipping import follow_printify_orders
from etsy_listings.core.clients.etsy.fakes import FakeEtsyReceiptClient, FakeEtsyReviewClient
from etsy_listings.core.clients.etsy.receipts import Receipt, ShipmentRequest
from etsy_listings.core.clients.etsy.transport import EtsyApiError
from etsy_listings.core.clients.printify import Order as PrintifyOrder
from etsy_listings.core.clients.printify import OrderLineItem
from etsy_listings.core.clients.printify.fakes import FakePrintifyOrderClient
from etsy_listings.core.clients.printify.orders import OrderMetadata
from etsy_listings.core.config.follow_ups import FollowUpsSettings
from etsy_listings.core.follow_ups.progress import check_in_at, due_message
from etsy_listings.core.follow_ups.tracking import carrier_tracking_url
from etsy_listings.core.orders import Order, transitions
from etsy_listings.core.orders.model import Parcel

from tests.support.builders import set_etsy_shop_id, set_shop_id
from tests.support.custom_order import BoughtOrder, custom_shop
from tests.support.etsy_cassettes import cassette
from tests.support.orders import assert_regular_order_untouched, seed_regular_order
from tests.support.print_files import AT, finishing_order, key_design

RECEIPT = 4271093384
SHOP_ID = 28877318
ETSY_SHOP_ID = 67961328
PRINTIFY_ORDER = "6b0dc50368f254a2f4022d14"
UPS_MI = "92748901234567890123456789"
"""A UPS Mail Innovations number, as the shop's real orders carry (spike 3)."""
UPS_PUSH = ShipmentRequest(tracking_code=UPS_MI, carrier_name="UPS")


def _printify_order() -> PrintifyOrder:
    """Spike 3's two-item order shape: one shipment entry per line item when it ships."""
    items = tuple(
        OrderLineItem(
            id=f"6b0dc50268f254a2f4022d1{n}",
            blueprint_id=706,
            print_provider_id=29,
            variant_id=1021,
            status="on-hold",
        )
        for n in (2, 3)
    )
    return PrintifyOrder(
        id=PRINTIFY_ORDER,
        app_order_id="28877318.5",
        status="on-hold",
        line_items=items,
        metadata=OrderMetadata(shop_order_id=str(RECEIPT)),
    )


@dataclass(frozen=True)
class OnHold(BoughtOrder):
    """A custom order on hold in Printify, between Printify's and Etsy's fakes."""

    receipt: int = RECEIPT
    printify: FakePrintifyOrderClient = field(default_factory=FakePrintifyOrderClient)
    etsy: FakeEtsyReceiptClient = field(
        default_factory=lambda: FakeEtsyReceiptClient(clock=AT.timestamp)
    )

    @property
    def order(self) -> Order:
        return self.store.require(RECEIPT)

    @property
    def moves(self) -> list[tuple[str, str]]:
        return [(move["from"], move["to"]) for move in self.payloads("status")]

    def ship(self, carrier: str = "UPS_MAIL_INNOVATIONS", number: str = UPS_MI) -> PrintifyOrder:
        return self.printify.ship(SHOP_ID, PRINTIFY_ORDER, carrier=carrier, number=number)

    def follow(self, times: int = 1) -> None:
        for _ in range(times):
            follow_printify_orders(self.workspace, self.printify, self.etsy, now=AT)

    def take_in(self) -> None:
        """The receipts job, which has no photo to fetch."""

        def no_photo(url: str) -> bytes:
            raise AssertionError(f"no photo to fetch: {url}")

        take_in_receipts(self.workspace, self.etsy, fetch_photo=no_photo, now=lambda: AT)


@pytest.fixture
def on_hold(workspace_root: Path) -> OnHold:
    set_shop_id(workspace_root, SHOP_ID)
    set_etsy_shop_id(workspace_root, ETSY_SHOP_ID)
    held = OnHold(custom_shop(workspace_root))
    finishing_order(held.store, RECEIPT, key_design())
    transitions.printify_status(
        held.store, RECEIPT, status="on_hold", printify_order_id=PRINTIFY_ORDER, at=AT
    )
    held.printify.seed_order(SHOP_ID, _printify_order())
    receipt = {**cassette("receipt-paid.json"), "receipt_id": RECEIPT}
    held.etsy.seed_receipt(ETSY_SHOP_ID, Receipt.model_validate(receipt))
    return held


@pytest.fixture
def approved(on_hold: OnHold) -> OnHold:
    """The seller approved the order in Printify, so it can ship."""
    on_hold.printify.submit(SHOP_ID, PRINTIFY_ORDER)
    return on_hold


def test_an_order_moves_to_in_production_once_the_seller_approved_it_in_printify(
    on_hold: OnHold,
) -> None:
    on_hold.follow()
    assert on_hold.status == "on_hold_in_printify"

    on_hold.printify.submit(SHOP_ID, PRINTIFY_ORDER)
    on_hold.follow(times=2)

    assert on_hold.status == "in_production"
    assert on_hold.order.printify_order_label == "28877318.5"
    assert on_hold.moves[-1] == ("on_hold_in_printify", "in_production")
    assert on_hold.etsy.shipments_sent == []


def test_an_order_printify_is_still_costing_stays_on_hold(on_hold: OnHold) -> None:
    """``cost-calculation`` comes before ``on-hold`` on a real API order (2026-12-03); it is
    not the seller's approval."""
    costing = _printify_order().model_copy(update={"status": "cost-calculation"})
    on_hold.printify.seed_order(SHOP_ID, costing)

    on_hold.follow()

    assert on_hold.status == "on_hold_in_printify"


def test_a_shipped_order_pushes_its_tracking_once_and_its_shipped_note_is_due(
    approved: OnHold,
) -> None:
    """Printify repeats the number. Plan PR 4: one parcel and one ``shipped_at`` on the order,
    and the follow-up's shipped note due from the same fields, through both jobs."""
    shipped = approved.ship()
    assert [s.number for s in shipped.shipments] == [UPS_MI, UPS_MI]

    approved.follow(times=2)
    approved.take_in()
    approved.follow()

    assert approved.etsy.shipments_sent == [(RECEIPT, UPS_PUSH)]
    assert (approved.status, approved.order.shipped_at) == ("shipped", AT)
    url = carrier_tracking_url("UPS", UPS_MI)
    assert approved.order.parcels == [Parcel(number=UPS_MI, carrier="UPS", url=url, pushed_at=AT)]
    assert approved.moves[-2:] == [
        ("on_hold_in_printify", "in_production"),
        ("in_production", "shipped"),
    ]
    notes = [note.get("note") for note in approved.payloads("app")]
    assert notes[-1] == f"Sent tracking {UPS_MI} (UPS) to Etsy, which emailed the buyer."
    assert due_message(approved.follow_up, [], FollowUpsSettings(), AT) == "shipped"


def test_tracking_etsy_refuses_is_flagged_to_the_seller_once(
    approved: OnHold, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object) -> None:
        raise EtsyApiError(400, error="carrier_name is not a known carrier")

    monkeypatch.setattr(approved.etsy, "create_receipt_shipment", refuse)
    approved.ship()

    approved.follow(times=2)

    [warning] = approved.payloads("warning")
    assert UPS_MI in warning["title"]
    assert approved.order.parcels == []


def test_a_second_package_is_pushed_once_as_well(approved: OnHold) -> None:
    approved.ship()
    approved.follow()

    approved.ship(carrier="DHL_GLOBAL_MAIL", number="GM6045")
    approved.follow(times=2)

    dhl = ShipmentRequest(tracking_code="GM6045", carrier_name="DHL")
    assert approved.etsy.shipments_sent == [(RECEIPT, UPS_PUSH), (RECEIPT, dhl)]
    assert [p.number for p in approved.order.parcels] == [UPS_MI, "GM6045"]


def test_tracking_etsy_already_has_is_recorded_not_pushed_again(approved: OnHold) -> None:
    """The app stopped between Etsy's answer and recording it: the receipt shows the number."""
    approved.ship()
    approved.etsy.create_receipt_shipment(ETSY_SHOP_ID, RECEIPT, UPS_PUSH)

    approved.follow()

    assert approved.etsy.shipments_sent == [(RECEIPT, UPS_PUSH)]
    assert [(p.number, p.carrier) for p in approved.order.parcels] == [(UPS_MI, "UPS")]


def test_a_parcel_etsy_reported_moves_the_order_to_shipped_without_a_second_push(
    approved: OnHold,
) -> None:
    """The seller added the tracking on Etsy, and the receipts job read it before Printify's
    shipment was followed: the parcel has no ``pushed_at`` and is never posted again."""
    approved.ship()
    approved.etsy.create_receipt_shipment(ETSY_SHOP_ID, RECEIPT, UPS_PUSH)
    approved.take_in()
    assert [p.pushed_at for p in approved.order.parcels] == [None]

    approved.follow(times=2)

    assert approved.etsy.shipments_sent == [(RECEIPT, UPS_PUSH)]
    assert approved.status == "shipped"
    assert [(p.number, p.pushed_at) for p in approved.order.parcels] == [(UPS_MI, None)]


def test_a_delivery_printify_reports_closes_the_order_once_from_the_order_s_delivered_at(
    approved: OnHold,
) -> None:
    """design.md, *Flow*: Etsy completes the order on delivery; following stops there. The
    follow-ups sync is the one place that learns delivery from Printify: it sets the order's
    ``delivered_at``, which closes the custom part and times the check-in (plan PR 4b)."""
    shipped = approved.ship()
    approved.follow()
    reported = {"delivered_at": "2026-12-09 15:02:11+00:00"}
    delivered = tuple(s.model_copy(update=reported) for s in shipped.shipments)
    approved.printify.seed_order(SHOP_ID, shipped.model_copy(update={"shipments": delivered}))

    approved.follow()
    assert approved.status == "shipped"
    for _ in range(2):
        sources = SyncSources(approved.printify, FakeEtsyReviewClient())
        sync_follow_ups(approved.workspace, sources, now=AT + timedelta(days=3))
        approved.follow()

    arrived = datetime(2026, 12, 9, 15, 2, 11, tzinfo=UTC)
    assert (approved.order.delivered_at, approved.status) == (arrived, "closed")
    assert [to for _, to in approved.moves].count("closed") == 1
    settings = FollowUpsSettings()
    wait = timedelta(days=settings.delivered.after_days)
    assert check_in_at(approved.follow_up, settings) == arrived + wait


def test_an_order_cancelled_in_printify_is_flagged_to_the_seller_once(on_hold: OnHold) -> None:
    on_hold.printify.cancel_order(SHOP_ID, PRINTIFY_ORDER)

    on_hold.follow(times=2)

    assert on_hold.status == "on_hold_in_printify"
    warnings = [warning["title"] for warning in on_hold.payloads("warning")]
    assert warnings == ["Printify order 28877318.5 was cancelled in Printify"]


def test_a_regular_order_beside_a_custom_one_is_never_followed(on_hold: OnHold) -> None:
    before = seed_regular_order(on_hold.workspace, at=AT)

    on_hold.follow()

    assert_regular_order_untouched(on_hold.workspace, before)
