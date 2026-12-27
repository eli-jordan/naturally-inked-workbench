"""One Etsy receipt through ``core/application/receipts``: its phase decides which record lists
it, which panel the extension shows and which record acts on a reply, unless a hand-off names
the other record's kind, and every message reported goes into the receipt's conversation once.
Every case runs on a temp workspace's real stores."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from etsy_listings.core.application.follow_ups.messages import draft
from etsy_listings.core.application.orders.messages import draft as order_draft
from etsy_listings.core.application.receipts import panel, reports
from etsy_listings.core.application.receipts import receipt as receipts
from etsy_listings.core.application.receipts.receipt import Phase
from etsy_listings.core.application.receipts.reports import SentReport
from etsy_listings.core.application.receipts.sendable import PanelKind
from etsy_listings.core.application.receipts.shown import (
    ReceiptShown,
    listed,
    receipt_shown,
    waiting_on_seller,
)
from etsy_listings.core.config.follow_ups import FollowUpKind, FollowUpsSettings
from etsy_listings.core.conversations import ConversationStore, Message
from etsy_listings.core.follow_ups import FollowUp, ReplyTurn, SentOrSkipped, progress
from etsy_listings.core.orders import transitions
from etsy_listings.core.orders.presentation import STAGES
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.custom_order import RECEIPT, BoughtOrder, message
from tests.support.follow_ups import FollowUps
from tests.support.orders import SETTINGS, advance_to

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
ORDERED = NOW - timedelta(days=6)
BUYER_KIND = "photo-request"
FOLLOW_UP_KIND = "delivered"


pytestmark = pytest.mark.custom_listing


@pytest.fixture
def order(workspace: Workspace) -> BoughtOrder:
    """The receipt's order, which each test walks to where it wants it."""
    return BoughtOrder(workspace)


def _none(_: BoughtOrder) -> None:
    return None


def _proof_sent(order: BoughtOrder) -> None:
    """A custom order with its proof sent, waiting on the buyer's reply."""
    advance_to(order.store, RECEIPT, "proof_sent", at=ORDERED)


def _shipped(order: BoughtOrder) -> None:
    _proof_sent(order)
    advance_to(order.store, RECEIPT, "shipped", at=NOW - timedelta(days=4))


def _regular(order: BoughtOrder, **fields: object) -> None:
    """Followed up: shipped two hours ago, so its shipped note is due."""
    shipped = {"ordered_at": ORDERED, "shipped_at": NOW - timedelta(hours=2)}
    values = {"receipt": RECEIPT, "buyer_first_name": "Lena", **shipped, **fields}
    FollowUps(order.workspace).save(FollowUp.model_validate(values))


NOTED = {"shipped": SentOrSkipped(sent_at=NOW - timedelta(days=3))}
CHECKED_IN = {**NOTED, "delivered": SentOrSkipped(sent_at=NOW - timedelta(days=1))}


def _delivered(order: BoughtOrder, messages: dict[str, SentOrSkipped], **fields: object) -> None:
    _regular(order, delivered_at=NOW - timedelta(days=2), messages=messages, **fields)


def _custom_followed_up(order: BoughtOrder) -> None:
    _proof_sent(order)
    _regular(order)


def _shipped_followed_up(order: BoughtOrder) -> None:
    _shipped(order)
    _regular(order)


def _closed_followed_up(order: BoughtOrder) -> None:
    _shipped(order)
    transitions.closed(order.store, RECEIPT, at=NOW - timedelta(days=1))
    _regular(order)


Seed = Callable[[BoughtOrder], None]
RECEIPTS: dict[str, tuple[Seed, Phase | None, bool]] = {
    "custom order before shipping": (_proof_sent, "custom", True),
    "custom order before shipping, followed up": (_custom_followed_up, "custom", True),
    "shipped custom order, followed up": (_shipped_followed_up, "follow_ups", True),
    "closed custom order, followed up": (_closed_followed_up, "follow_ups", True),
    "regular order": (_regular, "follow_ups", False),
    "no record": (_none, None, False),
}


@pytest.mark.parametrize(("seed", "phase", "custom"), RECEIPTS.values(), ids=RECEIPTS.keys())
def test_the_phase_is_the_custom_parts_until_it_ships(
    order: BoughtOrder, seed: Seed, phase: Phase | None, *, custom: bool
) -> None:
    seed(order)

    found = receipts.load(order.workspace, RECEIPT)

    assert (found.phase if found else None, found.custom if found else False) == (phase, custom)
    assert receipts.is_custom(order.workspace, RECEIPT) == custom
    rows = listed(order.workspace, now=NOW)
    assert [s.phase for s in rows] == ([phase] if phase else [])


CUSTOM = ("custom", BUYER_KIND)
FOLLOWED = ("follow_ups", FOLLOW_UP_KIND)
PANELS: dict[str, tuple[Seed, PanelKind | None, tuple[Phase | None, str | None]]] = {
    # The phase decides with no hand-off.
    "custom, no hand-off": (_custom_followed_up, None, ("custom", "reminder")),
    "shipped, no hand-off": (_shipped_followed_up, None, ("follow_ups", "shipped")),
    "closed, no hand-off": (_closed_followed_up, None, ("follow_ups", "shipped")),
    "regular, no hand-off": (_regular, None, ("follow_ups", "shipped")),
    # A custom order's kind shows the custom order whenever there is one.
    "custom, buyer kind": (_proof_sent, BUYER_KIND, CUSTOM),
    "custom followed up, buyer kind": (_custom_followed_up, BUYER_KIND, CUSTOM),
    "shipped, buyer kind": (_shipped_followed_up, BUYER_KIND, CUSTOM),
    "regular, buyer kind": (_regular, BUYER_KIND, ("follow_ups", "shipped")),
    # A follow-up's kind shows the follow-up, which every order has (ADR-0070).
    "custom, follow-up kind": (_proof_sent, FOLLOW_UP_KIND, FOLLOWED),
    "custom followed up, follow-up kind": (_custom_followed_up, FOLLOW_UP_KIND, FOLLOWED),
    "shipped, follow-up kind": (_shipped_followed_up, FOLLOW_UP_KIND, FOLLOWED),
    "regular, follow-up kind": (_regular, FOLLOW_UP_KIND, FOLLOWED),
    "no record": (_none, FOLLOW_UP_KIND, (None, None)),
}


@pytest.mark.parametrize(("seed", "requested", "shows"), PANELS.values(), ids=PANELS.keys())
def test_the_panel_follows_the_phase_unless_the_hand_off_is_the_other_records(
    order: BoughtOrder,
    seed: Seed,
    requested: PanelKind | None,
    shows: tuple[Phase | None, str | None],
) -> None:
    seed(order)

    shown = panel.panel(order.workspace, RECEIPT, requested, now=NOW)

    offered = shown.message.kind if shown and shown.message else None
    assert (shown.source if shown else None, offered) == shows


def test_a_handed_off_follow_up_shows_until_it_is_sent_then_the_one_due(
    order: BoughtOrder,
) -> None:
    _regular(order, messages={"delivered": SentOrSkipped(sent_at=NOW)})

    shown = panel.panel(order.workspace, RECEIPT, FOLLOW_UP_KIND, now=NOW)

    assert shown is not None
    assert shown.message is not None
    assert (shown.message.kind, shown.state) == ("shipped", "message_ready")
    assert shown.label == "Shipped ready"


def test_a_reply_the_follow_up_couldnt_read_waits_on_the_seller(order: BoughtOrder) -> None:
    _shipped(order)
    _delivered(order, CHECKED_IN, replies=[ReplyTurn(message_id="m1", read_attempts=3)])
    at = NOW - timedelta(hours=1)
    said = Message(message_id="m1", sender="buyer", text="Hmm", at=at, recorded_at=at)
    ConversationStore(order.workspace).append(RECEIPT, said)

    shown = panel.panel(order.workspace, RECEIPT, None, now=NOW)

    assert shown is not None
    assert (shown.source, shown.state) == ("follow_ups", "reply_captured")
    assert (shown.status, shown.message) == ("shipped", None)
    assert shown.reply is not None
    assert (shown.reply.text, shown.reply.classification) == ("Hmm", None)
    assert shown.reply.action == panel.READ_IT


# ---------------------------------------------------------------------------
# What the order's row and its page show

FOLLOW_UP_STAGES = ["Ordered", "Shipped", "Delivered", "Check-in", "Review"]


def _shown(order: BoughtOrder) -> ReceiptShown:
    shown = receipt_shown(order.workspace, RECEIPT, now=NOW)
    assert shown is not None
    return shown


def test_a_regular_order_is_shown_by_its_follow_up_and_waits_on_the_seller(
    order: BoughtOrder,
) -> None:
    _regular(order)

    shown = _shown(order)

    assert (shown.phase, shown.presentation, shown.card) == ("follow_ups", None, None)
    assert shown.followed is not None
    assert (shown.label, shown.next) == ("Send shipped note", shown.followed.progress.next)
    assert [s.name for s in shown.stages] == FOLLOW_UP_STAGES
    [waiting] = waiting_on_seller(order.workspace, now=NOW)
    assert waiting.followed is not None
    assert waiting.followed.progress.due == "shipped"


def test_a_custom_order_before_shipping_is_shown_by_its_custom_part(order: BoughtOrder) -> None:
    """Its follow-up, due as it is, doesn't put it in front of the seller."""
    _custom_followed_up(order)

    shown = _shown(order)

    presentation = shown.presentation
    assert presentation is not None
    assert (shown.phase, shown.followed, shown.card) == ("custom", None, presentation.next)
    assert (shown.label, shown.group) == (presentation.label, presentation.group)
    assert (shown.next, shown.next_step.primary) == (
        presentation.next.title,
        presentation.next.primary,
    )
    assert [s.name for s in shown.stages] == list(STAGES)
    assert shown.follow_up.progress.due == "shipped", "its follow-up page still reads it"
    assert progress(order.follow_up, [], FollowUpsSettings(), NOW).group == "needs_you"
    assert waiting_on_seller(order.workspace, now=NOW) == []


def test_a_shipped_custom_order_is_shown_by_its_follow_up_after_its_own_stages(
    order: BoughtOrder,
) -> None:
    _shipped_followed_up(order)

    shown = _shown(order)
    [row] = listed(order.workspace, now=NOW)

    assert (shown.phase, shown.card) == ("follow_ups", None)
    assert shown.presentation is not None, "its order page keeps the custom part's tools"
    assert [s.name for s in shown.stages] == [*STAGES, *FOLLOW_UP_STAGES[2:]]
    for one in (shown, row):
        assert (one.label, one.group, one.tone) == ("Send shipped note", "needs_you", "accent")
        assert one.followed is not None
        assert one.followed.message is not None


def test_a_custom_order_needing_the_seller_comes_first(order: BoughtOrder) -> None:
    _proof_sent(order)
    transitions.reply_classified(
        order.store, RECEIPT, classification="question", at=NOW, settings=SETTINGS
    )
    due = FollowUp(receipt=1, ordered_at=NOW, shipped_at=NOW - timedelta(hours=1))
    FollowUps(order.workspace).save(due)

    waiting = waiting_on_seller(order.workspace, now=NOW)

    assert [(s.phase, s.receipt.receipt) for s in waiting] == [
        ("custom", RECEIPT),
        ("follow_ups", 1),
    ]


# ---------------------------------------------------------------------------
# What the extension reports


def _drafted(order: BoughtOrder, kind: FollowUpKind) -> str:
    settings = order.workspace.capture_settings().follow_ups
    return draft(order.workspace, order.follow_up, kind, settings)


def _sends(order: BoughtOrder) -> list[tuple[str | None, str | None, str]]:
    return [(s.kind, s.message_id, s.how) for s in order.conversation.sends()]


def _logged(order: BoughtOrder, words: str) -> bool:
    """Whether the order's log holds ``words``: only the conversation may."""
    return any(words in event.model_dump_json() for event in order.store.events(RECEIPT))


def test_a_sent_follow_up_marks_the_follow_up_and_leaves_the_custom_order(
    order: BoughtOrder,
) -> None:
    _shipped_followed_up(order)
    logged = order.store.events(RECEIPT)
    words = _drafted(order, "shipped")

    sent = order.reported("e1", words, NOW, kind="shipped")

    assert sent is not None
    assert (sent.status, sent.duplicate) == (None, False)
    assert order.follow_up.message("shipped").message_id == "e1"
    assert order.store.events(RECEIPT) == logged
    said = [(m.message_id, m.sender, m.text) for m in order.conversation.messages()]
    assert said == [("e1", "seller", words)]
    assert _sends(order) == [("shipped", "e1", "extension")]


def test_a_sent_custom_message_goes_on_the_custom_order_whatever_the_phase(
    order: BoughtOrder,
) -> None:
    _shipped_followed_up(order)
    before = order.follow_up
    settings = order.workspace.capture_settings().custom_designs
    words = order_draft(order.workspace, order.part, BUYER_KIND, settings, buyer_first_name="Lena")
    assert words is not None

    sent = order.reported("e1", words, NOW, kind=BUYER_KIND)

    assert sent is not None
    assert sent.status == "shipped"
    assert [(kind, message_id) for kind, message_id, _ in _sends(order)] == [(BUYER_KIND, "e1")]
    assert not _logged(order, words)
    assert order.follow_up == before


@pytest.mark.parametrize("kind", [None, BUYER_KIND])
def test_words_unlike_any_draft_on_a_regular_order_wait_for_a_reading_and_move_nothing(
    order: BoughtOrder, kind: PanelKind | None
) -> None:
    _regular(order)
    before = order.follow_up

    sent = order.reported("e1", "Hi Lena", NOW, kind=kind)

    assert sent is not None
    assert sent.status is None
    after = order.follow_up
    assert after.model_copy(update={"replies": []}) == before
    assert [(t.message_id, t.vocabulary) for t in after.replies] == [("e1", "sent")]
    assert [m.text for m in order.conversation.messages()] == ["Hi Lena"]


def test_a_send_with_no_kind_that_reads_as_a_due_follow_up_marks_it_sent(
    order: BoughtOrder,
) -> None:
    _regular(order)

    order.reported("e1", _drafted(order, "shipped").replace("Hi Lena", "Hey Lena"), NOW)

    shipped = order.follow_up.message("shipped")
    assert (shipped.sent_at, shipped.message_id) == (NOW, "e1")
    assert _sends(order) == [("shipped", "e1", "recognised")]


def test_a_follow_up_sent_from_the_phone_is_recognised_when_the_thread_is_read(
    order: BoughtOrder,
) -> None:
    _shipped(order)
    _delivered(order, NOTED)
    sent_at = NOW - timedelta(hours=1)

    order.capture(message("e2", _drafted(order, "delivered"), sent_at, "seller"), at=NOW)

    check_in = order.follow_up.message("delivered")
    assert (check_in.sent_at, check_in.message_id) == (sent_at, "e2")
    assert _sends(order) == [("delivered", "e2", "recognised")]


def test_a_message_already_marked_sent_by_hand_is_not_sent_twice(order: BoughtOrder) -> None:
    marked = SentOrSkipped(sent_at=NOW - timedelta(hours=1))
    _regular(order, messages={"shipped": marked})

    order.said("e3", _drafted(order, "shipped"), NOW, sender="seller")

    assert order.follow_up.message("shipped") == marked
    assert order.conversation.sends() == []


def test_nothing_is_reported_for_a_receipt_with_no_record(workspace: Workspace) -> None:
    sent = SentReport(receipt=RECEIPT, message_id="e1", kind="shipped", text="Hi Lena", at=NOW)
    assert reports.record_sent(workspace, sent, now=NOW) is None
    assert reports.record_captured(workspace, RECEIPT, [], at=NOW) is None


LOVE_IT = "Love it!"


def test_before_shipping_the_custom_order_reads_the_reply_and_the_follow_up_ignores_it(
    order: BoughtOrder,
) -> None:
    _proof_sent(order)
    _delivered(order, CHECKED_IN)

    captured = order.capture(message("m9", LOVE_IT, NOW), at=NOW, conversation_id=77)

    assert (captured.recorded, captured.classify_run) == (["m9"], None)
    assert order.conversation.known("m9")
    assert not _logged(order, LOVE_IT)
    followed = order.follow_up
    assert (followed.turns("follow_up"), followed.conversation_id) == ([], 77)
    assert followed.turns("custom") == [ReplyTurn(message_id="m9", vocabulary="custom")]


@pytest.mark.parametrize("ordered", [_shipped, _none], ids=["custom", "regular"])
def test_after_shipping_the_follow_up_reads_the_reply_the_conversation_keeps_once(
    order: BoughtOrder, ordered: Seed
) -> None:
    ordered(order)
    _delivered(order, CHECKED_IN)

    captured = order.capture(message("m9", LOVE_IT, NOW), message("m9", LOVE_IT, NOW), at=NOW)
    again = order.capture(message("m9", LOVE_IT, NOW), at=NOW)

    assert (captured.recorded, captured.duplicates, captured.classify_run) == (["m9"], [], None)
    assert (again.recorded, again.duplicates) == ([], ["m9"])
    assert [m.message_id for m in order.conversation.messages()] == ["m9"]
    assert not _logged(order, LOVE_IT)
    assert [r.message_id for r in order.follow_up.replies] == ["m9"]


def test_a_sent_check_in_captured_later_is_one_message_neither_record_holds(
    order: BoughtOrder,
) -> None:
    """The extension reports the send, then reads the same message when the seller next opens
    the conversation: one message, one send, and no words in the order log or the follow-up."""
    _shipped(order)
    _delivered(order, {})
    words = _drafted(order, FOLLOW_UP_KIND)
    order.reported("e7", words, NOW, kind=FOLLOW_UP_KIND)

    captured = order.capture(message("e7", words, NOW, "seller"), at=NOW)

    assert (captured.recorded, captured.duplicates) == ([], ["e7"])
    said = order.conversation
    assert ([m.message_id for m in said.messages()], len(said.sends())) == (["e7"], 1)
    assert words not in order.store.require(RECEIPT).model_dump_json(by_alias=True)
    assert not _logged(order, words)
