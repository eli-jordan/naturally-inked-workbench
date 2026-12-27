"""The ``deadlines`` job (technical design, *Timed work*; design.md, *Silence*; plan P5):
at the stated reply time a reminder is drafted for the seller to send; at the print-anyway
time the latest proof counts as approved and a printing notice is drafted. A reply before
either cancels it. Driven directly with a fixed clock."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.orders import deadlines
from etsy_listings.core.application.orders.deadlines import check_deadlines
from etsy_listings.core.config.custom_designs import CustomDesignsSettings
from etsy_listings.core.orders import OrderStore, transitions
from etsy_listings.core.orders.events import Classification
from etsy_listings.core.orders.runs import RunState

from tests.support.builders import edit_listing
from tests.support.custom_order import BoughtOrder, custom_designs, custom_shop, message
from tests.support.orders import (
    advance_to,
    assert_regular_order_untouched,
    order_run,
    seed_regular_order,
)

RECEIPT = 4269902218
SENT = datetime(2026, 12, 2, 18, 30, tzinfo=UTC)


def _after(hours: float) -> datetime:
    return SENT + timedelta(hours=hours)


@dataclass(frozen=True)
class Waiting(BoughtOrder):
    """A custom order whose proof is out; every time is hours after it was sent."""

    receipt: int = RECEIPT

    def send_proof(self) -> None:
        advance_to(self.store, RECEIPT, "proof_sent", at=SENT)

    def check(self, *hours: float) -> None:
        for passed in hours:
            check_deadlines(self.workspace, now=_after(passed))

    def replied(self, classification: Classification, hours: float) -> None:
        transitions.reply_classified(
            self.store,
            RECEIPT,
            classification=classification,
            at=_after(hours),
            settings=CustomDesignsSettings(),
        )

    @property
    def drafts(self) -> dict[str, str]:
        """The text drafted for each message; one drafted twice fails."""
        found = [note for note in self.payloads("app") if "drafted" in note]
        drafts = {draft["drafted"]: draft["text"] for draft in found}
        assert len(drafts) == len(found)
        return drafts


@pytest.fixture
def unsent(workspace_root: Path) -> Waiting:
    shop = custom_shop(workspace_root)
    edit_listing(workspace_root, etsy={"title": "Custom Pet Portrait Shirt, Woodcut Dog Tee"})
    order = Waiting(shop)
    advance_to(order.store, RECEIPT, "awaiting_review", at=SENT - timedelta(days=1), versions=2)
    return order


@pytest.fixture
def order(unsent: Waiting) -> Waiting:
    unsent.send_proof()
    return unsent


def test_a_reminder_is_drafted_once_the_stated_reply_time_passes(order: Waiting) -> None:
    order.check(23.9)
    assert (order.status, order.drafts) == ("proof_sent", {})

    order.check(24, 24.2)

    assert (order.status, list(order.drafts)) == ("silent", ["reminder"])
    assert order.drafts["reminder"].startswith("Hi Lena,")
    assert "your Custom Pet Portrait Shirt." in order.drafts["reminder"]


def test_the_latest_proof_prints_once_the_print_anyway_time_passes(order: Waiting) -> None:
    order.check(24)
    transitions.reminder_sent(order.store, RECEIPT, at=_after(25))

    order.check(47.9)
    assert order.status == "reminder_sent"

    order.check(48)

    part = order.part
    assert (part.status, part.current_version, part.deadlines) == ("approved", "v2", None)
    assert part.version("v2").role == "approved"
    assert list(order.drafts) == ["reminder", "printing-notice"]
    assert "printing with the design as shown" in order.drafts["printing-notice"]


def test_both_times_come_from_the_settings(unsent: Waiting) -> None:
    custom_designs(unsent.workspace.root, reply_within_hours=6, print_anyway_after_hours=10)
    unsent.send_proof()

    unsent.check(6)
    assert unsent.status == "silent"

    unsent.check(10)
    assert unsent.status == "approved"


def test_a_server_down_past_both_times_prints_and_drafts_only_the_notice(order: Waiting) -> None:
    """A late reminder saying there is still time would be untrue once the proof prints."""
    order.check(60, 61)

    assert (order.status, list(order.drafts)) == ("approved", ["printing-notice"])


@pytest.mark.parametrize("classification", ["approval", "changes", "question"])
def test_a_reply_before_the_reminder_cancels_both(
    order: Waiting, classification: Classification
) -> None:
    order.replied(classification, 2)
    before = order.part

    order.check(24, 48)

    assert (order.part, order.drafts) == (before, {})


def test_a_reply_after_the_reminder_cancels_the_print_anyway(order: Waiting) -> None:
    order.check(24)
    order.replied("question", 30)

    order.check(48)

    assert (order.status, list(order.drafts)) == ("question", ["reminder"])


@pytest.mark.parametrize("attempts", [0, 1, 2])
def test_a_reply_still_being_read_holds_the_print_anyway(order: Waiting, attempts: int) -> None:
    """The buyer replied in time; its reading turn is waiting, out in T3 Code, or sent again
    (ADR-0070). The old proof mustn't print meanwhile."""
    order.capture(message("m1", "please change the ears"), at=_after(47))
    stored = order.store.require(RECEIPT)
    tried = stored.with_turn("m1", lambda t: t.model_copy(update={"read_attempts": attempts}))
    order.store.save(tried)

    order.check(48)

    assert (order.status, order.drafts) == ("proof_sent", {})


@pytest.mark.parametrize("state", ["queued", "running", "asking", "blocked"])
def test_a_classify_run_left_from_before_holds_the_print_anyway(
    order: Waiting, state: RunState
) -> None:
    """Until the reading job takes such a run over, its reply counts as still being read."""
    notes = "please change the ears"
    order_run(order.workspace, RECEIPT, job="classify", notes=notes, at=_after(47), state=state)

    order.check(48)

    assert (order.status, order.drafts) == ("proof_sent", {})


def test_a_deadline_that_fails_is_logged_and_tried_next_run(
    order: Waiting, monkeypatch: pytest.MonkeyPatch
) -> None:
    passed: list[int] = []

    def flaky(_store: OrderStore, receipt: int, *_: object) -> None:
        passed.append(receipt)
        raise OSError("the order folder is locked")

    monkeypatch.setattr(deadlines, "_pass", flaky)

    order.check(48)

    assert passed == [RECEIPT]


def test_a_regular_order_has_no_reply_clock(order: Waiting) -> None:
    before = seed_regular_order(order.workspace, at=_after(24))

    order.check(24)

    assert order.status == "silent"
    assert_regular_order_untouched(order.workspace, before)
