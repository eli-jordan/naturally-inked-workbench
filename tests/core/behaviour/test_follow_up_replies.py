"""Buyer replies to the delivered check-in: which messages of a capture the follow-up points
at, and the seller's actions over its messages. How a reply is read is in
``test_reading_turns``."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from etsy_listings.core.application.follow_ups import actions
from etsy_listings.core.application.receipts.reports import record_captured
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.follow_ups import FollowUp, Reply, SentOrSkipped, replies
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.custom_order import BoughtOrder, message
from tests.support.follow_ups import FollowUps

RECEIPT = 4270000001
CHECKED_IN = datetime(2026, 12, 3, 10, 0, 30, tzinfo=UTC)
NOW = CHECKED_IN + timedelta(hours=3)


@pytest.fixture
def order(workspace: Workspace) -> BoughtOrder:
    checked_in = FollowUp(
        receipt=RECEIPT,
        ordered_at=CHECKED_IN - timedelta(days=8),
        buyer_first_name="Sam",
        shipped_at=CHECKED_IN - timedelta(days=5),
        delivered_at=CHECKED_IN - timedelta(days=1),
        messages={"delivered": SentOrSkipped(sent_at=CHECKED_IN)},
    )
    FollowUps(workspace).save(checked_in)
    return BoughtOrder(workspace, RECEIPT)


def _replies(order: BoughtOrder) -> list[Reply]:
    return replies(order.follow_up, order.conversation)


def test_buyer_messages_after_the_check_in_are_recorded_once(order: BoughtOrder) -> None:
    """Etsy shows minutes, so a reply in the check-in's own minute counts."""
    same_minute, later = CHECKED_IN.replace(second=0), CHECKED_IN + timedelta(hours=2)
    messages = [
        message("old", "When will it ship?", CHECKED_IN - timedelta(days=4)),
        message("ours", "How do you like it?", CHECKED_IN, "seller"),
        message("same-minute", "Got it!", same_minute),
        message("later", "Love it", later),
        message("blank", "  ", CHECKED_IN + timedelta(hours=1)),
    ]

    for _ in range(2):
        order.capture(*messages, at=NOW)
        turns = [t.message_id for t in order.follow_up.turns("follow_up")]
        assert turns == ["same-minute", "later"]
    assert [(r.text, r.at) for r in _replies(order)] == [
        ("Got it!", same_minute),
        ("Love it", later),
    ]


def test_a_capture_with_a_reply_keeps_the_turn_for_a_seller_message_it_could_not_place(
    order: BoughtOrder,
) -> None:
    later = CHECKED_IN + timedelta(hours=1)
    unplaced = message("s1", "Glad the parcel found you, Sam!", later, "seller")
    reply = message("m1", "Love it", later + timedelta(minutes=5))

    order.capture(unplaced, reply, at=NOW)

    turns = [(turn.message_id, turn.vocabulary) for turn in order.follow_up.replies]
    assert turns == [("s1", "sent"), ("m1", "follow_up")]
    assert [r.message_id for r in _replies(order)] == ["m1"]


def test_only_a_followed_order_that_was_checked_in_has_replies(order: BoughtOrder) -> None:
    FollowUps(order.workspace).update(RECEIPT, lambda f: f.model_copy(update={"messages": {}}))

    order.said("m1", "Hi", NOW)

    assert order.follow_up.turns("follow_up") == []
    unknown = record_captured(order.workspace, 1, [message("m1", "Hi", NOW)], at=NOW)
    assert unknown is None


def test_a_message_is_marked_sent_once(order: BoughtOrder) -> None:
    first = SentOrSkipped(sent_at=NOW, message_id="e1")
    actions.mark_sent(order.workspace, RECEIPT, "shipped", first)
    later = SentOrSkipped(sent_at=NOW + timedelta(hours=1), message_id="e2")
    actions.mark_sent(order.workspace, RECEIPT, "shipped", later)

    assert order.follow_up.message("shipped") == first


def test_a_skip_can_be_undone_but_a_sent_message_cant_be_skipped(order: BoughtOrder) -> None:
    actions.skip(order.workspace, RECEIPT, "review-request")
    assert order.follow_up.message("review-request").skipped == "seller"

    actions.unskip(order.workspace, RECEIPT, "review-request")
    assert order.follow_up.message("review-request") == SentOrSkipped()

    with pytest.raises(RefusedError, match="already sent"):
        actions.skip(order.workspace, RECEIPT, "delivered")


def test_undoing_leaves_a_message_skipped_as_too_late(order: BoughtOrder) -> None:
    FollowUps(order.workspace).update(
        RECEIPT, lambda f: f.with_message("shipped", SentOrSkipped(skipped="late"))
    )

    actions.unskip(order.workspace, RECEIPT, "shipped")

    assert order.follow_up.message("shipped").skipped == "late"
