"""A buyer reply from capture to the order moving on (design.md, *Reply*, *Revise*), through
``buyer_replies`` alone: its design runs are a recording fake, so no T3 Code and no queue
threads are involved."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from etsy_listings.core.application.orders import buyer_replies
from etsy_listings.core.application.orders.buyer_replies import (
    AgentReading,
    Reading,
    SellerReading,
)
from etsy_listings.core.conversations import CustomRead
from etsy_listings.core.errors import ConflictError, MissingError
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.custom_order import RECEIPT, BoughtOrder, message
from tests.support.orders import advance_to, order_run

SENT = datetime(2026, 12, 2, 18, 30, tzinfo=UTC)
NOW = SENT + timedelta(hours=2)

pytestmark = pytest.mark.custom_listing


@dataclass(frozen=True)
class Answered(BoughtOrder):
    """An order whose first proof went out. ``asked`` is what its replies' readings started,
    in order: it stands in for the design runs."""

    asked: list[tuple[str, str]] = field(default_factory=list)

    def edit(self, receipt: int, *, notes: str, at: datetime) -> None:
        self.asked.append(("edit", notes))

    def read(self, reading: AgentReading | SellerReading) -> CustomRead:
        """The reading applied, as the conversation keeps it."""
        buyer_replies.apply_reading(self.workspace, RECEIPT, reading, self, at=NOW)
        return self.conversation.custom_readings()[-1]

    @property
    def unread(self) -> bool:
        return buyer_replies.unread(self.workspace, RECEIPT)


@pytest.fixture
def order(workspace: Workspace) -> Answered:
    order = Answered(workspace)
    advance_to(order.store, RECEIPT, "awaiting_review", at=SENT - timedelta(days=1))
    advance_to(order.store, RECEIPT, "proof_sent", at=SENT)
    return order


SELLER = message("s1", "An answer.", sender="seller")


def test_new_buyer_messages_are_recorded_once_and_wait_to_be_read(order: Answered) -> None:
    first = [message("m1", "Could his collar be red?"), message("m2", "And bigger ears")]

    captured = order.capture(*first, message("m1", "Could his collar be red?"), at=NOW)
    again = order.capture(*first, at=NOW)

    assert (captured.recorded, captured.classify_run) == (["m1", "m2"], None)
    assert (again.recorded, again.duplicates) == ([], ["m1", "m2"])
    turns = order.store.require(RECEIPT).turns("custom")
    assert [turn.message_id for turn in turns] == ["m1", "m2"]
    assert order.unread
    assert [(m.message_id, m.sender, m.recorded_at) for m in order.conversation.messages()] == [
        ("m1", "buyer", NOW),
        ("m2", "buyer", NOW),
    ]
    assert order.payloads("app") == []


def test_a_message_on_an_order_not_waiting_on_the_buyer_is_only_recorded(order: Answered) -> None:
    order.read(AgentReading(["m0"], "approval", "", None))

    assert order.capture(message("m1", "Thanks!"), at=NOW).recorded == ["m1"]

    assert order.asked == []
    assert order.store.require(RECEIPT).replies == []


def test_a_capture_asks_for_the_attachments_not_yet_saved(order: Answered) -> None:
    url = "https://i.etsystatic.com/1.jpg"

    captured = order.capture(message("m1", "", attachments=[url]), at=NOW)

    assert [(a.message_id, a.url) for a in captured.attachments] == [("m1", url)]


def test_a_change_request_within_the_free_revisions_starts_the_edit(order: Answered) -> None:
    order.capture(message("m1", "Red collar?"), at=NOW)

    read = order.read(AgentReading(["m1"], "changes", "Make the collar red.", None))

    assert order.status == "changes_requested"
    assert order.asked == [("edit", "Make the collar red.")]
    assert (read.by, read.messages, read.change_notes) == ("ai", ["m1"], "Make the collar red.")
    assert read.action == "Uses 1 of 2 free revisions: the design agent edits it"
    said = order.conversation
    assert buyer_replies.reading_of(said, "m1") == Reading("changes", read.action, by_seller=False)
    assert buyer_replies.change_notes(said) == "Make the collar red."
    assert not [e for e in order.store.events(RECEIPT) if "classified" in e.payload]


def test_a_reply_stays_unread_while_a_classify_run_left_from_before_is_in_hand(
    order: Answered,
) -> None:
    assert not order.unread

    order_run(order.workspace, RECEIPT, job="classify", notes="Hi", at=NOW, messages=["m1"])

    assert order.unread


def test_not_right_reruns_the_reply_as_the_seller_reads_it(order: Answered) -> None:
    order.capture(message("m1", "Is the collar red?"), at=NOW)
    order.read(AgentReading(["m1"], "note", "Is the collar red?", None))

    rerun = order.read(SellerReading("m1", "changes"))

    assert order.status == "changes_requested"
    assert order.asked == [("edit", "Is the collar red?")]
    assert (rerun.by, rerun.previous, rerun.change_notes) == (
        "seller",
        "note",
        "Is the collar red?",
    )
    assert rerun.note == "Re-run as Changes requested."
    reading = buyer_replies.reading_of(order.conversation, "m1")
    assert reading == Reading("changes", None, by_seller=True)


def test_a_reading_after_the_order_moved_on_is_recorded_and_changes_nothing(
    order: Answered,
) -> None:
    order.capture(message("m1", "Love it"), at=NOW)
    order.read(AgentReading(["m1"], "approval", "", None))

    late = order.read(SellerReading("m1", "question"))

    assert order.status == "approved"
    assert late.note == "Marked as Question. Nothing changed: the order is approved."


def test_not_right_names_a_buyer_message_on_the_order(order: Answered) -> None:
    order.capture(SELLER, at=NOW)

    with pytest.raises(MissingError, match="has no message"):
        order.read(SellerReading("nope", "approval"))
    with pytest.raises(ConflictError, match="is the seller's, not the buyer's"):
        order.read(SellerReading("s1", "approval"))


def test_the_latest_reply_says_whether_the_seller_answered_it(order: Answered) -> None:
    order.capture(message("m1", "A question?"), at=NOW)

    latest = buyer_replies.latest_reply(order.conversation)
    assert latest is not None
    assert (latest.message.text, latest.reading, latest.answered) == ("A question?", None, False)
    order.capture(SELLER, at=NOW)
    answered = buyer_replies.latest_reply(order.conversation)
    assert answered is not None
    assert answered.answered
