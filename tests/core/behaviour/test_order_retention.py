"""The ``retention`` job (customizable designs technical design, *Retention and backups*;
design.md, *Data retention*; ADR-0063; ADR-0078). 90 days after delivery, which covers the
return and case window, a custom order loses the buyer's photo, its versions and its proofs, and
the one-off product Printify made for its order, and the receipt's conversation keeps no words
(ADR-0069). ``order.json``, ``events.jsonl`` and the approved print file stay for reprints; older
backup snapshots age out on restic's normal retention schedule without history rewrites."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.orders.retention import (
    CLOSE_UNREPORTED_AFTER,
    KEEP_FOR,
    OLD_FOLLOW_UPS_DIR,
    clear_finished_orders,
    record_name,
)
from etsy_listings.core.clients.printify import (
    OrderCreateUncertainError,
    OrderLineItemSpec,
    OrderSpec,
    PrintifyApiError,
    ShippingAddress,
)
from etsy_listings.core.clients.printify.fakes import FakePrintifyClient, FakePrintifyOrderClient
from etsy_listings.core.conversations import ConversationStore, CustomRead, Message
from etsy_listings.core.orders import Parcel, transitions
from etsy_listings.core.orders.transitions import PrintifyStatus
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.sqlite import state_db

from tests.support.builders import set_shop_id
from tests.support.custom_order import BoughtOrder, custom_shop
from tests.support.orders import assert_regular_order_untouched, seed_regular_order
from tests.support.print_files import AT, approved_order, finishing_order, key_design

RECEIPT, OTHER = 4271093384, 2
SHOP_ID = 28877318
DAY = timedelta(days=1)
DELIVERED = AT + 9 * DAY
DUE = DELIVERED + KEEP_FOR
CANCELLED = AT + 2 * DAY


@dataclass(frozen=True)
class Finished(BoughtOrder):
    """An order to clear, and the shop at Printify, where creating an order adds its one-off
    product (spike 3)."""

    products: FakePrintifyClient = field(default_factory=FakePrintifyClient)
    printify: FakePrintifyOrderClient = field(default_factory=FakePrintifyOrderClient)

    def clear(self, now: datetime) -> None:
        """The retention job at ``now``."""
        clear_finished_orders(self.workspace, self.printify, self.products, now=now)

    @property
    def cleared_at(self) -> datetime | None:
        return self.part.buyer_data_deleted_at

    @property
    def files(self) -> set[str]:
        """The files left in the order's folder."""
        found = [path for path in self.folder.rglob("*") if path.is_file()]
        return {path.relative_to(self.folder).as_posix() for path in found}

    def placed(self) -> str:
        """The order at Printify, by its id there."""
        address = ShippingAddress(
            first_name="Sam", last_name="Buyer", country="US", address1="1 Elm", city="c", zip="z"
        )
        item = OrderLineItemSpec(706, 29, 1021, {"front": "https://images.printify.test/x.png"})
        spec = OrderSpec(external_id=str(self.receipt), line_items=(item,), address_to=address)
        return self.printify.create_order(SHOP_ID, spec)

    def on_hold(self) -> str:
        finishing_order(self.store, self.receipt, key_design())
        printify_id = self.placed()
        self.is_at_printify("on_hold", printify_id)
        return printify_id

    def is_at_printify(self, status: PrintifyStatus, printify_id: str) -> None:
        transitions.printify_status(
            self.store, self.receipt, status=status, printify_order_id=printify_id, at=AT
        )

    def ships(self, at: datetime, number: str) -> None:
        parcel = Parcel(number=number, carrier="USPS", pushed_at=at)
        transitions.shipment(self.store, self.receipt, parcel=parcel, at=at)

    def converses(self) -> None:
        said = Message(message_id="m1", sender="buyer", text="It's Biscuit", at=AT, recorded_at=AT)
        reading = {"messages": ["m1"], "by": "ai", "value": "changes", "change_notes": "Biscuit"}
        read = CustomRead.model_validate({"at": AT, "recorded_at": AT, **reading})
        ConversationStore(self.workspace).append(self.receipt, said, read)


@pytest.fixture
def other(workspace_root: Path) -> Finished:
    """The shop's other order, not taken in yet: a test brings it to an end."""
    set_shop_id(workspace_root, SHOP_ID)
    workspace = custom_shop(workspace_root)
    products = FakePrintifyClient()
    return Finished(workspace, OTHER, products, FakePrintifyOrderClient(products=products))


@pytest.fixture
def order(other: Finished) -> Finished:
    """An order delivered at ``DELIVERED``, with a buyer photo and a sent proof on disk."""
    order = replace(other, receipt=RECEIPT)
    order.is_at_printify("in_production", order.on_hold())
    order.ships(AT + 4 * DAY, "9400111")
    transitions.closed(order.store, RECEIPT, at=DELIVERED)
    for name in ("photo/buyer.jpg", "photo/crop.png", "proofs/1/design.png", "proofs/1/mockup.jpg"):
        _write(order.folder / name)
    return order


def _write(path: Path, words: str = "Biscuit, my late dog") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(words, encoding="utf-8")
    return path


def test_ninety_days_after_delivery_the_buyer_s_data_goes_and_the_record_stays(
    order: Finished,
) -> None:
    names = {"buyer_name": "Sam Buyer", "recipient_name": "Dana Price"}
    order.store.update(RECEIPT, lambda o: o.model_copy(update=names))
    samples = order.workspace.listing_samples_dir(order.part.listing)
    sample = _write(samples / "s1" / "photo.png", "the seller's sample")
    before = order.files

    order.clear(DUE - timedelta(minutes=1))
    assert (order.files, order.cleared_at, order.products.deleted) == (before, None, [])

    order.clear(DUE)
    assert order.folder == order.workspace.root / ".state" / "orders" / str(RECEIPT)
    assert order.files == {"print/print.png"}
    assert (order.status, order.cleared_at) == ("closed", DUE)
    receipt = order.store.require(RECEIPT)
    assert (receipt.buyer_name, receipt.recipient_name) == (None, None)
    [note] = [e for e in order.store.events(RECEIPT) if e.at == DUE]
    assert note.kind == "app"
    assert "print file is kept" in str(note.payload["note"])
    assert sample.is_file(), "a listing's samples are not buyer data"


def test_the_design_runs_lose_the_crops_and_candidates_but_keep_their_records(
    order: Finished,
) -> None:
    """The skill writes the photo crop and every candidate into the run folder, and a classify
    run's brief quotes the buyer."""
    run = order.folder / "runs" / f"{RECEIPT}-1"
    for name in ("run.json", "budget.json", "ledger.jsonl", "brief.txt", "crop.png", "nb/1.png"):
        _write(run / name, "{}")

    order.clear(DUE)

    assert sorted(p.name for p in run.iterdir()) == ["budget.json", "ledger.jsonl", "run.json"]


def test_the_conversation_keeps_who_wrote_when_but_no_words(order: Finished) -> None:
    order.converses()

    order.clear(DUE)

    conversation = order.conversation
    assert conversation.redacted
    assert [(m.message_id, m.text) for m in conversation.messages()] == [("m1", "")]
    reading = conversation.custom_reading("m1")
    assert reading is not None
    assert (reading.value, reading.change_notes) == ("changes", None)
    assert not order.workspace.conversation_file(RECEIPT).exists()
    stored = "SELECT payload_json FROM conversations WHERE receipt = ?"
    payloads = [str(row[0]) for row in state_db(order.workspace).rows(stored, (RECEIPT,))]
    assert payloads
    assert all("Biscuit" not in payload for payload in payloads)


def test_orders_not_yet_delivered_are_left_alone(other: Finished) -> None:
    finishing_order(other.store, OTHER, key_design())

    other.clear(AT + 365 * DAY)

    assert f"{layout.ORDER_VERSIONS_DIR}/v1.png" in other.files
    assert other.cleared_at is None


def test_a_regular_order_is_never_cleared(order: Finished) -> None:
    """Retention clears only a custom order's buyer data (ADR-0070, *Consequences*)."""
    before = seed_regular_order(order.workspace, at=DUE)

    order.clear(DUE)

    assert order.cleared_at == DUE
    assert_regular_order_untouched(order.workspace, before)


# ------------------------------------------------------------ copies a migration left


def test_a_migration_after_retention_clears_only_this_receipts_copies(order: Finished) -> None:
    workspace = order.workspace
    order.clear(DUE)
    order.converses()
    folder = workspace.migrations_dir() / "conversations-20261206T120000Z"
    # Named as the copies were before orders moved under .state/, and still are.
    original = record_name(workspace, workspace.order_events_file(RECEIPT))
    assert original == f"orders/{RECEIPT}/events.jsonl"
    copied = _write(folder / original)
    other = _write(folder / record_name(workspace, workspace.order_events_file(123)), "keep")

    order.clear(DUE + DAY)

    assert not copied.exists()
    assert other.read_text(encoding="utf-8") == "keep"
    assert order.conversation.messages()[0].text == ""


def test_the_copies_the_migrations_made_of_a_cleared_order_go_too(order: Finished) -> None:
    """``migrate orders`` copied the old ``order.json`` (the buyer's answers) and follow-up
    (ADR-0070); the state import archived the originals and may have left one in place."""
    workspace = order.workspace
    migrated = workspace.migrations_dir() / "orders-20261208T120000Z"
    follow_up = workspace.root / OLD_FOLLOW_UPS_DIR / f"{RECEIPT}.json"
    archive = workspace.legacy_backup_dir() / "20261217T143000Z"
    copies = [
        migrated / record_name(workspace, workspace.order_file(RECEIPT)),
        migrated / record_name(workspace, follow_up),
        archive / "orders" / str(RECEIPT) / "order.json",
        archive / "orders" / str(RECEIPT) / "events.jsonl",
        archive / "conversations" / f"{RECEIPT}.jsonl",
        workspace.conversation_file(RECEIPT),
    ]
    other = archive / "conversations" / "123.jsonl"
    for path in (*copies, other):
        _write(path)

    order.clear(DUE - DAY)
    assert all(copy.exists() for copy in copies)
    order.clear(DUE)

    assert [copy for copy in copies if copy.exists()] == []
    assert other.exists()


# ------------------------------------------------------- the one-off Printify product


def test_the_one_off_printify_product_is_deleted_once(order: Finished) -> None:
    [product] = list(order.products.products)

    order.clear(DUE)
    order.clear(DUE + DAY)

    assert order.products.deleted == [product]
    assert order.products.products == {}


def test_a_product_delete_that_fails_still_deletes_the_buyer_s_data_and_retries_next_day(
    order: Finished, monkeypatch: pytest.MonkeyPatch
) -> None:
    [product] = list(order.products.products)

    def unavailable(shop_id: int, product_id: str) -> None:
        raise PrintifyApiError(503, code=None, reason="Service Unavailable")

    with monkeypatch.context() as down:
        down.setattr(order.products, "delete_product", unavailable)
        order.clear(DUE)

    assert (order.files, order.cleared_at) == ({"print/print.png"}, None)
    order.clear(DUE + DAY)

    assert order.products.deleted == [product]
    assert order.cleared_at == DUE + DAY


def test_a_cancelled_order_s_printify_product_goes_once_its_printify_order_is_cancelled(
    other: Finished,
) -> None:
    """Fulfilment cancels the on-hold Printify order (plan PR 17). Until it has, the product
    stays and the order is tried again; the buyer's files go regardless."""
    other.on_hold()
    transitions.cancelled(other.store, OTHER, at=CANCELLED)
    [product] = list(other.products.products)
    due = CANCELLED + KEEP_FOR

    other.clear(due)
    assert not (other.folder / layout.ORDER_VERSIONS_DIR).exists()
    assert (other.products.deleted, other.cleared_at) == ([], None)

    other.change(printify_cancel_needed=False)
    other.clear(due + DAY)
    assert other.products.deleted == [product]
    assert other.cleared_at == due + DAY


def test_an_order_cancelled_while_its_printify_creates_timed_out_loses_their_products(
    other: Finished,
) -> None:
    """Both creates landed but no answer came, so the order has no Printify id
    (*Idempotency*); its products are found by the receipt as external id."""
    finishing_order(other.store, OTHER, key_design())
    other.change(printify_create_started=AT)
    for _ in range(2):
        other.printify.create_times_out = "landed"
        with pytest.raises(OrderCreateUncertainError):
            other.placed()
    transitions.cancelled(other.store, OTHER, at=CANCELLED)
    other.change(printify_cancel_needed=False)
    products = list(other.products.products)
    assert len(products) == 2

    other.clear(CANCELLED + KEEP_FOR)

    assert sorted(other.products.deleted) == products


# --------------------------------------------------- orders that were never delivered


def test_a_cancelled_order_s_buyer_data_goes_90_days_after_cancellation(other: Finished) -> None:
    """A cancelled order never delivers, so its clock starts at cancellation; design.md,
    *Data retention*, keeps no buyer data for good. Without a Printify order, Printify is
    never asked."""
    approved_order(other.store, OTHER, key_design())
    transitions.cancelled(other.store, OTHER, at=CANCELLED)
    versions = other.folder / layout.ORDER_VERSIONS_DIR

    other.clear(CANCELLED + KEEP_FOR - DAY)
    assert versions.is_dir()

    other.clear(CANCELLED + KEEP_FOR)
    assert not versions.exists()
    assert other.cleared_at == CANCELLED + KEEP_FOR
    assert other.products.deleted == []


def test_a_shipped_order_with_no_delivery_report_closes_60_days_after_its_last_shipment(
    other: Finished,
) -> None:
    other.on_hold()
    other.ships(AT + 4 * DAY, "9400222")
    last = AT + 34 * DAY
    other.ships(last, "9400333")

    other.clear(last + 59 * DAY)
    assert other.status == "shipped"

    closed_at = last + CLOSE_UNREPORTED_AFTER
    other.clear(closed_at)

    assert other.status == "closed"
    [closing] = [status for status in other.payloads("status") if status["to"] == "closed"]
    assert closing["unreported"] is True
    notes = [str(note.get("note")) for note in other.payloads("app")]
    assert "Closed: no delivery was reported in the 60 days after the last shipment." in notes

    other.clear(closed_at + KEEP_FOR)

    assert other.cleared_at == closed_at + KEEP_FOR
