"""One way to read a buyer's reply (ADR-0070): the reading job sends each unread reply as a
turn into the order's one T3 thread, the order's phase picks the vocabulary, and both
vocabularies share the retries and the fall to the seller. T3 Code is a scripted fake."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.orders import buyer_replies
from etsy_listings.core.application.orders.buyer_replies import CapturedMessage
from etsy_listings.core.application.orders.turns import owner_lock
from etsy_listings.core.application.receipts.readings import (
    NO_READING,
    READ_WAIT,
    read_as_seller,
    record_reading,
    send_readings,
)
from etsy_listings.core.clients.t3 import ThreadRun, ThreadStart
from etsy_listings.core.conversations import ConversationStore
from etsy_listings.core.errors import MissingError, RefusedError
from etsy_listings.core.orders.events import Warned
from etsy_listings.core.orders.log import OrderLog
from etsy_listings.core.orders.model import MAX_READ_ATTEMPTS
from etsy_listings.core.orders.runs import AgentThread, Owner, load_run

from tests.support.builders import set_follow_up_message
from tests.support.custom_order import RECEIPT, BoughtOrder, custom_shop
from tests.support.orders import advance_to, delivered_regular_order, order_run
from tests.support.t3 import ScriptedThreads, assert_order_group

SENT = datetime(2026, 12, 2, 18, 30, tzinfo=UTC)
NOW = SENT + timedelta(hours=2)
CHECK_IN = "Did it arrive?"


@pytest.fixture
def order(workspace_root: Path) -> BoughtOrder:
    set_follow_up_message(workspace_root, "delivered", CHECK_IN)
    return BoughtOrder(custom_shop(workspace_root))


def _proof_sent(order: BoughtOrder) -> None:
    """A custom order with its first proof sent, waiting on the buyer, and its design thread."""
    ordered = SENT - timedelta(days=1)
    advance_to(order.store, RECEIPT, "awaiting_review", at=ordered)
    advance_to(order.store, RECEIPT, "proof_sent", at=SENT)
    design = AgentThread(thread_id="design-7", started_at=ordered)
    Owner(order.workspace, RECEIPT).save_thread(design)


def _checked_in(order: BoughtOrder) -> None:
    """A regular order delivered, its check-in sent, with no T3 thread yet."""
    delivered_regular_order(order.store, RECEIPT, at=SENT)
    order.reported("s1", CHECK_IN, SENT, kind="delivered")


WAITING = {"custom": _proof_sent, "follow_up": _checked_in}


def _read(order: BoughtOrder, value: str, note: str = "", message: str = "m1") -> None:
    """The agent answers the turn that asked how ``message`` reads."""
    record_reading(order.workspace, RECEIPT, message=message, value=value, note=note, at=NOW)


def test_a_custom_reply_is_a_turn_in_the_design_thread_and_its_reading_moves_the_order(
    order: BoughtOrder,
) -> None:
    _proof_sent(order)
    order.said("m1", "Could his collar be red?", NOW)
    threads = ScriptedThreads()

    assert buyer_replies.unread(order.workspace, RECEIPT)
    assert send_readings(order.workspace, threads, now=NOW) == 1
    assert send_readings(order.workspace, threads, now=NOW + timedelta(minutes=1)) == 0

    [(thread, brief)] = threads.sent
    assert (thread, threads.started) == ("design-7", [])
    assert_order_group(brief)
    assert "> Could his collar be red?\n" in brief
    assert (
        f"naturally-inked-workbench design reading {RECEIPT} m1 <approval|changes|question|note>"
        in brief
    )
    assert f"{Path('versions') / 'v1.png'}`" in brief
    assert order.turn("m1").vocabulary == "custom"

    _read(order, "changes", "Red collar")

    assert order.status == "generating"
    [edit] = [r for r in order.runs if r.job == "edit"]
    assert edit.notes == "Red collar"
    read = order.conversation.custom_readings()[-1]
    assert (read.by, read.messages, read.value) == ("ai", ["m1"], "changes")
    assert not buyer_replies.unread(order.workspace, RECEIPT)


def test_one_custom_reading_covers_every_unread_reply_before_the_one_it_names(
    order: BoughtOrder,
) -> None:
    _proof_sent(order)
    order.said("m1", "Love it", NOW)
    order.said("m2", "Print it please", NOW)
    threads = ScriptedThreads()

    send_readings(order.workspace, threads, now=NOW)

    [(_, brief)] = threads.sent
    assert "> Love it\n> \n> Print it please\n" in brief
    assert f"design reading {RECEIPT} m2 " in brief
    _read(order, "approval", message="m2")
    assert order.conversation.custom_readings()[-1].messages == ["m1", "m2"]


def test_follow_up_replies_go_into_the_one_thread_the_first_starts(order: BoughtOrder) -> None:
    _checked_in(order)
    order.said("m1", "Fits great", NOW)
    threads = ScriptedThreads()

    assert send_readings(order.workspace, threads, now=NOW) == 1

    [start] = threads.started
    assert start.title == f"Order {RECEIPT}"
    assert_order_group(start.brief)
    assert "> Fits great\n" in start.brief
    command = (
        f"naturally-inked-workbench design reading {RECEIPT} m1 <happy|unhappy|question|unclear>"
    )
    assert command in start.brief
    assert Owner(order.workspace, RECEIPT).thread() == AgentThread(
        thread_id="thread-1", link="http://t3/thread-1", started_at=NOW
    )
    assert order.turn("m1").sent_at == NOW

    _read(order, "happy", " fits ")

    read = order.conversation.follow_up_reading("m1")
    assert read is not None
    assert (read.by, read.value, read.note) == ("ai", "happy", "fits")

    later = NOW + timedelta(hours=1)
    order.said("m2", "Actually, it shrank", later)
    send_readings(order.workspace, threads, now=later)

    assert len(threads.started) == 1
    [(thread, brief)] = threads.sent
    assert thread == "thread-1"
    assert f"design reading {RECEIPT} m2 " in brief


def test_a_shipped_custom_orders_reply_goes_into_its_design_thread(order: BoughtOrder) -> None:
    advance_to(order.store, RECEIPT, "shipped", at=SENT - timedelta(days=5))
    order.change(shared={"delivered_at": SENT - timedelta(days=1)})
    order.reported("s1", CHECK_IN, SENT, kind="delivered")
    design = AgentThread(thread_id="design-7", started_at=NOW)
    Owner.of(order.workspace, f"{RECEIPT}-1").save_thread(design)
    order.said("m1", "Perfect", NOW)
    threads = ScriptedThreads()

    send_readings(order.workspace, threads, now=NOW)

    assert threads.started == []
    assert [thread for thread, _ in threads.sent] == ["design-7"]


@pytest.mark.parametrize("phase", WAITING)
def test_an_unanswered_turn_is_sent_again_then_falls_to_the_seller(
    order: BoughtOrder, phase: str
) -> None:
    WAITING[phase](order)
    order.said("m1", "ok", NOW)
    threads = ScriptedThreads()

    for attempt in range(MAX_READ_ATTEMPTS + 2):
        send_readings(order.workspace, threads, now=NOW + attempt * READ_WAIT)

    turn = order.turn("m1")
    assert len(threads.briefs) == MAX_READ_ATTEMPTS
    assert (turn.read_attempts, turn.read_error) == (MAX_READ_ATTEMPTS, NO_READING)
    warnings = OrderLog(order.store.events(RECEIPT)).of(Warned)
    assert len(warnings) == (1 if phase == "custom" else 0)
    assert not buyer_replies.unread(order.workspace, RECEIPT)


def test_t3_code_not_running_counts_as_a_failed_attempt(order: BoughtOrder) -> None:
    _proof_sent(order)
    order.said("m1", "ok", NOW)

    send_readings(order.workspace, ScriptedThreads(outcomes=["not_running"]), now=NOW)

    turn = order.turn("m1")
    assert (turn.sent_at, turn.read_attempts, turn.read_error) == (None, 1, "T3 Code isn't running")
    assert buyer_replies.unread(order.workspace, RECEIPT)


def test_a_reading_in_the_other_vocabulary_or_twice_is_refused(order: BoughtOrder) -> None:
    _proof_sent(order)
    order.said("m1", "Thanks", NOW)
    send_readings(order.workspace, ScriptedThreads(), now=NOW)

    with pytest.raises(RefusedError, match="isn't a reading of this message: use"):
        _read(order, "happy")
    with pytest.raises(MissingError, match="has no reply"):
        _read(order, "note", message="nope")
    _read(order, "note")
    with pytest.raises(RefusedError, match="already read"):
        _read(order, "approval")


def test_a_classify_run_left_from_before_becomes_a_reading_turn(order: BoughtOrder) -> None:
    _proof_sent(order)
    said = CapturedMessage(id="m1", sender="buyer", text="Hi")
    entry = buyer_replies.message_entry(said, NOW)
    ConversationStore(order.workspace).append(RECEIPT, entry)
    run = order_run(order.workspace, RECEIPT, job="classify", notes="Hi", at=NOW, messages=["m1"])
    threads = ScriptedThreads()

    assert buyer_replies.unread(order.workspace, RECEIPT)
    assert send_readings(order.workspace, threads, now=NOW) == 1

    assert load_run(order.workspace, run.id).state == "cancelled"
    assert order.turn("m1").vocabulary == "custom"
    assert f"design reading {RECEIPT} m1 " in threads.sent[0][1]


@pytest.mark.parametrize(
    ("phase", "value", "message"),
    [
        ("custom", "changes", "m1"),
        ("follow_up", "unhappy", "m1"),
        ("follow_up", "happy", None),  # the last reply
    ],
)
def test_the_sellers_reading_goes_through_one_action_and_wins(
    order: BoughtOrder, phase: str, value: str, message: str | None
) -> None:
    WAITING[phase](order)
    order.said("m1", "Hmm", NOW)
    threads = ScriptedThreads()
    send_readings(order.workspace, threads, now=NOW)

    read_as_seller(order.workspace, RECEIPT, phase, value, message=message, at=NOW)

    said = order.conversation
    read = said.custom_reading("m1") or said.follow_up_reading("m1")
    assert read is not None
    assert (read.by, read.value) == ("seller", value)
    assert send_readings(order.workspace, threads, now=NOW + READ_WAIT) == 0
    with pytest.raises(RefusedError, match="already read"):
        _read(order, value)


def test_reading_without_a_reply_is_refused(order: BoughtOrder) -> None:
    _checked_in(order)

    with pytest.raises(RefusedError, match="hasn't replied"):
        read_as_seller(order.workspace, RECEIPT, "follow_up", "happy", message=None, at=NOW)


@dataclass
class SlowThreads(ScriptedThreads):
    """A start that takes a moment, as ``t3 thread start`` does, and names a new thread."""

    def start_thread(self, start: ThreadStart) -> ThreadRun:
        self.started.append(start)
        time.sleep(0.2)
        return ThreadRun("started", f"thread-{len(self.started)}", None)


def test_two_starters_for_one_order_start_one_thread(order: BoughtOrder) -> None:
    """A design run and a reading turn (or two reading jobs) that find the order without a
    thread take the design runs' owner lock, so only the first starts one (ADR-0070)."""
    _checked_in(order)
    order.said("m1", "Fits great", NOW)
    threads, owner = SlowThreads(), Owner(order.workspace, RECEIPT)
    work = {"target": send_readings, "args": (order.workspace, threads), "kwargs": {"now": NOW}}
    jobs = [threading.Thread(**work) for _ in range(2)]

    with owner_lock(owner):
        for job in jobs:
            job.start()
        time.sleep(0.1)
        assert threads.started == []
    for job in jobs:
        job.join(timeout=10)

    assert len(threads.started) == 1
    assert [thread for thread, _ in threads.sent] in ([], ["thread-1"])
    saved = owner.thread()
    assert saved is not None
    assert saved.thread_id == "thread-1"
