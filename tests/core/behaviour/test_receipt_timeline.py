"""A receipt's one timeline and stepper, built in core from its custom order's log, its follow-up
and its conversation (ADR-0069): each message once by its id, with the send it was and how it
reads, so the pages only lay it out. The cases include the ones the order page once merged by
comparing words."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.follow_ups import actions
from etsy_listings.core.application.orders import buyer_replies
from etsy_listings.core.application.orders.buyer_replies import AgentReading, SellerReading
from etsy_listings.core.application.receipts import receipt as receipts
from etsy_listings.core.application.receipts.shown import receipt_shown
from etsy_listings.core.application.receipts.stages import custom_stages, follow_up_stages
from etsy_listings.core.application.receipts.timeline import REDACTED, receipt_timeline
from etsy_listings.core.config.follow_ups import FollowUpsSettings
from etsy_listings.core.conversations import ConversationStore, FollowUpRead
from etsy_listings.core.follow_ups import FollowUp, ReplyTurn, Review, SentOrSkipped
from etsy_listings.core.follow_ups.model import Parcel
from etsy_listings.core.follow_ups.progress import progress
from etsy_listings.core.follow_ups.replies import replies
from etsy_listings.core.orders import new_event
from etsy_listings.core.orders.events import AppNote
from etsy_listings.core.orders.presentation import present
from etsy_listings.core.orders.runs import AgentThread, Owner
from etsy_listings.core.orders.timeline import BuyerReading, TimelineEntry
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import set_follow_up_message
from tests.support.custom_order import RECEIPT, BoughtOrder, custom_shop, message
from tests.support.follow_ups import FollowUps
from tests.support.orders import SETTINGS, Stage, advance_to

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
ORDERED = NOW - timedelta(days=8)
YESTERDAY = NOW - timedelta(days=1)
PROOF, CHECK_IN = "Here's your proof", "Did it arrive?"


class NoRuns:
    def edit(self, receipt: int, *, notes: str, at: datetime) -> None:
        return None


@pytest.fixture
def order(workspace_root: Path) -> BoughtOrder:
    """The receipt's order, which each test walks to where it wants it."""
    set_follow_up_message(workspace_root, "shipped", "It's on its way")
    set_follow_up_message(workspace_root, "delivered", CHECK_IN)
    set_follow_up_message(workspace_root, "review-request", "Would you leave a review?")
    return BoughtOrder(custom_shop(workspace_root, messages={"proof": {"text": PROOF}}))


def _custom(order: BoughtOrder, stage: Stage = "awaiting_review", **buyer: str | None) -> None:
    advance_to(order.store, RECEIPT, stage, at=ORDERED, **buyer)


def _shipped(order: BoughtOrder) -> None:
    _custom(order, "proof_sent")
    advance_to(order.store, RECEIPT, "shipped", at=NOW - timedelta(days=5))


def _followed(**fields: object) -> FollowUp:
    return FollowUp.model_validate({"receipt": RECEIPT, "ordered_at": ORDERED, **fields})


def _delivered(order: BoughtOrder, **fields: object) -> None:
    shipped, delivered = NOW - timedelta(days=5), NOW - timedelta(days=3)
    follow_up = _followed(shipped_at=shipped, delivered_at=delivered, **fields)
    FollowUps(order.workspace).save(follow_up)


def _checked_in(order: BoughtOrder, at: datetime = YESTERDAY) -> None:
    order.reported("s1", CHECK_IN, at, kind="delivered")


def _read(order: BoughtOrder, reading: AgentReading | SellerReading, at: datetime) -> None:
    buyer_replies.apply_reading(order.workspace, RECEIPT, reading, NoRuns(), at=at)


def _timeline(order: BoughtOrder) -> list[TimelineEntry]:
    found = receipts.load(order.workspace, RECEIPT)
    assert found is not None
    return [e for e in receipt_timeline(order.workspace, found) if not e.hidden]


def _messages(order: BoughtOrder) -> list[tuple[str, str | None, str | None]]:
    kinds = ("buyer_message", "seller_message")
    return [(e.kind, e.message, e.tag) for e in _timeline(order) if e.kind in kinds]


def _said(order: BoughtOrder) -> list[str]:
    """The ids of the messages the timeline shows, in its order."""
    return [entry.id for entry in _timeline(order) if entry.message]


# ------------------------------------------------------------ the order Etsy shows them in


def test_an_undated_opening_message_stays_before_the_dated_check_in(order: BoughtOrder) -> None:
    _delivered(order)
    sent = NOW - timedelta(days=2)
    order.reported("s1", CHECK_IN, sent, kind="delivered", now=NOW)

    order.capture(message("m1", "Thanks!"), message("s1", CHECK_IN, sent, "seller"), at=NOW)

    assert _messages(order) == [
        ("buyer_message", "Thanks!", None),
        ("seller_message", CHECK_IN, "Check-in"),
    ]
    assert not order.follow_up.replies


def test_a_late_capture_inserts_older_messages_and_keeps_the_etsy_sequence(
    order: BoughtOrder,
) -> None:
    _delivered(order)
    shipped = message("shipped", "On its way", NOW - timedelta(days=4), "seller")
    delivered = message("delivered", CHECK_IN, YESTERDAY, "seller")
    order.capture(shipped, delivered, message("late", "It fits"), at=NOW)

    for _ in range(2):
        order.capture(message("early", "Thanks!"), shipped, at=NOW)

    assert _said(order) == ["early", "shipped", "delivered", "late"]
    known = [entry.time_known for entry in _timeline(order) if entry.message]
    assert known == [False, True, True, False]


def test_backfill_repairs_a_reply_assigned_to_the_wrong_side_of_the_check_in(
    order: BoughtOrder,
) -> None:
    _delivered(order, replies=[ReplyTurn(message_id="early")], handled_at=NOW)
    _checked_in(order)

    result = order.capture(
        message("early", "Thanks for shipping"),
        message("s1", CHECK_IN, YESTERDAY, "seller"),
        message("late", "It fits!"),
        at=NOW,
        history_complete=True,
    )

    assert result.history_verified is True
    assert [turn.message_id for turn in order.follow_up.replies] == ["late"]
    assert order.follow_up.handled_at is None


def test_a_capture_without_overlap_cannot_verify_saved_history(order: BoughtOrder) -> None:
    _delivered(order)
    order.capture(message("m1", "The first message", ORDERED), at=NOW)

    result = order.capture(message("m2", "A later message", NOW), at=NOW, history_complete=True)

    assert result.history_verified is False
    assert _said(order) == ["m1", "m2"]


def test_a_backfilled_check_in_reply_does_not_replace_the_latest_reply(
    order: BoughtOrder,
) -> None:
    _delivered(order)
    _checked_in(order)
    check_in = message("s1", CHECK_IN, YESTERDAY, "seller")
    late = message("late", "It shrank after the wash")
    order.capture(check_in, late, at=NOW)
    order.capture(check_in, message("early", "It arrived"), late, at=NOW)

    said = replies(order.follow_up, order.conversation)
    assert [reply.message_id for reply in said] == ["early", "late"]


def test_a_message_shows_once_by_its_etsy_id_whatever_its_words(order: BoughtOrder) -> None:
    """The extension read ``m1`` again after the buyer edited it; ``m2`` says what ``m3`` does."""
    _custom(order)
    order.said("m1", "Can his ears stay floppy?", NOW)
    order.capture(
        message("m1", "Can his ears stay floppy please?", NOW),
        message("m2", "Thank you!", NOW + timedelta(hours=1)),
        message("m3", "Thank you!", NOW + timedelta(days=1)),
        at=NOW + timedelta(days=1),
    )

    assert _messages(order) == [
        ("buyer_message", "Can his ears stay floppy?", None),
        ("buyer_message", "Thank you!", None),
        ("buyer_message", "Thank you!", None),
    ]
    assert _said(order) == ["m1", "m2", "m3"]


# --------------------------------------------------------------------- what it shows


@pytest.mark.parametrize(
    ("parcel_url", "expected"),
    [
        (None, "https://tools.usps.com/go/TrackConfirmAction?tLabels=9400"),
        ("https://easyordertracking.aftership.com/9400",) * 2,
    ],
)
def test_a_saved_tracking_note_links_to_its_parcel(
    order: BoughtOrder, parcel_url: str | None, expected: str
) -> None:
    _shipped(order)
    _delivered(order, parcels=[Parcel(number="9400", carrier="USPS", url=parcel_url)])
    title = "Sent tracking 9400 (USPS) to Etsy, which emailed the buyer."
    event = new_event(AppNote(note=title), NOW)
    order.store.append(RECEIPT, event)

    [entry] = [entry for entry in _timeline(order) if entry.id == event.id]
    assert (entry.title, entry.title_link) == (title, expected)


def test_a_custom_order_shows_its_log_and_its_conversation_in_time_order(
    order: BoughtOrder,
) -> None:
    _custom(order)
    order.reported("s1", PROOF, ORDERED, kind="proof", now=ORDERED + timedelta(minutes=1))
    order.said("m1", "Could his collar be red?", ORDERED + timedelta(hours=1))
    reading = AgentReading(["m1"], "changes", "Make it red", "Wants red")
    _read(order, reading, ORDERED + timedelta(hours=2))

    shown = _timeline(order)

    sent, reply = [e for e in shown if e.kind in ("buyer_message", "seller_message")]
    assert (sent.id, sent.who, sent.message, sent.versions) == ("s1", "You", PROOF, ["v1"])
    assert (reply.id, reply.who, reply.message) == ("m1", "Lena", "Could his collar be red?")
    assert reply.reading == BuyerReading(
        classification="changes", action="Uses 1 of 2 free revisions: the design agent edits it"
    )
    assert [e.at for e in shown] == sorted(e.at for e in shown)
    assert order.status == "changes_requested"


def test_the_sellers_rerun_is_a_line_and_the_message_reads_as_it_now(order: BoughtOrder) -> None:
    _custom(order, "proof_sent", buyer=None)
    order.said("m1", "Is it red?", ORDERED + timedelta(hours=1))
    _read(order, AgentReading(["m1"], "note", "", None), NOW)
    _read(order, SellerReading("m1", "question"), NOW + timedelta(minutes=1))

    shown = _timeline(order)

    [said] = [e for e in shown if e.kind == "buyer_message"]
    assert (said.who, said.reading) == (
        "The buyer",
        BuyerReading(classification="question", action=None),
    )
    assert shown[-1].title == "Re-run as Question."


def test_a_shipped_custom_order_carries_on_with_its_follow_up(order: BoughtOrder) -> None:
    _shipped(order)
    thread = AgentThread(thread_id="t1", link="http://t3/t1")
    Owner(order.workspace, RECEIPT).save_thread(thread)
    skipped = {"shipped": SentOrSkipped(skipped="seller")}
    _delivered(order, messages=skipped, review=Review(rating=5, text="Lovely", at=NOW))
    _checked_in(order)
    order.said("m8", "It's perfect", NOW - timedelta(hours=20))
    happy = {"messages": ["m8"], "by": "ai", "value": "happy", "note": "loves it"}
    read = FollowUpRead.model_validate({"at": NOW, "recorded_at": NOW, **happy})
    ConversationStore(order.workspace).append(RECEIPT, read)

    shown = _timeline(order)

    assert _messages(order) == [
        ("seller_message", CHECK_IN, "Check-in"),
        ("buyer_message", "It's perfect", None),
        ("buyer_message", None, None),
    ]
    [reply] = [e for e in shown if e.id == "m8"]
    assert (reply.reply_reading, reply.detail, reply.link) == ("happy", "loves it", "http://t3/t1")
    facts = [e.title for e in shown if e.id.startswith("follow-up-")]
    assert facts == ["Delivered", "Left a review ★★★★★"]


def test_a_check_in_marked_sent_shows_its_draft_until_the_extension_reads_it(
    order: BoughtOrder,
) -> None:
    _delivered(order)
    drafted = "Hi Sam, did your tee arrive safely?"
    actions.mark_sent_by_hand(order.workspace, RECEIPT, "delivered", text=drafted, at=NOW)

    assert _messages(order) == [("seller_message", drafted, "Check-in")]

    seen = message("s9", f"{drafted} x", NOW, "seller")
    order.capture(seen, at=NOW + timedelta(hours=1))

    assert _messages(order) == [("seller_message", f"{drafted} x", "Check-in")]


def test_a_regular_order_shows_every_follow_up_fact(order: BoughtOrder) -> None:
    _delivered(order, cancelled_at=NOW)

    assert [(e.id, e.who, e.kind, e.title) for e in _timeline(order)] == [
        ("follow-up-ordered", f"Order #{RECEIPT}", "order", "Ordered"),
        ("follow-up-shipped", "App", "status", "Shipped"),
        ("follow-up-delivered", "App", "status", "Delivered"),
        ("follow-up-cancelled", "App", "status", "Cancelled on Etsy"),
    ]


def test_a_redacted_conversation_says_its_words_were_deleted(order: BoughtOrder) -> None:
    _delivered(order)
    order.said("m1", "Hello", NOW)
    ConversationStore(order.workspace).redact(RECEIPT, at=NOW)

    [entry] = [e for e in _timeline(order) if e.kind == "buyer_message"]
    assert (entry.message, entry.title) == (None, REDACTED)


# ----------------------------------------------------------------------- the stepper


def test_the_stepper_carries_a_shipped_order_on_from_delivered(order: BoughtOrder) -> None:
    _shipped(order)
    _delivered(order, messages={"delivered": SentOrSkipped(sent_at=NOW)})

    shown = receipt_shown(order.workspace, RECEIPT, now=NOW)

    assert shown is not None
    done = ["Photo", "Proof", "Buyer approval", "Printing", "Shipped", "Delivered", "Check-in"]
    stages = [(s.name, s.state) for s in shown.stages]
    assert stages == [*((name, "done") for name in done), ("Review", "todo")]


def test_a_shipped_order_s_stages_say_what_happened_and_when(order: BoughtOrder) -> None:
    _shipped(order)
    part = order.part.model_copy(update={"printify_create_started": NOW})
    shared = order.store.require(RECEIPT)
    presentation = present(part, SETTINGS, shop_currency="USD", shared=shared)

    notes = {s.name: (s.note, s.at) for s in custom_stages(part, presentation, shared)}

    assert notes["Proof"] == ("Proof 1 sent", ORDERED)
    assert notes["Printing"] == ("Sent to Printify", NOW)
    assert notes["Shipped"][0] == "USPS"
    assert notes["Photo"] == (None, None)


def test_a_reviewed_order_s_review_stage_shows_its_stars(order: BoughtOrder) -> None:
    _delivered(order, review=Review(rating=4, at=NOW))
    f = order.follow_up

    last = follow_up_stages(f, progress(f, [], FollowUpsSettings(), NOW))[-1]

    assert (last.name, last.state, last.note, last.at) == ("Review", "done", "★★★★", NOW)


def test_a_cancelled_order_s_stepper_stops_where_it_was(workspace: Workspace) -> None:
    f = _followed(cancelled_at=NOW, replies=[ReplyTurn(message_id="none")])
    said = replies(f, ConversationStore(workspace).load(RECEIPT))

    stages = follow_up_stages(f, progress(f, said, FollowUpsSettings(), NOW))

    assert said == [], "a turn whose message isn't there is no reply"
    assert [stage.state for stage in stages] == ["done", "todo", "todo", "todo", "todo"]
