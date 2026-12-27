"""Fulfilment step 4 and cancellations (technical design, *Print files and fulfilment*,
*Idempotency*; design.md, *Fulfilment*; plan PR 17): the print file is uploaded and the
Printify order created on hold, once, with the receipt id as its external id, the garment
profile's blueprint and provider, and the receipt's address. Nothing sends it to production.
Shapes are spike 1's receipt and spike 3's order, through the Printify and Etsy fakes (P4)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.orders.printify_orders import (
    PrintifyFulfilment,
    cancel_printify_order,
    place_printify_order,
)
from etsy_listings.core.clients.etsy.fakes import FakeEtsyReceiptClient
from etsy_listings.core.clients.etsy.receipts import Receipt
from etsy_listings.core.clients.printify import (
    OrderLineItemSpec,
    OrderSpec,
    PrintifyApiError,
    PrintProvider,
    ShippingAddress,
)
from etsy_listings.core.clients.printify.fakes import (
    FakeCatalogClient,
    FakePrintifyClient,
    FakePrintifyOrderClient,
)
from etsy_listings.core.orders import CustomPart, Variant, transitions

from tests.support.builders import edit_garment_profile, set_etsy_shop_id, set_shop_id
from tests.support.custom_order import BoughtOrder, custom_shop
from tests.support.etsy_cassettes import cassette
from tests.support.pipeline import GARMENT_PROFILE, a_catalog, variants
from tests.support.print_files import AT, finishing_order, key_design

RECEIPT = 4271093384
SHOP_ID = 28877318
ETSY_SHOP_ID = 67961328
PLACED = "fake-order-1"
"""The id Printify's fake gives the first order made."""
IVORY_M = 1000 + 2 * 10 + 1
"""``tests.support.pipeline.variants``' id for the order's Ivory / M."""
ANY_ADDRESS = ShippingAddress(
    first_name="T", last_name="B", country="US", address1="1", city="c", zip="z"
)


class PrintifyOrders(FakePrintifyOrderClient):
    """Printify's fake, which can refuse a create."""

    refuses: int | None = None
    """The status a create is refused with."""

    def create_order(self, shop_id: int, spec: OrderSpec) -> str:
        if self.refuses is not None:
            raise PrintifyApiError(self.refuses, code=8201, reason="Validation failed")
        return super().create_order(shop_id, spec)


def _etsy() -> FakeEtsyReceiptClient:
    """Spike 1's receipt is the order's."""
    etsy = FakeEtsyReceiptClient()
    receipt = {**cassette("receipt-paid.json"), "receipt_id": RECEIPT}
    etsy.seed_receipt(ETSY_SHOP_ID, Receipt.model_validate(receipt))
    return etsy


@dataclass(frozen=True)
class Finishing(BoughtOrder):
    """A custom order whose print file is ready, and what step 4 talks to, as fakes."""

    receipt: int = RECEIPT
    uploads: FakePrintifyClient = field(default_factory=FakePrintifyClient)
    orders: PrintifyOrders = field(default_factory=PrintifyOrders)
    catalog: FakeCatalogClient = field(default_factory=a_catalog)
    etsy: FakeEtsyReceiptClient = field(default_factory=_etsy)

    @property
    def clients(self) -> PrintifyFulfilment:
        return PrintifyFulfilment(self.uploads, self.orders, self.catalog, self.etsy)

    @property
    def printify_order_id(self) -> str | None:
        return self.store.require(RECEIPT).printify_order_id

    def place(self, after: timedelta = timedelta(0)) -> CustomPart:
        return place_printify_order(self.workspace, RECEIPT, self.clients, at=AT + after)

    def cancel(self) -> CustomPart:
        """Etsy says the order is cancelled, and the app cancels it in Printify."""
        transitions.cancelled(self.store, RECEIPT, at=AT)
        return cancel_printify_order(self.workspace, RECEIPT, self.clients, at=AT)

    def landed_unrecorded(self) -> None:
        """Printify made the order, and the app stopped before it recorded the answer."""
        item = OrderLineItemSpec(706, 29, IVORY_M, {"front": "https://images.printify.test/x.png"})
        made = OrderSpec(external_id=str(RECEIPT), line_items=(item,), address_to=ANY_ADDRESS)
        self.orders.create_order(SHOP_ID, made)
        self.change(printify_create_started=AT)


@pytest.fixture
def order(workspace_root: Path) -> Finishing:
    set_shop_id(workspace_root, SHOP_ID)
    set_etsy_shop_id(workspace_root, ETSY_SHOP_ID)
    uploads = FakePrintifyClient()
    orders = PrintifyOrders(products=uploads)
    order = Finishing(custom_shop(workspace_root), uploads=uploads, orders=orders)
    finishing_order(order.store, RECEIPT, key_design())
    return order


def test_a_finishing_order_is_created_on_hold_with_the_receipt_s_address_and_only_once(
    order: Finishing,
) -> None:
    (order.folder / "print" / "print.png").write_bytes(b"the checked print file")

    placed = order.place()

    [(upload_id, contents)] = order.uploads.uploads.items()
    assert contents == b"the checked print file"
    spec = OrderSpec(
        external_id=str(RECEIPT),
        line_items=(
            OrderLineItemSpec(
                blueprint_id=706,
                print_provider_id=29,
                variant_id=IVORY_M,
                print_areas={"front": f"https://images.printify.test/{upload_id}.png"},
            ),
        ),
        address_to=ShippingAddress(
            first_name="Test",
            last_name="Buyer",
            country="US",
            region="NJ",
            address1="1 Example Street",
            address2="Apt 2",
            city="Springfield",
            zip="07000-0001",
        ),
    )
    assert order.orders.created == [spec]
    assert (placed.status, order.printify_order_id) == ("on_hold_in_printify", PLACED)
    live = order.orders.get_order(SHOP_ID, PLACED)
    assert live is not None
    assert live.status == "on-hold"

    with pytest.raises(transitions.TransitionRefusedError):
        order.place()
    assert order.orders.created == [spec]


def test_the_order_prints_as_many_shirts_as_the_buyer_paid_for(order: Finishing) -> None:
    order.change(quantity=2)

    order.place()

    [spec] = order.orders.created
    assert [item.quantity for item in spec.line_items] == [2]


def test_a_create_that_timed_out_after_landing_is_found_by_external_id(order: Finishing) -> None:
    """technical design, *Idempotency*: a create that times out is resolved by looking the
    order up by ``external_id`` before retrying."""
    order.orders.create_times_out = "landed"

    assert order.place().status == "on_hold_in_printify"

    assert order.printify_order_id == PLACED
    assert len(order.orders.created) == 1


def test_a_create_that_timed_out_before_landing_is_looked_up_then_made_on_the_next_run(
    order: Finishing,
) -> None:
    order.orders.create_times_out = "lost"

    waiting = order.place()
    # A slow create can still land: it is only looked for until the grace period ends.
    soon = order.place(after=timedelta(minutes=1))
    placed = order.place(after=timedelta(minutes=10))

    assert (waiting.status, waiting.printify_create_started) == ("finishing", AT)
    assert soon.status == "finishing"
    warnings = [warning["title"] for warning in order.payloads("warning")]
    assert warnings == ["Printify didn't answer the create; the app looks it up before retrying"]
    assert (placed.status, order.printify_order_id) == ("on_hold_in_printify", PLACED)
    assert len(order.orders.created) == 1


def test_a_create_that_landed_before_a_crash_is_adopted_not_made_again(order: Finishing) -> None:
    """The create was marked started first, so the next run looks before it creates."""
    order.landed_unrecorded()

    assert order.place().status == "on_hold_in_printify"

    assert order.printify_order_id == PLACED
    assert len(order.orders.created) == 1


def test_the_first_order_printify_still_has_is_adopted_and_the_extra_one_named(
    order: Finishing,
) -> None:
    for _ in range(3):
        order.landed_unrecorded()
    order.orders.cancel_order(SHOP_ID, PLACED)

    order.place()

    assert (order.printify_order_id, len(order.orders.created)) == ("fake-order-2", 3)
    assert [warning["orders"] for warning in order.payloads("warning")] == [["28877318.3"]]


def test_the_order_names_the_garment_profile_s_provider_not_the_shop_s_preferred(
    order: Finishing,
) -> None:
    """design.md, *Fulfilment*: Printify Choice may reroute an order, so it names the garment
    profile's provider; the shop's preferred provider is only a default for new listings."""
    edit_garment_profile(order.workspace.root, GARMENT_PROFILE, print_provider="SwiftPOD")
    providers = {29: "Monster Digital", 39: "SwiftPOD"}
    catalog = FakeCatalogClient(
        a_catalog().blueprints(),
        {706: [PrintProvider(id=n, title=title) for n, title in providers.items()]},
        {(706, n): variants() for n in providers},
    )

    replace(order, catalog=catalog).place()

    [spec] = order.orders.created
    assert spec.line_items[0].print_provider_id == 39


def test_a_refused_create_blocks_the_order_and_retry_tries_again(order: Finishing) -> None:
    order.orders.refuses = 400

    refused = order.place()

    assert refused.status == "blocked"
    assert refused.blocked_reason is not None
    assert (refused.blocked_reason.cause, refused.blocked_reason.resume) == (
        "printify",
        "finishing",
    )
    assert "Validation failed" in refused.blocked_reason.detail
    assert refused.printify_create_started is None

    order.orders.refuses = None
    transitions.retried(order.store, RECEIPT, at=AT)
    assert order.place().status == "on_hold_in_printify"


def test_a_rate_limited_create_leaves_the_order_for_the_next_run(order: Finishing) -> None:
    order.orders.refuses = 429

    with pytest.raises(PrintifyApiError):
        order.place()

    assert order.status == "finishing"


def test_a_colour_the_provider_does_not_make_blocks_the_order(order: Finishing) -> None:
    order.change(variant=Variant(colour="Pink", size="M"))

    refused = order.place()

    assert refused.status == "blocked"
    assert refused.blocked_reason is not None
    assert "Pink / M" in refused.blocked_reason.detail
    assert order.orders.created == []


def test_a_cancellation_cancels_the_on_hold_printify_order(order: Finishing) -> None:
    """design.md, *Flow*: an on-hold Printify order is cancelled through the API."""
    order.place()

    assert order.cancel().printify_cancel_needed is False

    assert order.orders.cancelled == [PLACED]
    notes = [note.get("note") for note in order.payloads("app")]
    assert "Cancelled Printify order 28877318.1 too." in notes


def test_a_cancellation_during_an_unresolved_create_cancels_what_the_lookup_finds(
    order: Finishing,
) -> None:
    order.landed_unrecorded()

    order.cancel()

    assert order.orders.cancelled == [PLACED]


def test_a_cancellation_waits_while_printify_is_still_costing_the_order(order: Finishing) -> None:
    """A real API order reads ``cost-calculation`` after ``pending`` (2026-12-03): not yet
    cancellable, and not yet made, so the next run cancels it."""
    order.place()
    live = order.orders.get_order(SHOP_ID, PLACED)
    assert live is not None
    order.orders.seed_order(SHOP_ID, live.model_copy(update={"status": "cost-calculation"}))

    assert order.cancel().printify_cancel_needed is True

    assert order.orders.cancelled == []
    assert order.payloads("warning") == []


def test_an_order_printify_already_makes_is_flagged_to_the_seller_not_cancelled(
    order: Finishing,
) -> None:
    """The seller approved it in Printify before the hourly check saw it."""
    order.place()
    order.orders.submit(SHOP_ID, PLACED)

    assert order.cancel().printify_cancel_needed is False

    assert order.orders.cancelled == []
    [warning] = order.payloads("warning")
    assert warning["title"] == (
        "Printify order 28877318.1 is already in-production: cancel it in Printify yourself"
    )
