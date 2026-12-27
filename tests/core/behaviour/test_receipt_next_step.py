"""A receipt's Next step, decided once for the order page and the Orders list: the first that
applies of approving in Printify, the custom part's Next card, the message due, a reply to
read, a review request to prepare, and where the follow-ups stand. Then what the step does about
its message to the buyer, in the seller's words: review it at the timeline's end, hand it off to
Etsy, wait while it is on its way, or settle a failure. Every case runs on a temp workspace's
real stores."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from etsy_listings.core.application.receipts import outbox
from etsy_listings.core.application.receipts.sendable import PanelKind
from etsy_listings.core.application.receipts.shown import (
    NextKind,
    NextStep,
    ReceiptShown,
    StepMessage,
    receipt_shown,
)
from etsy_listings.core.follow_ups import FollowUp, ReplyTurn, SentOrSkipped
from etsy_listings.core.orders import OrderStore, transitions
from etsy_listings.core.orders.model import PrintifyShip
from etsy_listings.core.orders.ship_by import suggested_date
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.custom_order import BoughtOrder
from tests.support.follow_ups import FollowUps
from tests.support.orders import Stage, advance_to

RECEIPT = 4269902219
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
HELD = "https://printify.com/app/store/1/orders/1?searchKey=4269902219.1"
BOUGHT = NOW - timedelta(days=6)
NOTE = "Hi Lena, your shirt is on its way!"

pytestmark = pytest.mark.custom_listing


ON_ITS_WAY = "Approved, sending soon"


@dataclass(frozen=True)
class Receipt:
    """The receipt under test: a regular or a custom order, and its outbox."""

    workspace: Workspace

    def regular(self, **fields: Any) -> None:
        ordered = {"receipt": RECEIPT, "ordered_at": BOUGHT, "buyer_first_name": "Lena"}
        FollowUps(self.workspace).save(FollowUp.model_validate({**ordered, **fields}))

    def shipped(self) -> None:
        self.regular(shipped_at=NOW - timedelta(hours=2))

    def custom(self, status: Stage, **more: Any) -> None:
        advance_to(OrderStore(self.workspace), RECEIPT, status, at=BOUGHT, **more)

    def change(self, **fields: object) -> None:
        FollowUps(self.workspace).update(RECEIPT, lambda f: f.model_copy(update=fields))

    def late(self) -> None:
        """Its ship-by date is tomorrow, and Printify expects to ship it in four days."""
        late = PrintifyShip(status="in-production", ships_at=NOW + timedelta(days=4))
        self.change(ship_by=NOW + timedelta(hours=20), printify_ship=late)

    def approve(self, kind: PanelKind = "shipped") -> None:
        outbox.approve(self.workspace, RECEIPT, kind, NOTE, now=NOW)

    def claim(self, now: datetime = NOW) -> str:
        claim = outbox.claim(self.workspace, RECEIPT, now=now).claim
        assert claim is not None
        return claim

    def fail(self, error: str, *, maybe_sent: bool, now: datetime = NOW) -> None:
        claim = self.claim(now)
        outbox.report_failed(self.workspace, RECEIPT, claim, error, maybe_sent=maybe_sent, now=now)

    def maybe_sent(self, kind: PanelKind = "shipped") -> None:
        self.approve(kind)
        self.fail("Etsy said nothing", maybe_sent=True)

    def checked_in(self) -> None:
        """Delivered and asked how it is, with no reply yet."""
        self.regular(
            shipped_at=NOW - timedelta(days=4),
            delivered_at=NOW - timedelta(days=2),
            messages={
                "shipped": SentOrSkipped(sent_at=NOW - timedelta(days=3)),
                "delivered": SentOrSkipped(sent_at=NOW - timedelta(days=1)),
            },
        )

    def unread_reply(self) -> None:
        """A reply to the check-in that the app gave up reading."""
        self.checked_in()
        BoughtOrder(self.workspace, RECEIPT).said("m1", "Hmm", NOW - timedelta(hours=1))
        self.change(replies=[ReplyTurn(message_id="m1", read_attempts=3)])

    def on_hold_in_printify(self) -> None:
        store = OrderStore(self.workspace)
        self.custom("approved")
        transitions.print_file_ready(store, RECEIPT, at=NOW)
        transitions.printify_status(
            store, RECEIPT, status="on_hold", printify_order_id="p1", at=NOW
        )

    def proof_sent_and_held(self) -> None:
        self.custom("proof_sent")
        self.change(printify_approval_url=HELD)

    def shown(self, now: datetime = NOW) -> ReceiptShown:
        shown = receipt_shown(self.workspace, RECEIPT, now=now)
        assert shown is not None
        return shown

    @property
    def step(self) -> NextStep:
        return self.shown().next_step


@pytest.fixture
def receipt(workspace: Workspace) -> Receipt:
    return Receipt(workspace)


Seed = Callable[[Receipt], object]

APPROVE = "Approve the order in Printify"
SHIPPED_NOTE = "Send Lena the shipped note"
ON_THE_WAY = {
    "shipped_at": NOW - timedelta(days=1),
    "messages": {"shipped": SentOrSkipped(sent_at=NOW - timedelta(hours=20))},
}

Step = tuple[NextKind, str, str | None, bool]
"""Its kind, its title, what its main button does, and whether the seller only waits."""

STEPS: dict[str, tuple[Seed, Step]] = {
    "a regular order held in Printify": (
        lambda r: r.regular(printify_approval_url=HELD),
        ("printify_approval", APPROVE, "printify", False),
    ),
    "a custom order's proof out": (
        lambda r: r.custom("proof_sent"),
        ("custom", "Waiting for Lena to reply", "etsy", True),
    ),
    "a custom order held in Printify by its own card": (
        Receipt.on_hold_in_printify,
        ("printify_approval", APPROVE, "printify", False),
    ),
    "a custom order before its card catches up with Printify": (
        Receipt.proof_sent_and_held,
        ("printify_approval", APPROVE, "printify", True),
    ),
    "a regular order's shipped note due": (
        Receipt.shipped,
        ("due_message", SHIPPED_NOTE, "etsy", False),
    ),
    "a shipped custom order's shipped note due": (
        lambda r: r.custom("shipped"),
        ("due_message", SHIPPED_NOTE, "etsy", False),
    ),
    "a reply the app couldn't read": (
        Receipt.unread_reply,
        ("reply", "Is Lena happy?", None, False),
    ),
    "a check-in with no reply, review available": (
        Receipt.checked_in,
        ("review_request", "Waiting for a reply", None, True),
    ),
    "a parcel on its way": (
        lambda r: r.regular(**ON_THE_WAY),
        ("standing", "On the way", None, True),
    ),
}


@pytest.mark.parametrize(("seed", "expected"), STEPS.values(), ids=STEPS)
def test_one_next_step_per_receipt(receipt: Receipt, seed: Seed, expected: Step) -> None:
    seed(receipt)

    step = receipt.step

    does = step.primary.does if step.primary else None
    assert (step.kind, step.title, does, receipt.shown().waiting) == expected


def test_the_custom_step_is_the_custom_parts_next_card(receipt: Receipt) -> None:
    receipt.custom("proof_sent")

    shown = receipt.shown()

    assert shown.presentation is not None
    card = shown.next_step.model_dump(exclude={"kind", "message"})
    assert card == shown.presentation.next.model_dump()


def test_the_due_step_carries_the_message_filled_for_the_order(receipt: Receipt) -> None:
    receipt.shipped()

    shown = receipt.shown()

    assert shown.next_step.body == shown.follow_up.message


def test_a_regular_order_held_in_printify_opens_its_held_order(receipt: Receipt) -> None:
    receipt.regular(printify_approval_url=HELD)

    step = receipt.step

    assert step.primary is not None
    assert step.body == "Approve this order to start production."
    assert step.primary.url == HELD


TO_REVIEW: dict[str, tuple[Seed, str, PanelKind, str]] = {
    "a follow-up due": (Receipt.shipped, "due_message", "shipped", "Review the note"),
    "a proof to send": (lambda r: r.custom("proof_ready"), "custom", "proof", "Review the proof"),
    "a custom message to send": (
        lambda r: r.custom("proof_sent"),
        "custom",
        "reminder",
        "Review the message",
    ),
    "a proof picked from several versions": (
        lambda r: r.custom("proof_ready", versions=2, picked="v2"),
        "custom",
        "proof",
        "Review Candidate B",
    ),
}


@pytest.mark.parametrize(("seed", "step", "kind", "review"), TO_REVIEW.values(), ids=TO_REVIEW)
def test_a_message_to_send_is_reviewed_at_the_timeline_end(
    receipt: Receipt, seed: Seed, step: str, kind: PanelKind, review: str
) -> None:
    seed(receipt)

    assert receipt.step.kind == step
    assert receipt.step.message == StepMessage(does="review", kind=kind, review=review)


def test_the_order_page_hands_off_a_message_it_drafted_nothing_for(receipt: Receipt) -> None:
    receipt.shipped()

    step = receipt.shown().next_step_beside(None)

    assert step.message == StepMessage(does="hand_off", kind="shipped")


def test_the_order_page_reviews_the_message_it_drafted(receipt: Receipt) -> None:
    receipt.custom("proof_ready")

    step = receipt.shown().next_step_beside("reminder")

    assert step.message == StepMessage(does="review", kind="reminder", review="Review the message")


def test_a_send_button_before_the_order_knows_its_message_hands_off(receipt: Receipt) -> None:
    receipt.custom("awaiting_review", current=False)

    step = receipt.step

    assert step.primary is not None
    assert (step.kind, step.primary.does) == ("custom", "etsy")
    assert step.message == StepMessage(does="hand_off", kind=None)


@pytest.mark.parametrize(
    "fields", [{"printify_approval_url": HELD}, ON_THE_WAY], ids=["Printify approval", "standing"]
)
def test_a_step_that_sends_nothing_has_no_message(
    receipt: Receipt, fields: dict[str, object]
) -> None:
    receipt.regular(**fields)

    assert receipt.step.message is None


GOING: dict[str, tuple[Seed, str]] = {
    "approved": (lambda _: None, ON_ITS_WAY),
    "sending": (lambda r: r.claim(), "Sending…"),
    "retrying": (lambda r: r.fail("No Send", maybe_sent=False), "Not sent yet, trying again"),
    "sent, not read back": (
        lambda r: outbox.report_sent(r.workspace, RECEIPT, r.claim(), None, now=NOW),
        "Sent, checking Etsy",
    ),
}


@pytest.mark.parametrize(("seed", "says"), GOING.values(), ids=GOING)
def test_a_message_on_its_way_is_waited_for(receipt: Receipt, seed: Seed, says: str) -> None:
    receipt.shipped()
    receipt.approve()
    seed(receipt)

    assert receipt.step.kind == "on_its_way"
    assert receipt.step.message == StepMessage(does="wait", kind="shipped", says=says)


def test_a_send_that_may_have_gone_is_settled_from_its_review(receipt: Receipt) -> None:
    receipt.shipped()
    receipt.maybe_sent()

    assert receipt.step.kind == "due_message"
    assert receipt.step.message == StepMessage(
        does="settle",
        kind="shipped",
        review="Review the note",
        says="Not sent: open the order",
        error="Couldn't confirm it went: check the conversation.",
    )


def test_a_send_given_up_on_says_why_it_didnt_go(receipt: Receipt) -> None:
    receipt.shipped()
    receipt.approve()
    receipt.fail("No Send button.", maybe_sent=False)
    later = NOW + outbox.RETRY_FOR

    receipt.fail("No Send button.", maybe_sent=False, now=later)

    message = receipt.shown(later).next_step.message
    assert message is not None
    assert (message.does, message.error) == ("settle", "Not sent: No Send button.")


def test_a_failure_beside_a_step_of_its_own_keeps_that_steps_buttons(receipt: Receipt) -> None:
    receipt.custom("proof_ready")
    receipt.maybe_sent("proof")
    receipt.change(printify_approval_url=HELD)

    step = receipt.step

    assert step.kind == "printify_approval"
    assert step.message is not None
    assert (step.message.does, step.message.review) == ("settle", None)


def test_a_late_order_waits_for_the_message_on_its_way_before_its_date_moves(
    receipt: Receipt,
) -> None:
    receipt.custom("proof_ready")
    receipt.late()
    receipt.approve("proof")

    assert receipt.step.kind == "ship_by"
    assert receipt.step.message == StepMessage(does="wait", kind="proof", says=ON_ITS_WAY)
    held = "Another message is on its way: the date can move once it's sent."
    assert receipt.shown().ship_by_held == held


def test_a_late_order_with_a_failed_message_settles_it_first(receipt: Receipt) -> None:
    receipt.custom("proof_ready")
    receipt.late()
    receipt.maybe_sent("proof")

    step = receipt.step

    assert step.message is not None
    assert (step.kind, step.message.review) == ("custom", "Review the proof")
    held = "A message to the buyer didn't send: settle it in the timeline first."
    assert receipt.shown().ship_by_held == held


def test_a_new_ship_by_date_on_its_way_holds_the_date(receipt: Receipt) -> None:
    receipt.regular()
    receipt.late()
    before = receipt.shown()
    to = suggested_date(FollowUps(receipt.workspace).require(RECEIPT), NOW)
    outbox.approve(receipt.workspace, RECEIPT, outbox.SHIP_BY, "", ship_by_to=to, now=NOW)

    after = receipt.shown()

    assert (before.next_step.kind, before.next_step.message, before.ship_by_held) == (
        "ship_by",
        None,
        None,
    )
    on_its_way = StepMessage(does="wait", kind="ship-by-extended", says=ON_ITS_WAY)
    assert after.next_step.message == on_its_way
    assert after.ship_by_held == (
        "The new date and its note are on their way: the timeline shows how it went."
    )
