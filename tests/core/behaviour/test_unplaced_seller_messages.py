"""A seller message the classifier can't place (spec, *How a message the seller sent gets its
type*, step 3, and *Messages the app couldn't place*): a turn in the order's T3 thread names
its kind, three silent turns hand the question to the seller, and the seller's answer and
*Not right?* go through the same apply (ADR-0070). T3 Code is a scripted fake."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.receipts import receipt, sent
from etsy_listings.core.application.receipts.readings import (
    READ_WAIT,
    read_as_seller,
    record_reading,
    send_readings,
)
from etsy_listings.core.application.receipts.receipt import Receipt
from etsy_listings.core.application.receipts.shown import waiting_on_seller
from etsy_listings.core.conversations import Sent
from etsy_listings.core.errors import MissingError, RefusedError
from etsy_listings.core.orders.events import AppNote
from etsy_listings.core.orders.log import OrderLog
from etsy_listings.core.orders.model import MAX_READ_ATTEMPTS

from tests.support.builders import set_follow_up_message
from tests.support.custom_order import RECEIPT, BoughtOrder, custom_shop
from tests.support.orders import advance_to, delivered_regular_order
from tests.support.t3 import ScriptedThreads

ORDERED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 18, 30, tzinfo=UTC)
REWRITTEN = "Here's your first look! Tell me what you think, happy to tweak anything at all."
CHECK_IN = "Did it arrive?"


@pytest.fixture
def shop(workspace_root: Path) -> BoughtOrder:
    """The receipt's order, not taken in yet."""
    set_follow_up_message(workspace_root, "delivered", CHECK_IN)
    return BoughtOrder(custom_shop(workspace_root))


@pytest.fixture
def order(shop: BoughtOrder) -> BoughtOrder:
    """A custom order with its proof ready to send."""
    advance_to(shop.store, RECEIPT, "awaiting_review", at=ORDERED)
    return shop


def _loaded(order: BoughtOrder) -> Receipt:
    found = receipt.load(order.workspace, RECEIPT)
    assert found is not None
    return found


def _proof_draft(order: BoughtOrder) -> str:
    """The words the app would send with the proof."""
    proof = sent.candidate(order.workspace, _loaded(order), "proof")
    assert proof is not None
    assert proof.draft is not None
    return proof.draft


def _read(order: BoughtOrder, value: str) -> str:
    return record_reading(order.workspace, RECEIPT, message="s1", value=value, note="", at=NOW)


def _seller_reads(order: BoughtOrder, value: str) -> None:
    read_as_seller(order.workspace, RECEIPT, "sent", value, message="s1", at=NOW)


def _send_of_s1(order: BoughtOrder) -> Sent:
    message = order.conversation.message("s1")
    assert message is not None
    send = order.conversation.send_of(message)
    assert send is not None
    return send


def test_a_rewritten_message_gets_a_turn_whose_answer_moves_the_order(order: BoughtOrder) -> None:
    order.said("s1", REWRITTEN, NOW, sender="seller")
    assert order.status == "awaiting_review"
    turn = order.turn("s1")
    assert (turn.vocabulary, turn.kinds) == ("sent", ["proof", "own_words"])

    threads = ScriptedThreads()
    assert send_readings(order.workspace, threads, now=NOW) == 1
    brief = threads.briefs[0]
    assert REWRITTEN in brief
    assert _proof_draft(order).splitlines()[0] in brief
    assert f"naturally-inked-workbench design reading {RECEIPT} s1 <proof|own_words>" in brief

    assert _read(order, "proof") == "sent"
    assert order.status == "proof_sent"
    send = order.conversation.sends()[-1]
    assert (send.kind, send.how) == ("proof", "ai")
    assert send_readings(order.workspace, threads, now=NOW + READ_WAIT * 2) == 0


def test_an_answer_the_message_could_not_be_or_an_unknown_message_is_refused(
    order: BoughtOrder,
) -> None:
    order.said("s1", REWRITTEN, NOW, sender="seller")
    with pytest.raises(RefusedError, match="isn't what this message could be"):
        _read(order, "reminder")
    with pytest.raises(MissingError, match="has no seller message 'nope'"):
        sent.tag(order.workspace, RECEIPT, "nope", "own_words", how="seller", at=NOW)
    assert order.status == "awaiting_review"


def test_three_silent_turns_ask_the_seller_and_the_sellers_answer_moves_the_order(
    order: BoughtOrder,
) -> None:
    order.said("s1", REWRITTEN, NOW, sender="seller")
    assert _loaded(order).asking is None

    threads = ScriptedThreads()
    for attempt in range(MAX_READ_ATTEMPTS + 1):
        later = NOW + attempt * (READ_WAIT + timedelta(minutes=1))
        send_readings(order.workspace, threads, now=later)
    assert len(threads.briefs) == MAX_READ_ATTEMPTS
    question = _loaded(order).asking
    assert question is not None
    assert (question.message_id, question.text) == ("s1", REWRITTEN)
    assert question.kinds == ["proof", "own_words"]
    waiting = waiting_on_seller(order.workspace, now=NOW)
    assert [(w.receipt.receipt, w.label) for w in waiting] == [(RECEIPT, "What was this message?")]

    _seller_reads(order, "proof")
    assert order.status == "proof_sent"
    assert _loaded(order).asking is None
    assert order.conversation.sends()[-1].how == "seller"


def test_not_right_on_a_check_in_unmarks_it_and_tags_the_message_again(shop: BoughtOrder) -> None:
    delivered_regular_order(shop.store, RECEIPT, at=ORDERED)
    shop.reported("s1", CHECK_IN, NOW)
    assert shop.follow_up.message("delivered").sent_at is not None

    _seller_reads(shop, "own_words")

    assert shop.follow_up.message("delivered").sent_at is None
    send = _send_of_s1(shop)
    assert (send.kind, send.how) == (None, "seller")
    assert [s.kind for s in shop.conversation.sends()] == [None]


def test_not_right_on_a_proof_keeps_the_order_where_it_moved_and_says_so(
    order: BoughtOrder,
) -> None:
    order.said("s1", _proof_draft(order), NOW, sender="seller")
    assert order.status == "proof_sent"

    _seller_reads(order, "own_words")

    assert order.status == "proof_sent"
    notes = OrderLog(order.store.events(RECEIPT)).of(AppNote)
    assert [n.body.detail for n in notes if n.body.title == "Your message re-tagged"] == [
        "Your own words instead of Proof. The order stays where Proof moved it."
    ]
    assert _send_of_s1(order).kind is None
