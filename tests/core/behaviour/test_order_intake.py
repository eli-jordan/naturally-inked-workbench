"""Intake turns paid Etsy receipts on custom listings into orders (technical
design, *Intake*), driven through the Etsy receipts fake seeded with spike 1's
test order (plan P4): two photo slots under one question, a text answer, no
buyer email."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, override

import pytest

from etsy_listings.core.application.orders.intake import intake_alert, take_in_receipts
from etsy_listings.core.application.receipts import receipt as receipts
from etsy_listings.core.application.receipts.shown import listed
from etsy_listings.core.clients.etsy.fakes import FakeEtsyReceiptClient
from etsy_listings.core.clients.etsy.personalization import PersonalizationQuestion
from etsy_listings.core.clients.etsy.receipts import Receipt
from etsy_listings.core.clients.etsy.transport import EtsyApiError
from etsy_listings.core.conversations import CHECKOUT_NOTE
from etsy_listings.core.engine.stages.etsy_personalization import (
    AppliedQuestion,
    record_question_texts,
)
from etsy_listings.core.orders import CustomPart, ReceiptFields, Status, Variant, new_event
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.builders import edit_listing, set_etsy_shop_id
from tests.support.custom_order import BoughtOrder, custom_shop
from tests.support.etsy_cassettes import cassette
from tests.support.follow_ups import FollowUps, stored_receipts
from tests.support.listings import applied

SHOP_ID = 67961328
CUSTOM_LISTING_ID = 4630158848
"""Spike 1's listing, which the cassette's transaction names."""
PHOTO_QUESTION_ID = 1463201270401
NAME_QUESTION_ID = 1463201270403
UPLOADS = "https://i.etsystatic.com/ipf"
MAIN_PHOTO = f"{UPLOADS}/0a0a0a/9000000001/ipf_fullxfull.9000000001_test0001.jpg?version=0"
EXTRA_ANGLE = f"{UPLOADS}/0b0b0b/9000000002/ipf_fullxfull.9000000002_test0002.jpg?version=0"
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
BLACK_S = Variant(colour="Black", size="S")

PHOTO = {
    "id": "photo",
    "type": "photo",
    "label": "Photo of your pet",
    "required": True,
    "fills": "subject",
}
NAME = {
    "id": "name",
    "type": "text",
    "label": "Name to add (optional)",
    "max_length": 12,
    "fills": "name",
}


def _paid(**fields: Any) -> Receipt:
    return Receipt.model_validate({**cassette("receipt-paid.json"), **fields})


RECEIPT = _paid().receipt_id


def _bought() -> dict[str, Any]:
    """The receipt's one transaction, as Etsy sends it."""
    transaction: dict[str, Any] = cassette("receipt-paid.json")["transactions"][0]
    return transaction


class Etsy(FakeEtsyReceiptClient):
    """Remembers each ``since`` intake asked for; while ``down``, it answers 503. ``undated``
    is listed at every ask, whatever its time."""

    def __init__(self) -> None:
        super().__init__()
        self.since: list[int] = []
        self.down = False
        self.undated: Receipt | None = None

    @override
    def receipts_changed_since(self, shop_id: int, since: int) -> list[Receipt]:
        if self.down:
            raise EtsyApiError(503, error="Etsy is down")
        self.since.append(since)
        found = super().receipts_changed_since(shop_id, since)
        return [self.undated] if self.undated else found


class Shop:
    """The shop whose custom listing is spike 1's on Etsy, and the intake job over it.
    ``files`` are the buyer's uploads by Etsy's public URL, ``fetched`` those downloaded."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.etsy = Etsy()
        self.files = {MAIN_PHOTO: b"main-jpeg", EXTRA_ANGLE: b"extra-jpeg"}
        self.fetched: list[str] = []

    def intake(self, *seen: Receipt, at: datetime = NOW) -> Any:
        """One run of the job, Etsy having ``seen`` as well as what it had."""
        for receipt in seen:
            self.etsy.seed_receipt(SHOP_ID, receipt)
        self.fetched.clear()
        return take_in_receipts(self.workspace, self.etsy, fetch_photo=self._fetch, now=lambda: at)

    def _fetch(self, url: str) -> bytes:
        self.fetched.append(url)
        return self.files[url]

    def order(self, receipt: int = RECEIPT) -> BoughtOrder:
        return BoughtOrder(self.workspace, receipt)

    def stored(self, receipt: int = RECEIPT) -> tuple[object, ...]:
        """The order as stored: its snapshot, its events and its folder."""
        order = self.order(receipt)
        snapshot = order.store.require(receipt).model_dump_json(by_alias=True)
        return snapshot, order.store.events(receipt), order.folder.exists()

    def lose(self, photo: str) -> None:
        del self.files[photo]

    def deployed(self, questions: list[dict[str, Any]], ids: list[int]) -> None:
        """Records ``questions`` under the Etsy ids a deploy got for them, as the
        ``etsy_personalization`` stage does."""
        kind = "text_input"
        asked = [
            AppliedQuestion(id=q["id"], type=kind, text=q["label"], required=False)
            for q in questions
        ]
        made = [
            PersonalizationQuestion(question_id=i, question_type=kind, question_text=q["label"])
            for q, i in zip(questions, ids, strict=True)
        ]
        record_question_texts(self.workspace, LISTING, asked, made)


@pytest.fixture
def shop(workspace_root: Path) -> Shop:
    set_etsy_shop_id(workspace_root, SHOP_ID)
    shop = Shop(custom_shop(workspace_root, questions=[PHOTO, NAME]))
    applied(shop.workspace, etsy_listing_id=CUSTOM_LISTING_ID)
    shop.deployed([PHOTO, NAME], [PHOTO_QUESTION_ID, NAME_QUESTION_ID])
    return shop


# ------------------------------------------------------------------------ a new order


def test_a_paid_receipt_on_a_custom_listing_becomes_one_order_that_asks_for_its_photo_check(
    shop: Shop,
) -> None:
    bought = {**_bought(), "quantity": 2}

    shop.intake(_paid(transactions=[bought]))

    assert stored_receipts(shop.workspace) == [RECEIPT]
    order = shop.order()
    whole, part = order.store.require(RECEIPT), order.part
    assert (whole.buyer_first_name, part.listing, part.quantity) == ("Test", LISTING, 2)
    assert whole.ship_by == datetime.fromtimestamp(1796684340, UTC), "as Etsy expects its item"
    assert (part.variant.colour, part.variant.size) == ("Black", "S")
    assert part.answers == {"photo": "photo/1.jpg", "name": "Biscuit"}
    assert (order.folder / "photo" / "1.jpg").read_bytes() == b"main-jpeg"
    assert (order.folder / "photo" / "2.jpg").read_bytes() == b"extra-jpeg"

    assert part.status == "photo_check"
    events = order.store.events(RECEIPT)
    assert [(e.kind, e.payload.get("to")) for e in events] == [
        ("status", "paid"),
        ("order", None),
        ("status", "photo_check"),
    ]
    placed = events[1].payload
    assert (placed["colour"], placed["size"], placed["photos"]) == ("Black", "S", 2)
    assert placed["answers"] == {"photo": "photo/1.jpg", "name": "Biscuit"}
    assert events[2].payload["job"] == "photo-check"
    assert [(run.job, run.state) for run in order.runs] == [("photo-check", "queued")]


def test_a_second_run_creates_nothing_downloads_nothing_and_keeps_the_checkout_note_once(
    shop: Shop,
) -> None:
    note = "It's Biscuit, our Frenchie!"
    assert shop.intake(_paid(message_from_buyer=note)).created == (RECEIPT,)
    before = shop.stored()

    again = shop.intake()

    assert (again.created, shop.fetched) == ((), [])
    assert shop.stored() == before
    [message] = shop.order().conversation.messages()
    assert (message.message_id, message.sender) == (CHECKOUT_NOTE, "buyer")
    assert (message.text, message.at_checkout) == (note, True)


def test_a_receipt_with_a_custom_and_a_stock_item_is_one_order_with_both_and_a_custom_part(
    shop: Shop,
) -> None:
    """ADR-0070, *One intake*: every paid receipt is one order; a custom listing on it adds the
    custom part."""
    custom = _bought()
    stock = {**custom, "transaction_id": 5328706840, "listing_id": 4630158849, "variations": []}

    shop.intake(_paid(transactions=[custom, stock]))

    order = shop.order().store.require(RECEIPT)
    assert [i.transaction_id for i in order.items] == [custom["transaction_id"], 5328706840]
    assert order.custom is not None
    assert order.custom.listing == LISTING
    before = shop.stored()
    shop.intake()
    assert shop.stored() == before


def test_a_receipt_with_only_stock_items_is_an_order_without_a_custom_part(shop: Shop) -> None:
    stock = {**_bought(), "listing_id": 4630158849}

    result = shop.intake(_paid(transactions=[stock]))

    order = shop.order().store.require(RECEIPT)
    assert (order.buyer_first_name, order.custom) == ("Test", None)
    assert [i.transaction_id for i in order.items] == [stock["transaction_id"]]
    assert (result.created, shop.fetched) == ((), [])
    assert not shop.order().folder.exists()
    before = shop.stored()
    shop.intake()
    assert shop.stored() == before


def test_a_listing_set_back_to_stock_takes_orders_without_a_custom_part(shop: Shop) -> None:
    edit_listing(shop.workspace.root, kind="stock", custom=None)

    assert shop.intake(_paid()).created == ()

    assert shop.order().store.require(RECEIPT).custom is None


def test_a_receipt_not_yet_paid_waits_for_the_run_that_sees_it_paid(shop: Shop) -> None:
    shop.intake(_paid(status="Payment Processing", is_paid=False))
    assert stored_receipts(shop.workspace) == []

    assert shop.intake(_paid()).created == (RECEIPT,)


def test_a_second_custom_item_on_the_receipt_is_named_in_a_warning_not_lost(shop: Shop) -> None:
    """An order is one receipt: the first custom item is designed, and the seller is
    told about the others."""
    second = {**_bought(), "transaction_id": 5328706839}

    shop.intake(_paid(transactions=[_bought(), second]))

    [warning] = shop.order().payloads("warning")
    assert warning["title"] == "More custom items on this receipt than this order designs"
    assert warning["items"] == [{"listing": LISTING, "transaction": 5328706839}]


# ------------------------------------------------------- which question an answer is to


def test_answers_match_by_the_text_the_buyer_saw_after_the_questions_were_reworded(
    shop: Shop,
) -> None:
    """Etsy gives every question a new id on each write (spike 8): the order placed
    before the rewording names the old ids, the one after names the new."""
    reworded = [{**PHOTO, "label": "A clear photo of your pet"}, {**NAME, "label": "Pet's name"}]
    custom_shop(shop.workspace.root, questions=reworded)
    shop.deployed(reworded, [1463201270405, 1463201270407])
    later = _bought()
    for variation in later["variations"]:
        if variation["question_id"] is not None:
            variation["question_id"] += 4

    shop.intake(_paid(), _paid(receipt_id=4259189799, transactions=[later]))

    for receipt in (RECEIPT, 4259189799):
        answers = shop.order(receipt).part.answers
        assert answers == {"photo": "photo/1.jpg", "name": "Biscuit"}


def test_an_answer_under_an_id_no_deploy_recorded_matches_by_text_or_is_kept_with_a_warning(
    shop: Shop,
) -> None:
    """A deploy that stopped after Etsy's write, before ``generated.yaml``, left the
    ids unrecorded; a text answer still names its question."""
    shop.workspace.generated_file(LISTING).unlink()

    shop.intake(_paid())

    order = shop.order()
    assert order.part.answers == {"name": "Biscuit"}
    [warning] = order.payloads("warning")
    assert warning["unmatched"] == ["Main photo: photo/1.jpg", "Extra angle: photo/2.jpg"]
    assert (order.folder / "photo" / "2.jpg").read_bytes() == b"extra-jpeg"


# ---------------------------------------------------------------- crashes and failures


def test_an_order_a_crash_left_at_paid_gets_its_order_event_and_photo_check(shop: Shop) -> None:
    order = shop.order()
    order.bought(NOW, variant=BLACK_S, answers={"name": "Biscuit"})

    assert shop.intake(_paid()).created == ()

    assert order.status == "photo_check"
    assert [e.kind for e in order.store.events(RECEIPT)] == ["status", "order", "status"]


def test_a_crash_before_the_events_landed_gets_them_all_back_on_the_next_run(shop: Shop) -> None:
    """The order was written and the process died before its events: the next run makes
    the status, Order placed and the warnings again from the receipt, and the conversation keeps
    the checkout note once."""
    shop.intake(_paid(message_from_buyer="It's Biscuit!"))
    order = shop.order()
    snapshot = json.loads(order.store.require(RECEIPT).model_dump_json(by_alias=True))
    snapshot["custom"]["status"] = "paid"
    with state_db(shop.workspace).write() as conn:
        written = (json.dumps(snapshot), RECEIPT)
        conn.execute("UPDATE orders SET payload_json = ? WHERE receipt = ?", written)
        conn.execute("DELETE FROM order_events WHERE receipt = ?", (RECEIPT,))

    shop.intake()

    assert [e.kind for e in order.store.events(RECEIPT)] == ["status", "order", "status"]
    assert [m.text for m in order.conversation.messages()] == ["It's Biscuit!"]
    assert shop.fetched == [], "the photos it already saved are kept"


def test_each_run_asks_only_for_receipts_changed_since_the_last_with_an_hour_s_overlap(
    shop: Shop,
) -> None:
    """The watermark is on disk, so a restarted server does not re-read the shop."""
    shop.intake()
    shop.intake(at=NOW + timedelta(hours=1))

    asked = [NOW - timedelta(days=30), NOW - timedelta(hours=1)]
    assert shop.etsy.since == [int(since.timestamp()) for since in asked]


def test_a_receipt_whose_photo_failed_is_no_order_until_the_next_run_reads_it_again(
    shop: Shop,
) -> None:
    """The rest go ahead. A custom receipt never reads as a regular order: no follow-up becomes
    due or is read for it, and the Orders page doesn't list it, until its custom part exists."""
    failing = _paid(updated_timestamp=int(NOW.timestamp()) - 600)
    without_photo = {**_bought(), "variations": _bought()["variations"][:2]}
    other = _paid(receipt_id=4259189800, transactions=[without_photo])
    shop.lose(MAIN_PHOTO)

    assert shop.intake(failing, other).created == (other.receipt_id,)

    assert shop.order().store.load(RECEIPT) is None
    assert FollowUps(shop.workspace).load(RECEIPT) is None
    assert [shown.receipt.receipt for shown in listed(shop.workspace, now=NOW)] == [
        other.receipt_id
    ]

    shop.files[MAIN_PHOTO] = b"main-jpeg"
    shop.intake(at=NOW + timedelta(hours=1))

    assert failing.updated_timestamp is not None
    assert shop.etsy.since[-1] <= failing.updated_timestamp
    order = shop.order()
    assert order.status == "photo_check"
    items = [i.transaction_id for i in order.store.require(RECEIPT).items]
    assert items == [t.transaction_id for t in failing.transactions]
    found = receipts.load(shop.workspace, RECEIPT)
    assert found is not None
    assert found.phase == "custom"


def test_a_failed_receipt_without_a_change_time_doesn_t_rewind_to_the_shop_s_history(
    shop: Shop,
) -> None:
    shop.etsy.undated = _paid(updated_timestamp=None)
    shop.lose(MAIN_PHOTO)

    shop.intake()
    shop.intake(at=NOW + timedelta(hours=1))

    assert shop.etsy.since[-1] == shop.etsy.since[0]


def test_three_failed_syncs_in_a_row_raise_the_intake_alert_and_a_good_sync_clears_it(
    shop: Shop,
) -> None:
    alerts: list[str | None] = []
    shop.etsy.down = True
    for _ in range(3):
        with pytest.raises(EtsyApiError):
            shop.intake()
        alerts.append(intake_alert(shop.workspace))

    first, second, third = alerts
    assert (first, second) == (None, None)
    assert third is not None
    assert "last 3 order syncs" in third
    assert "Etsy is down" in third

    shop.etsy.down = False
    shop.intake()

    assert intake_alert(shop.workspace) is None


def test_a_sync_where_a_receipt_failed_counts_as_failed(shop: Shop) -> None:
    shop.lose(MAIN_PHOTO)

    for _ in range(3):
        shop.intake(_paid())

    alert = intake_alert(shop.workspace)
    assert alert is not None
    assert f"receipt {RECEIPT}" in alert


# --------------------------------------------------------------------- cancelled on Etsy


def _cancelled(status: str = "Canceled") -> Receipt:
    return _paid(status=status, updated_timestamp=int(NOW.timestamp()) + 60)


def _at_printify(order: BoughtOrder, status: Status) -> None:
    """The order as the steps after intake would leave it."""
    part = CustomPart(receipt=RECEIPT, listing=LISTING, variant=BLACK_S, status=status)
    fields = ReceiptFields(receipt=RECEIPT, ordered_at=NOW, printify_order_id="65f1c0de")
    order.store.create_custom(part, new_event("status", NOW, to=status), fields=fields)


@pytest.mark.parametrize("status", ["Canceled", "Fully Refunded"])
def test_a_cancelled_receipt_moves_its_order_to_cancelled(shop: Shop, status: str) -> None:
    shop.intake(_paid())

    shop.intake(_cancelled(status))

    part = shop.order().part
    assert (part.status, part.printify_cancel_needed) == ("cancelled", False)


def test_cancelling_an_order_on_hold_in_printify_records_that_printify_s_needs_cancelling(
    shop: Shop,
) -> None:
    _at_printify(shop.order(), "on_hold_in_printify")

    shop.intake(_cancelled())

    part = shop.order().part
    assert (part.status, part.printify_cancel_needed) == ("cancelled", True)


def test_a_receipt_cancelled_before_intake_is_a_cancelled_order_with_no_custom_part(
    shop: Shop,
) -> None:
    shop.intake(_cancelled())

    order = shop.order().store.require(RECEIPT)
    assert (order.cancelled_at, order.custom) == (NOW, None)


def test_an_order_cancelled_in_production_is_flagged_to_the_seller_once(shop: Shop) -> None:
    """design.md, *Flow*: an order already in production is flagged, not cancelled."""
    _at_printify(shop.order(), "in_production")

    shop.intake(_cancelled())
    shop.intake()

    assert shop.order().status == "in_production"
    assert [warning["title"] for warning in shop.order().payloads("warning")] == [
        "Cancelled on Etsy while in production: cancel it in Printify yourself"
    ]
