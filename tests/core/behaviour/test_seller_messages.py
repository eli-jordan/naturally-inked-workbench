"""Every message the seller sends gets its kind from one classifier, on both ways the app hears
of it: the extension's send report (``/sent``) and a conversation read (spec, *How a message
the seller sent gets its type*; ADR-0070, *One way to know what the seller sent*). Each stage
of an order meets each way a seller sends; the kind must be the same on both paths. Every case
runs on a temp workspace's real stores."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import pytest

from etsy_listings.core.application.follow_ups import actions
from etsy_listings.core.application.follow_ups import messages as follow_up_messages
from etsy_listings.core.application.orders import messages as order_messages
from etsy_listings.core.application.receipts.sendable import PanelKind
from etsy_listings.core.application.receipts.sent import OWN_WORDS, Placed
from etsy_listings.core.config.custom_designs import as_buyer_message_kind
from etsy_listings.core.config.follow_ups import as_follow_up_kind
from etsy_listings.core.conversations import Conversation
from etsy_listings.core.follow_ups import FollowUp, SentOrSkipped
from etsy_listings.core.orders import Parcel, Version, transitions
from etsy_listings.core.orders.events import Classification, Drafted
from etsy_listings.core.orders.model import new_event
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.custom_order import MODEL, RECEIPT, BoughtOrder, message
from tests.support.follow_ups import FollowUps
from tests.support.orders import SETTINGS, advance_to

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
ORDERED = NOW - timedelta(days=8)
SHIPPED = NOW - timedelta(days=4)
OWN = "Sounds good! I'll have another look at the colours tonight and get back to you."


pytestmark = pytest.mark.custom_listing


@pytest.fixture
def order(workspace: Workspace) -> BoughtOrder:
    """The receipt's order, which each test walks to a stage."""
    return BoughtOrder(workspace)


# ---------------------------------------------------------------------------
# Stages


def _photo_refused(order: BoughtOrder) -> None:
    advance_to(order.store, RECEIPT, "photo_check", at=ORDERED)
    transitions.photo_checked(order.store, RECEIPT, problem="the face is in shadow", at=ORDERED)


def _proof_ready(order: BoughtOrder) -> None:
    advance_to(order.store, RECEIPT, "awaiting_review", at=ORDERED)


def _proof_sent(order: BoughtOrder) -> None:
    advance_to(order.store, RECEIPT, "proof_sent", at=ORDERED)


def _replied(order: BoughtOrder, reading: Classification) -> None:
    transitions.reply_classified(
        order.store, RECEIPT, classification=reading, at=ORDERED, settings=SETTINGS
    )


def _question(order: BoughtOrder) -> None:
    _proof_sent(order)
    _replied(order, "question")


def _revision_ready(order: BoughtOrder) -> None:
    """The buyer asked for a change to the proof sent; a revision with it is ready to send."""
    _proof_sent(order)
    _replied(order, "changes")
    transitions.run_requested(order.store, RECEIPT, job="edit", at=ORDERED)
    versions = order.part.versions
    revision = Version(id=f"v{len(versions) + 1}", model=MODEL, made_at=ORDERED)
    order.change(versions=[*versions, revision])
    transitions.run_finished(order.store, RECEIPT, at=ORDERED, current=revision.id)


def _extra_revision_asked(order: BoughtOrder) -> None:
    for _ in range(SETTINGS.free_revisions + 1):  # and one at no cost
        _revision_ready(order)
        transitions.proof_sent(order.store, RECEIPT, at=ORDERED, settings=SETTINGS)
    _replied(order, "changes")
    assert order.status == "extra_revision_requested"


def _printing(order: BoughtOrder) -> None:
    advance_to(order.store, RECEIPT, "approved", at=ORDERED)
    notice = "Send the printing notice."
    drafted = Drafted(title="Printing", detail=notice, drafted="printing-notice")
    order.store.append(RECEIPT, new_event(drafted, ORDERED))


def _follow_up(order: BoughtOrder, **fields: object) -> None:
    sent = {"receipt": RECEIPT, "ordered_at": ORDERED, "shipped_at": SHIPPED}
    parcels = [Parcel(carrier="USPS", number="9400")]
    values = {**sent, "buyer_first_name": "Lena", "parcels": parcels, **fields}
    FollowUps(order.workspace).save(FollowUp.model_validate(values))


def _shipped(order: BoughtOrder, **fields: object) -> None:
    _proof_sent(order)
    advance_to(order.store, RECEIPT, "shipped", at=SHIPPED)
    _follow_up(order, **fields)


NOTED = {"shipped": SentOrSkipped(sent_at=NOW - timedelta(days=3))}
CHECKED_IN = {**NOTED, "delivered": SentOrSkipped(sent_at=NOW - timedelta(days=1))}


def _delivered(order: BoughtOrder) -> None:
    _shipped(order, delivered_at=NOW - timedelta(days=2), messages=NOTED)


def _review_due(order: BoughtOrder) -> None:
    _shipped(order, delivered_at=NOW - timedelta(days=2), messages=CHECKED_IN)


Stage = Callable[[BoughtOrder], None]
STAGES: dict[str, tuple[Stage, PanelKind | None]] = {
    "custom before proof, photo refused": (_photo_refused, "photo-request"),
    "proof ready": (_proof_ready, "proof"),
    "proof sent": (_proof_sent, "reminder"),
    "question pending": (_question, None),
    "revision ready": (_revision_ready, "revised-proof"),
    "extra revision requested": (_extra_revision_asked, "extra-revision-price"),
    "printing": (_printing, "printing-notice"),
    "shipped": (_shipped, "shipped"),
    "delivered": (_delivered, "delivered"),
    "review due": (_review_due, "review-request"),
    "regular order shipped": (_follow_up, "shipped"),
}
"""Each stage with the message the order could send at it; ``None`` when it could send none."""


def _draft(order: BoughtOrder, kind: PanelKind) -> str:
    workspace, settings = order.workspace, order.workspace.capture_settings()
    if (follow_up := as_follow_up_kind(kind)) is not None:
        return follow_up_messages.draft(workspace, order.follow_up, follow_up, settings.follow_ups)
    custom = as_buyer_message_kind(kind)
    assert custom is not None
    drafted = order_messages.draft(
        workspace, order.part, custom, settings.custom_designs, buyer_first_name="Lena"
    )
    assert drafted is not None, f"the fixture fills the {kind} message"
    return drafted


# ---------------------------------------------------------------------------
# Senders: what the panel inserted (if anything) and the words that went


class Sender(NamedTuple):
    inserts: bool
    """The panel inserted the stage's message before the seller pressed Send."""
    words: Callable[[str], str] | None
    """The words sent, from the stage's draft: they are the stage's message. ``None`` for the
    seller's own words, which aren't."""


SENDERS: dict[str, Sender] = {
    "panel kind kept": Sender(inserts=True, words=lambda d: d),
    "panel kind rewritten": Sender(inserts=True, words=None),
    "pasted draft": Sender(inserts=False, words=lambda d: d),
    "phone draft edited": Sender(
        inserts=False, words=lambda d: d.replace("Hi ", "Hey ", 1) + "\nThanks!"
    ),
    "own words": Sender(inserts=False, words=None),
}
PATHS = ("report", "capture")


def _send(order: BoughtOrder, path: str, words: str, *, kind: PanelKind | None = None) -> None:
    """The app hears of the message ``e1``: reported by the extension, or read by a capture,
    which can't tell what the panel inserted."""
    if path == "capture":
        order.said("e1", words, NOW, sender="seller")
    else:
        assert order.reported("e1", words, NOW, kind=kind) is not None


def _placed(conversation: Conversation) -> Placed | None:
    """The kind the conversation records for the message: its send's, the seller's own words
    for a send with no kind, and ``None`` while no send names it (undecided)."""
    said = conversation.message("e1")
    assert said is not None, "the message is recorded whatever its kind"
    send = conversation.send_of(said)
    if send is None:
        return None
    return send.kind if send.kind is not None else OWN_WORDS


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("stage", "sender"),
    [
        (stage, sender)
        for stage, (_, due) in STAGES.items()
        for sender in SENDERS
        if due is not None or sender == "own words"
    ],
)
def test_a_seller_message_gets_the_same_kind_on_both_paths(
    order: BoughtOrder, stage: str, sender: str, path: str
) -> None:
    seed, due = STAGES[stage]
    inserts, words = SENDERS[sender]
    seed(order)
    sent = OWN if words is None or due is None else words(_draft(order, due))

    _send(order, path, sent, kind=due if inserts else None)

    own = OWN_WORDS if due is None else None
    assert _placed(order.conversation) == (own if words is None else due)
    assert len(order.conversation.sends()) <= 1


# ---------------------------------------------------------------------------
# What each kind does to the order, on either path


@pytest.mark.parametrize("path", PATHS)
def test_a_proof_sent_from_the_phone_moves_the_order_and_keeps_the_proof(
    order: BoughtOrder, path: str
) -> None:
    _proof_ready(order)

    _send(order, path, _draft(order, "proof"))

    assert order.status == "proof_sent"
    assert [p.version for p in order.part.proofs_sent] == ["v1"]
    assert order.part.deadlines is not None
    assert (order.folder / "proofs" / "1" / "proof.json").is_file()
    [send] = order.conversation.sends()
    assert (send.kind, send.proof, send.how) == ("proof", 1, "recognised")


@pytest.mark.parametrize("path", PATHS)
def test_the_sellers_own_words_answer_a_pending_question(order: BoughtOrder, path: str) -> None:
    _question(order)
    _send(order, path, OWN)
    assert order.status == "proof_sent"


@pytest.mark.parametrize("path", PATHS)
def test_a_reminder_sent_from_the_phone_moves_the_order_to_reminder_sent(
    order: BoughtOrder, path: str
) -> None:
    _proof_sent(order)
    _send(order, path, _draft(order, "reminder"))
    assert order.status == "reminder_sent"


@pytest.mark.parametrize("path", PATHS)
def test_a_follow_up_is_marked_sent_at_the_time_etsy_shows(order: BoughtOrder, path: str) -> None:
    _follow_up(order)

    _send(order, path, _draft(order, "shipped"))

    shipped = order.follow_up.message("shipped")
    assert (shipped.sent_at, shipped.message_id) == (NOW, "e1")


def test_a_captured_proof_reads_only_the_buyer_replies_after_it(order: BoughtOrder) -> None:
    _proof_ready(order)

    order.capture(
        message("m1", "Any news?", NOW),
        message("e1", _draft(order, "proof"), NOW, "seller"),
        message("m2", "Love it!", NOW),
        at=NOW,
    )

    assert [t.message_id for t in order.store.require(RECEIPT).turns("custom")] == ["m2"]


def test_an_undecided_message_moves_nothing_and_waits_for_a_kind(order: BoughtOrder) -> None:
    _proof_sent(order)
    before = order.part

    _send(order, "report", OWN, kind="reminder")

    assert order.part == before
    assert _placed(order.conversation) is None


def test_a_message_read_undecided_is_applied_when_the_extension_reports_it(
    order: BoughtOrder,
) -> None:
    """The capture can come first: the report's panel kind then places it."""
    _proof_sent(order)
    words = _draft(order, "reminder") + "\n\nAlso, I love the colours you chose!"
    _send(order, "capture", words)

    _send(order, "report", words, kind="reminder")

    assert order.status == "reminder_sent"
    assert len(order.conversation.sends()) == 1


def test_a_message_already_applied_is_never_applied_again(order: BoughtOrder) -> None:
    _proof_ready(order)
    words = _draft(order, "proof")
    _send(order, "capture", words)
    before = order.part

    _send(order, "report", words, kind="proof")

    assert order.part == before
    assert len(order.conversation.sends()) == 1


def test_a_send_marked_by_hand_is_not_applied_when_it_is_read(order: BoughtOrder) -> None:
    _follow_up(order)
    words = _draft(order, "shipped")
    actions.mark_sent_by_hand(order.workspace, RECEIPT, "shipped", text=words, at=NOW)
    marked = order.follow_up.message("shipped")

    _send(order, "capture", words)

    assert order.follow_up.message("shipped") == marked
    assert len(order.conversation.sends()) == 1


@pytest.mark.parametrize("path", PATHS)
def test_a_message_that_reads_like_a_proof_is_no_proof_while_the_order_has_no_version(
    order: BoughtOrder, path: str
) -> None:
    """The panel offers no proof without a version to attach, so neither may the classifier,
    even when a stale panel reports it inserted one."""
    _proof_ready(order)
    words = _draft(order, "proof")
    order.change(current_version=None)
    before = order.part

    _send(order, path, words, kind="proof")

    assert _placed(order.conversation) != "proof"
    assert order.part == before
