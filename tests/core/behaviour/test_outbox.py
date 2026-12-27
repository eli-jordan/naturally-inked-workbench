"""The outbox's clock (ADR-0080): a claim nobody reports on reads as *couldn't confirm* after
five minutes, and the extension reads as online while its last poll is under three minutes
old."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from etsy_listings.core.application.receipts import outbox, send_watch
from etsy_listings.core.application.receipts.sent import SellerMessage
from etsy_listings.core.conversations import ConversationStore, Message
from etsy_listings.core.errors import ConflictError
from etsy_listings.core.follow_ups import FollowUp
from etsy_listings.core.orders.store import OrderStore
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.follow_ups import FollowUps

RECEIPT = 4270000001
NOW = datetime.now(UTC).replace(microsecond=0)
TEXT = "Hi Sam, your shirt is on its way!"
HOUR = 60


def _at(minutes: float) -> datetime:
    return NOW + timedelta(minutes=minutes)


@dataclass(frozen=True)
class Outbox:
    """One shipped order's outbox; every time is minutes after its message is approved."""

    workspace: Workspace

    def approve(self, minutes: float = 0, text: str = TEXT) -> outbox.Outgoing:
        return outbox.approve(self.workspace, RECEIPT, "shipped", text, now=_at(minutes))

    def claim(self, minutes: float = 0) -> str:
        claim = outbox.claim(self.workspace, RECEIPT, now=_at(minutes)).claim
        assert claim is not None
        return claim

    def fail(
        self, minutes: float, *, claim: str | None = None, maybe_sent: bool = False
    ) -> outbox.Outgoing:
        """The extension reports a failure, on a claim it makes then unless one is given."""
        claim = claim or self.claim(minutes)
        why = "Etsy didn't load"
        return outbox.report_failed(
            self.workspace, RECEIPT, claim, why, maybe_sent=maybe_sent, now=_at(minutes)
        )

    def sent(self, minutes: float, claim: str, *, read_back: bool = True) -> None:
        at = _at(minutes)
        said = SellerMessage(message_id="1302", text=TEXT, at=at) if read_back else None
        outbox.report_sent(self.workspace, RECEIPT, claim, said, now=at)

    def read_on_etsy(self, text: str, minutes: float) -> None:
        at = _at(minutes)
        said = Message(message_id="read", sender="seller", text=text, at=at, recorded_at=at)
        ConversationStore(self.workspace).append(RECEIPT, said)

    def now(self, minutes: float) -> outbox.Outgoing | None:
        """The message, which the order page and the Orders list must tell alike."""
        shown = outbox.outgoing(self.workspace, RECEIPT, now=_at(minutes))
        listed = outbox.all_outgoing(self.workspace, now=_at(minutes)).get(RECEIPT)
        assert (shown and shown.state) == (listed and listed.state)
        return shown

    def state(self, minutes: float) -> str | None:
        shown = self.now(minutes)
        return shown.state if shown else None

    def due(self, minutes: float) -> list[int]:
        """The receipts the extension is given to send."""
        return [found.receipt for found in outbox.approved(self.workspace, now=_at(minutes))]


@pytest.fixture
def box(workspace: Workspace) -> Outbox:
    shipped = FollowUp(
        receipt=RECEIPT,
        ordered_at=NOW - timedelta(days=3),
        buyer_first_name="Sam",
        shipped_at=NOW - timedelta(hours=2),
    )
    FollowUps(workspace).save(shipped)
    return Outbox(workspace)


@pytest.fixture
def approved(box: Outbox) -> Outbox:
    box.approve()
    return box


@pytest.fixture
def unseen(approved: Outbox) -> Outbox:
    """A send the tab couldn't read back, such as a buyer's first message."""
    approved.sent(0, approved.claim(), read_back=False)
    return approved


def test_a_claim_with_no_report_reads_as_couldnt_confirm_after_five_minutes(
    approved: Outbox,
) -> None:
    approved.claim()

    assert approved.state(4) == "sending"
    stuck = approved.now(5)
    assert stuck is not None
    assert (stuck.state, stuck.maybe_sent, stuck.error) == ("failed", True, outbox.UNCONFIRMED)


def test_a_stuck_claim_may_be_put_aside_and_a_late_report_still_counts(approved: Outbox) -> None:
    claim = approved.claim()

    approved.fail(6, claim=claim, maybe_sent=True)
    approved.sent(6, claim)

    assert approved.now(6) is None
    [delivered] = outbox.delivered(approved.workspace, RECEIPT)
    assert (delivered.approved_at, delivered.sent_at) == (NOW, _at(6))


def test_the_extension_is_online_while_it_polled_in_the_last_three_minutes(
    workspace: Workspace,
) -> None:
    assert not outbox.online(workspace, now=NOW)

    outbox.seen(workspace, now=NOW)

    assert outbox.online(workspace, now=NOW + timedelta(minutes=2, seconds=59))
    assert not outbox.online(workspace, now=NOW + timedelta(minutes=3))


def test_sent_messages_are_forgotten_after_thirty_days(approved: Outbox) -> None:
    approved.sent(0, approved.claim())
    workspace = approved.workspace
    later = NOW + outbox.KEEP_SENT
    OrderStore(workspace).update(RECEIPT, lambda o: o.model_copy(update={"delivered_at": later}))

    outbox.approve(workspace, RECEIPT, "delivered", TEXT, now=later + timedelta(days=5))

    assert outbox.delivered(workspace, RECEIPT) == []


def test_a_failed_send_is_tried_again_with_doubling_gaps_for_half_an_hour(
    approved: Outbox,
) -> None:
    retries = [approved.fail(minutes).retry_at for minutes in (0, 1, 3, 7, 15)]

    assert retries == [_at(minutes) for minutes in (1, 3, 7, 15, 30)]
    assert approved.state(16) == "retrying"
    gave_up = approved.fail(30)
    assert (gave_up.state, gave_up.retry_at, gave_up.attempts) == ("failed", None, 6)
    assert approved.state(30) == "failed"
    assert approved.due(HOUR) == []


def test_a_retry_goes_back_to_the_extension_only_once_it_is_due(approved: Outbox) -> None:
    approved.fail(0)
    early = 59 / 60

    assert approved.due(early) == []
    with pytest.raises(ConflictError):
        approved.claim(early)
    assert approved.due(1) == [RECEIPT]
    assert outbox.claim(approved.workspace, RECEIPT, now=_at(1)).attempts == 1


def test_only_a_send_that_may_have_gone_has_its_conversation_checked_and_is_not_tried_again(
    approved: Outbox,
) -> None:
    approved.fail(0)
    assert not send_watch.watching(approved.workspace, now=NOW).new_conversation, (
        "Etsy never had it"
    )

    failed = approved.fail(1, maybe_sent=True)

    assert (failed.state, failed.retry_at) == ("failed", None)
    assert send_watch.watching(approved.workspace, now=_at(2)).new_conversation
    assert approved.due(HOUR) == []


def test_a_retry_may_be_cancelled_and_try_again_starts_the_count_afresh(approved: Outbox) -> None:
    approved.fail(0)

    approved.approve(0.5)
    fresh = approved.now(0.5)
    outbox.cancel(approved.workspace, RECEIPT, now=_at(0.6))

    assert fresh is not None
    assert (fresh.state, fresh.attempts, fresh.first_failed_at) == ("approved", 0, None)
    assert approved.now(0.6) is None


def test_a_send_never_read_back_asks_the_seller_to_check_it_after_an_hour(unseen: Outbox) -> None:
    assert _at(HOUR) == NOW + outbox.CONFIRM_WITHIN

    assert unseen.state(HOUR - 1 / 60) == "sent"
    asked = unseen.now(HOUR)
    assert asked is not None
    assert (asked.state, asked.maybe_sent, asked.error) == ("failed", True, outbox.UNSEEN)


def test_a_send_never_read_back_may_be_put_aside_or_approved_anew(unseen: Outbox) -> None:
    unseen.approve(HOUR)
    assert unseen.state(HOUR) == "approved"

    unseen.sent(HOUR, unseen.claim(HOUR), read_back=False)
    outbox.cancel(unseen.workspace, RECEIPT, now=_at(2 * HOUR))
    assert unseen.now(2 * HOUR) is None


def test_a_send_that_may_have_gone_settles_once_the_conversation_shows_it(
    approved: Outbox,
) -> None:
    approved.claim()

    approved.read_on_etsy(TEXT, 30)

    assert approved.now(30) is None


def test_another_message_read_after_a_send_isnt_taken_for_it(unseen: Outbox) -> None:
    unseen.read_on_etsy("Yes, we also print it in blue.", 30)

    assert unseen.state(30) == "sent"
    assert outbox.delivered(unseen.workspace, RECEIPT) == []


def test_trying_a_send_that_may_have_gone_again_looks_for_it_since_the_first_approval(
    approved: Outbox,
) -> None:
    approved.fail(1, maybe_sent=True)

    again = approved.approve(9)
    edited = approved.approve(9, text="Other words")

    assert (again.approved_at, again.looked_for_since) == (_at(9), NOW)
    assert edited.looked_for_since == _at(9)


def test_a_chrome_whose_claim_timed_out_cant_report_on_the_next_one(approved: Outbox) -> None:
    """The PC slept mid-send; the seller tried again and another Chrome is sending it."""
    slept = approved.claim()
    approved.approve(10)
    approved.claim(10)

    with pytest.raises(ConflictError):
        approved.fail(10, claim=slept)
    with pytest.raises(ConflictError):
        approved.sent(10, slept, read_back=False)

    assert approved.state(10) == "sending"


def test_a_ship_by_date_etsy_took_counts_though_the_order_shipped_meanwhile(box: Outbox) -> None:
    due = NOW + timedelta(days=1)
    order = FollowUp(receipt=RECEIPT, ordered_at=NOW - timedelta(days=3), ship_by=due)
    FollowUps(box.workspace).save(order)
    to = due + timedelta(days=3)
    outbox.approve(box.workspace, RECEIPT, "ship-by-extended", "", ship_by_to=to, now=NOW)
    claim = box.claim()
    shipped = {"shipped_at": NOW}
    OrderStore(box.workspace).update(RECEIPT, lambda o: o.model_copy(update=shipped))

    box.sent(0, claim, read_back=False)

    assert box.state(0) == "sent"


def test_a_shipped_note_isnt_sent_once_the_parcel_is_delivered(approved: Outbox) -> None:
    delivered = {"delivered_at": _at(HOUR)}
    FollowUps(approved.workspace).update(RECEIPT, lambda f: f.model_copy(update=delivered))

    with pytest.raises(ConflictError):
        approved.claim(2 * HOUR)
    assert approved.now(2 * HOUR) is None
