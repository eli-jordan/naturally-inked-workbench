"""Sending from the order's timeline (ADR-0080): the seller approves the drafted message on the
order page, the extension's poll picks it up, claims it once, sends it on Etsy and reports what
it read back. Nothing here talks to Etsy: the tests play the extension."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.application.follow_ups import actions
from etsy_listings.core.application.receipts import send_watch
from etsy_listings.core.conversations import ConversationStore, Message
from etsy_listings.core.follow_ups import FollowUp
from etsy_listings.core.orders.model import Order, PrintifyShip, ReceiptFields, Status
from etsy_listings.core.orders.store import OrderStore
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app

from tests.support.custom_journey import BUILD, extension_folder
from tests.support.custom_order import Api
from tests.support.follow_ups import FollowUps
from tests.support.orders import custom_part

RECEIPT = 4270000001
NOW = datetime.now(UTC).replace(microsecond=0)
EDITED = "Hi Sam, your shirt is on its way! Tracking to follow. Thanks so much."
REWRITTEN = "Good news Sam: the parcel left this morning, so look out for the postman on Friday!"
READ_BACK = {"message_id": "13021991700", "text": EDITED, "at": NOW.isoformat()}


class Outbox(Api):
    """The order page's Send button and the extension that sends what it approved."""

    def approve(self, **body: object) -> Any:
        return self.post("/outbox", {"kind": "shipped", "text": EDITED, **body})

    def poll(self) -> list[dict[str, Any]]:
        return list(self.get("/api/extension/send-watch")["outbox"])

    def claim(self, status: int = 200) -> Any:
        return self.post(f"/api/extension/outbox/{RECEIPT}/claim", status=status)

    def report(self, how: str, claim: str, status: int = 204, **body: object) -> None:
        self.post(f"/api/extension/outbox/{RECEIPT}/{how}", {"claim": claim, **body}, status)

    def ends(self, how: str, **body: object) -> None:
        """The extension claims the approved message, then says how the send went."""
        self.report(how, self.claim()["claim"], **body)

    def captures(self, message_id: str, text: str) -> None:
        """The extension reads a message of the seller's in the conversation."""
        at = datetime.now(UTC).isoformat()
        read = {"id": message_id, "sender": "seller", "text": text, "at": at}
        self.post("/api/extension/messages", {"receipt": RECEIPT, "messages": [read]})

    def row(self) -> dict[str, Any]:
        return self.rows()[RECEIPT]

    def shipped_note_done(self) -> bool:
        steps = self.get()["follow_up"]["steps"]
        return [s["state"] for s in steps if s["kind"] == "shipped"] == ["done"]


@pytest.fixture
def outbox(workspace: Workspace, tmp_path: Path) -> Outbox:
    app = create_app(workspace, extension_dir=extension_folder(tmp_path))
    client = TestClient(app, headers={"X-Extension-Version": BUILD})
    return Outbox(client, f"/api/orders/{RECEIPT}")


@pytest.fixture
def shipped(workspace: Workspace) -> None:
    """Sam's order shipped two hours ago: the shipped note is due."""
    ordered, shipped = NOW - timedelta(days=3), NOW - timedelta(hours=2)
    FollowUps(workspace).save(
        FollowUp(receipt=RECEIPT, ordered_at=ordered, buyer_first_name="Sam", shipped_at=shipped)
    )


@pytest.mark.usefixtures("shipped")
def test_an_approved_message_is_sent_once_and_moves_the_order_as_its_kind(outbox: Outbox) -> None:
    page = outbox.get()
    draft = page["draft"]
    assert (draft["kind"], draft["tag"], draft["attachments"]) == ("shipped", "Shipped note", [])
    assert draft["text"] == page["follow_up"]["message"]
    assert page["next_step"]["title"] == "Send Sam the shipped note"
    assert page["outgoing"] is None
    assert page["extension"] == {"online": False, "seen_at": None}

    assert outbox.approve()["draft"] is None

    [send] = outbox.poll()
    assert abs(send.pop("since") - datetime.now(UTC).timestamp()) < 60
    assert send == {
        "receipt": RECEIPT,
        "kind": "shipped",
        "text": EDITED,
        "conversation_id": None,
        "ship_by_to": None,
        "attachments": [],
    }
    assert outbox.get()["extension"]["online"]

    claim = outbox.claim()["claim"]
    outbox.claim(409)
    outbox.report("sent", claim, **READ_BACK)

    page = outbox.get()
    assert page["outgoing"] is None
    assert outbox.shipped_note_done()
    assert [d["message_id"] for d in page["delivered"]] == ["13021991700"]
    sent = next(e for e in page["entries"] if e["id"] == "13021991700")
    assert (sent["message"], sent["tag"]) == (EDITED, "Shipped note")
    assert outbox.row()["next_step"]["message"] is None


@dataclass(frozen=True)
class Going:
    """What the page and its row say of an approved message, once the extension has done
    ``how`` with it."""

    how: str | None
    state: str
    body: str
    message: dict[str, str]
    """The step's message as both show it: what it does, and the fields it fills."""
    report: dict[str, object] = field(default_factory=dict)


GOING = [
    Going(
        None,
        "approved",
        "Approved. Chrome sends it on Etsy.",
        {"does": "wait", "says": "Approved, sending soon"},
    ),
    Going(
        "claimed",
        "sending",
        "Chrome is sending it on Etsy now.",
        {"does": "wait", "says": "Sending…"},
    ),
    Going(
        "sent",
        "sent",
        "Sent. The app is checking Etsy's conversation for it.",
        {"does": "wait", "says": "Sent, checking Etsy"},
    ),
    Going(
        "failed",
        "retrying",
        "Etsy didn't take it yet. Chrome tries again soon.",
        {"does": "wait", "says": "Not sent yet, trying again"},
        {"error": "No Send button"},
    ),
]


@pytest.mark.usefixtures("shipped")
@pytest.mark.parametrize("going", GOING, ids=lambda g: g.state)
def test_the_page_and_its_row_say_how_a_send_is_going_and_ask_for_nothing(
    outbox: Outbox, going: Going
) -> None:
    outbox.approve()
    if going.how == "claimed":
        outbox.claim()
    elif going.how is not None:
        outbox.ends(going.how, **going.report)

    page, row = outbox.get(), outbox.row()

    outgoing = page["outgoing"]
    assert (outgoing["state"], outgoing["text"]) == (going.state, EDITED)
    assert (outgoing["tag"], outgoing["error"]) == ("Shipped note", going.report.get("error"))
    assert (outgoing["retry_at"] is not None) is (going.state == "retrying")
    step = page["next_step"]
    assert (step["kind"], step["title"]) == ("on_its_way", "Shipped note on its way to Sam")
    assert (step["body"], step["primary"]) == (going.body, None)
    blank = {"kind": "shipped", "review": None, "says": None, "error": None}
    assert step["message"] == row["next_step"]["message"] == blank | going.message
    assert (row["group"], row["label"]) == ("waiting", "Shipped note on its way")
    assert row["next"] == "Shipped note on its way to Sam"
    assert (page["delivered"], outbox.shipped_note_done()) == ([], False)
    assert len(outbox.poll()) == (1 if going.state == "approved" else 0)


@pytest.mark.usefixtures("shipped")
def test_a_send_that_failed_for_good_waits_for_the_seller_who_can_put_it_aside(
    outbox: Outbox,
) -> None:
    review = {"does": "review", "kind": "shipped", "review": "Review the note"}
    blank = {"says": None, "error": None}
    assert outbox.get()["next_step"]["message"] == blank | review
    assert outbox.row()["next_step"]["message"] == blank | review
    outbox.approve()

    outbox.ends("failed", error="Etsy said: message not sent", maybe_sent=True)

    page, row = outbox.get(), outbox.row()
    outgoing = page["outgoing"]
    assert (outgoing["state"], outgoing["maybe_sent"]) == ("failed", True)
    assert outgoing["error"] == "Etsy said: message not sent"
    assert (page["next_step"]["kind"], row["group"]) == ("due_message", "needs_you")
    settle = review | {
        "does": "settle",
        "says": "Not sent: open the order",
        "error": "Couldn't confirm it went: check the conversation.",
    }
    assert page["next_step"]["message"] == row["next_step"]["message"] == settle
    assert outbox.poll() == []
    cancelled = outbox.ask("DELETE", "/outbox")
    assert (cancelled["outgoing"], cancelled["draft"]["kind"]) == (None, "shipped")


@pytest.mark.usefixtures("shipped")
def test_an_approval_may_be_changed_or_cancelled_until_the_extension_claims_it(
    outbox: Outbox,
) -> None:
    outbox.approve()
    assert outbox.ask("DELETE", "/outbox")["outgoing"] is None
    assert outbox.poll() == []
    outbox.claim(409)

    outbox.approve()
    outbox.ends("failed", error="No Send button")
    assert outbox.approve()["outgoing"]["state"] == "approved", "trying again approves it anew"
    assert len(outbox.poll()) == 1

    outbox.approve(text="Hi Sam, it shipped today.")
    assert outbox.claim()["send"]["text"] == "Hi Sam, it shipped today.", "approved since the poll"
    outbox.post("/outbox", {"kind": "shipped", "text": "x"}, 409)
    outbox.ask("DELETE", "/outbox", 409)
    assert outbox.get()["outgoing"]["text"] == "Hi Sam, it shipped today."


@pytest.mark.usefixtures("shipped")
@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"kind": "review-request", "text": "Leave a review?"}, id="not due"),
        pytest.param({"kind": "shipped", "text": "   "}, id="empty"),
        pytest.param({"kind": "ship-by-extended", "text": "New date"}, id="no date"),
    ],
)
def test_only_a_message_the_order_could_send_is_approved(
    outbox: Outbox, body: dict[str, object]
) -> None:
    outbox.post("/outbox", body, 422)

    assert outbox.poll() == []


@pytest.mark.usefixtures("shipped")
def test_the_extension_reports_only_what_it_claimed_though_the_app_was_updated_meanwhile(
    outbox: Outbox,
) -> None:
    outbox.approve()
    outbox.report("failed", "made-up", 409, error="x")
    outbox.report("sent", "made-up", 409, message_id="1", text=EDITED)

    claim = outbox.claim()["claim"]
    old = {"X-Extension-Version": "an-older-build"}
    route = f"/api/extension/outbox/{RECEIPT}"
    assert outbox.ask("POST", f"{route}/claim", 409, headers=old)["detail"]["expected"] == BUILD
    outbox.ask("POST", f"{route}/sent", 204, json={"claim": claim}, headers=old)


def test_an_unknown_order_has_nothing_to_approve(outbox: Outbox) -> None:
    outbox.post("/outbox", {"kind": "shipped", "text": "x"}, 404)
    outbox.ask("DELETE", "/outbox", 404)


@pytest.mark.usefixtures("shipped")
def test_a_send_with_nothing_read_back_waits_for_the_conversations_read(
    outbox: Outbox, workspace: Workspace
) -> None:
    """A first message started from the order: the tab never showed the conversation."""
    outbox.approve()
    outbox.ends("sent")
    assert send_watch.watching(workspace, now=datetime.now(UTC)).new_conversation

    read = datetime.now(UTC)
    ConversationStore(workspace).append(
        RECEIPT,
        Message(message_id="older", sender="seller", text="Hi", at=NOW, recorded_at=NOW),
        Message(message_id="1302", sender="seller", text=EDITED, at=read, recorded_at=read),
    )

    page = outbox.get()
    assert page["outgoing"] is None
    assert [d["message_id"] for d in page["delivered"]] == ["1302"]
    assert outbox.row()["next_step"]["message"]["says"] is None


@pytest.mark.usefixtures("shipped")
@pytest.mark.parametrize(
    ("how", "body"),
    [("sent", {}), ("failed", {"error": "Etsy said nothing", "maybe_sent": True})],
)
def test_a_rewritten_message_read_later_is_the_kind_approved(
    outbox: Outbox, how: str, body: dict[str, object]
) -> None:
    outbox.approve(text=REWRITTEN)
    outbox.ends(how, **body)

    if how == "failed":
        outbox.captures("1303", "Which size was it again?")
        assert outbox.get()["outgoing"]["state"] == "failed", "another message isn't taken for it"

    outbox.captures("1302", REWRITTEN)

    page = outbox.get()
    assert (page["outgoing"], page["draft"]) == (None, None)
    assert outbox.shipped_note_done(), "the words are nothing like the app's draft"


@pytest.mark.usefixtures("shipped")
@pytest.mark.parametrize("route", ["sent", "skip"])
def test_a_message_the_seller_settles_by_hand_is_never_sent_after(
    outbox: Outbox, route: str
) -> None:
    outbox.approve()

    page = outbox.post(f"/api/follow-ups/{RECEIPT}/{route}", {"kind": "shipped"})

    assert page["outgoing"] is None
    assert outbox.poll() == []
    outbox.claim(409)


@pytest.mark.usefixtures("shipped")
def test_an_approval_the_order_no_longer_sends_is_dropped_when_claimed(
    outbox: Outbox, workspace: Workspace
) -> None:
    outbox.approve()
    actions.mark_sent_by_hand(workspace, RECEIPT, "shipped", text=EDITED, at=NOW)

    outbox.claim(409)

    assert outbox.get()["outgoing"] is None
    assert outbox.poll() == []


# ------------------------------------------------------------------- a new ship-by date

NEW_DATE = {"kind": "ship-by-extended", "text": ""}


@pytest.fixture
def suggested(outbox: Outbox, workspace: Workspace) -> datetime:
    """Judy's order ships after its ship-by date: the page suggests a later one."""
    judys = FollowUp(
        receipt=RECEIPT,
        ordered_at=NOW - timedelta(days=5),
        buyer_first_name="Judy",
        ship_by=NOW + timedelta(hours=20),
        printify_ship=PrintifyShip(status="in-production", ships_at=NOW + timedelta(days=4)),
    )
    FollowUps(workspace).save(judys)
    return datetime.fromisoformat(outbox.get()["ship_by"]["suggested"])


def test_a_new_ship_by_date_goes_with_its_note(
    outbox: Outbox, workspace: Workspace, suggested: datetime
) -> None:
    to = suggested.isoformat()
    note = outbox.get("/ship-by/note", to=to)["note"]
    assert outbox.row()["group"] == "needs_you"
    assert outbox.get()["ship_by"]["held"] is None

    page = outbox.approve(kind="ship-by-extended", text=note, ship_by_to=to)

    assert page["outgoing"]["ship_by_to"] is not None
    assert page["ship_by"]["held"] == (
        "The new date and its note are on their way: the timeline shows how it went."
    )
    row = outbox.row()
    assert (row["group"], row["next_step"]["kind"]) == ("waiting", "on_its_way")
    assert row["next_step"]["title"] == "New ship-by date on its way to Judy"
    [send] = outbox.poll()
    assert (send["kind"], send["text"]) == ("ship-by-extended", note)
    assert send["ship_by_to"] == int(suggested.timestamp())
    outbox.ends("sent")

    page = outbox.get()
    assert datetime.fromisoformat(page["ship_by"]["due"]) == suggested
    assert page["outgoing"]["state"] == "sent"
    assert send_watch.watching(workspace, now=datetime.now(UTC)).new_conversation


def test_a_ship_by_date_etsy_wouldnt_take_is_refused(outbox: Outbox, suggested: datetime) -> None:
    too_late = (NOW + timedelta(hours=20, days=60)).isoformat()

    outbox.post("/outbox", {**NEW_DATE, "ship_by_to": too_late}, 422)

    assert outbox.poll() == []


def test_a_ship_by_date_moved_on_etsy_by_hand_isnt_moved_again(
    outbox: Outbox, suggested: datetime
) -> None:
    outbox.approve(**NEW_DATE, ship_by_to=suggested.isoformat())

    page = outbox.post("/ship-by", {"to": suggested.isoformat()})

    assert page["outgoing"] is None
    assert outbox.poll() == []


# ------------------------------------------- a custom order's message that moves nothing

ASKED = [
    ("needs_photo", "photo-request", ("Waiting for Sam's new photo", "waiting")),
    (
        "extra_revision_requested",
        "extra-revision-price",
        ("Create Sam's custom order", "needs_you"),
    ),
]


@pytest.mark.parametrize(("status", "kind", "then"), ASKED)
def test_a_message_that_leaves_the_status_isnt_asked_for_again_until_the_buyer_writes(
    outbox: Outbox, workspace: Workspace, status: Status, kind: str, then: tuple[str, str]
) -> None:
    order = custom_part(status, receipt=RECEIPT, revisions_used=3)
    fields = ReceiptFields(receipt=RECEIPT, ordered_at=NOW, buyer_first_name="Sam")
    OrderStore(workspace).save(Order(**fields.model_dump(), custom=order))
    before = outbox.get()
    assert (before["draft"]["kind"], before["group"]) == (kind, "needs_you")

    outbox.approve(kind=kind)
    outbox.ends("sent", **READ_BACK | {"text": REWRITTEN})

    page, row = outbox.get(), outbox.row()
    assert (page["next_step"]["title"], page["group"]) == then
    assert (row["next_step"]["title"], row["group"]) == then
    assert (page["next_step"]["message"], page["draft"]) == (None, None)
    outbox.post("/outbox", {"kind": kind, "text": EDITED}, 422)

    asked = Message(message_id="b1", sender="buyer", text="Why?", at=NOW, recorded_at=NOW)
    ConversationStore(workspace).append(RECEIPT, asked)

    page = outbox.get()
    assert page["next_step"]["title"] == before["next_step"]["title"]
    assert (page["draft"]["kind"], page["group"]) == (kind, "needs_you")
