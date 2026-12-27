"""Order follow-ups over HTTP: the Orders page's rows for them, the order page's routes, and
the extension's routes for an order the app follows up, regular or custom. Nothing here sends
on Etsy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.application.custom_design_jobs import RECEIPTS_JOB, custom_design_jobs
from etsy_listings.core.application.dependencies import ClientFactories
from etsy_listings.core.application.follow_up_jobs import follow_up_jobs
from etsy_listings.core.application.scheduler import TimedJob
from etsy_listings.core.clients.etsy.fakes import FakeEtsyMarketClient
from etsy_listings.core.clients.etsy.models import MarketListing
from etsy_listings.core.clients.etsy.transport import EtsyApiError
from etsy_listings.core.conversations import ConversationStore, FollowUpRead, Message
from etsy_listings.core.follow_ups import FollowUp, ReplyTurn, SentOrSkipped
from etsy_listings.core.follow_ups.model import Item
from etsy_listings.core.orders import Parcel
from etsy_listings.core.orders.runs import AgentThread, Owner
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app

from tests.support.builders import set_etsy_shop_id
from tests.support.clients import FakeClients
from tests.support.custom_journey import BUILD, extension_folder
from tests.support.custom_order import Api
from tests.support.follow_ups import FollowUps

ETSY_SHOP = 67961328
RECEIPT = 4270000001
NOW = datetime.now(UTC)
ACTIONS = f"/api/follow-ups/{RECEIPT}"
SHIPPED_NOTE = {"kind": "shipped"}


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    set_etsy_shop_id(workspace_root, ETSY_SHOP)
    return Workspace.discover(root_override=workspace_root)


@pytest.fixture
def market() -> FakeEtsyMarketClient:
    return FakeEtsyMarketClient()


def _order_jobs(workspace: Workspace, clients: ClientFactories) -> tuple[TimedJob, ...]:
    """The receipts job, which takes every order in (ADR-0070), and the follow-ups' jobs."""
    receipts = [job for job in custom_design_jobs(workspace, clients) if job.name == RECEIPTS_JOB]
    return (*receipts, *follow_up_jobs(workspace, clients))


@pytest.fixture
def api(workspace: Workspace, market: FakeEtsyMarketClient, tmp_path: Path) -> Api:
    app = create_app(
        workspace,
        clients=FakeClients(etsy_market=market).factories(),
        extension_dir=extension_folder(tmp_path),
        timed_jobs=_order_jobs,
    )
    client = TestClient(app, headers={"X-Extension-Version": BUILD})
    return Api(client, f"/api/orders/{RECEIPT}")


@pytest.fixture
def store(workspace: Workspace) -> FollowUps:
    return FollowUps(workspace)


def _shipped(store: FollowUps, receipt: int = RECEIPT, **fields: object) -> FollowUp:
    ordered, shipped = NOW - timedelta(days=3), NOW - timedelta(hours=2)
    sams = {"ordered_at": ordered, "buyer_first_name": "Sam", "shipped_at": shipped}
    found = FollowUp.model_validate({"receipt": receipt, **sams, **fields})
    store.save(found)
    return found


def _checked_in(store: FollowUps, *, replied: bool = True, reading: str | None = None) -> None:
    """Delivered and checked in; the buyer has replied, read as ``reading`` by the AI."""
    at = NOW - timedelta(hours=1)
    said = ConversationStore(store.workspace)
    if replied:
        reply = Message(message_id="m1", sender="buyer", text="Love it!", at=at, recorded_at=at)
        said.append(RECEIPT, reply)
    if reading is not None:
        read = {"at": at, "recorded_at": at, "messages": ["m1"], "by": "ai", "value": reading}
        said.append(RECEIPT, FollowUpRead.model_validate(read))
    _shipped(
        store,
        delivered_at=NOW - timedelta(days=2),
        messages={
            "shipped": SentOrSkipped(sent_at=NOW - timedelta(days=3)),
            "delivered": SentOrSkipped(sent_at=NOW - timedelta(days=1)),
        },
        replies=[ReplyTurn(message_id="m1")] if replied else [],
    )


# ------------------------------------------------------------------- the Orders page


def test_a_regular_row_carries_its_stages_with_what_happened_and_when(
    api: Api, store: FollowUps
) -> None:
    shipped = _shipped(store, parcels=[Parcel(number="1Z9", carrier="UPS")])

    stages = api.rows()[RECEIPT]["stages"]

    assert [s["name"] for s in stages] == ["Ordered", "Shipped", "Delivered", "Check-in", "Review"]
    assert [(s["state"], s["note"]) for s in stages[:3]] == [
        ("done", "Paid"),
        ("done", "UPS"),
        ("now", None),
    ]
    at = [s["at"] and datetime.fromisoformat(s["at"]) for s in stages[:3]]
    assert at == [shipped.ordered_at, shipped.shipped_at, None]


@pytest.mark.parametrize(
    ("etsy_title", "title"),
    [
        (
            "In The End It Doesn&#39;t Even Compile T-Shirt",
            "In The End It Doesn't Even Compile T-Shirt",
        ),
        ("R&amp;D &amp;amp; Debugging Tee", "R&D &amp; Debugging Tee"),
    ],
)
def test_saved_order_titles_show_as_plain_text(
    api: Api, store: FollowUps, etsy_title: str, title: str
) -> None:
    _shipped(store, items=[Item(transaction_id=1, title=f"{etsy_title}, Gift")])

    shown = api.get()["follow_up"]

    assert api.rows()[RECEIPT]["listing"] == shown["product"] == title
    assert shown["items"][0]["title"] == f"{title}, Gift"


def test_the_order_page_gets_the_follow_up_with_its_timeline(api: Api, store: FollowUps) -> None:
    _checked_in(store, reading="unhappy")

    page = api.get()

    shown = page["follow_up"]
    assert (shown["standing"], shown["group"]) == ("closed", "done")
    assert (shown["label"], shown["tone"]) == ("Closed", "neutral")
    assert (shown["reply_action"], shown["reply"]["text"]) == (None, "Love it!")
    steps = ["Shipped", "Delivered check-in", "Review request"]
    assert [s["title"] for s in shown["steps"]] == steps
    assert (page["receipt"], page["phase"]) == (RECEIPT, "follow_ups")
    assert (page["custom"], page["ended"]) == (None, False)
    assert [e["title"] for e in page["entries"]] == ["Ordered", "Delivered", "Shipped", None]
    assert len(page["timeline"]) == 3, "the order page's event stream picks up after its facts"
    reply = page["entries"][-1]
    assert (reply["id"], reply["who"]) == ("m1", "Sam")
    assert (reply["message"], reply["reply_reading"]) == ("Love it!", "unhappy")
    assert [(s["name"], s["state"]) for s in page["stages"]] == [
        ("Ordered", "done"),
        ("Shipped", "done"),
        ("Delivered", "done"),
        ("Check-in", "done"),
        ("Review", "skipped"),
    ]


def test_sync_backfills_listing_images_for_existing_orders(
    api: Api, store: FollowUps, market: FakeEtsyMarketClient
) -> None:
    image = "https://i.etsystatic.com/il_570xN.123.jpg"
    market.seed_listing(MarketListing(listing_id=555, shop_id=ETSY_SHOP, image_url=image))
    first = Item(transaction_id=1, listing_id=555)
    _shipped(store, items=[first, Item(transaction_id=2, listing_id=999)])
    _shipped(store, RECEIPT + 1, items=[first])

    synced = api.post("/api/orders/sync")

    assert [row["listing_image_url"] for row in synced["orders"]] == [image, image]
    shown = api.get()["follow_up"]["items"]
    assert [item["listing_image_url"] for item in shown] == [image, None]
    assert market.count("listings_by_ids") == 1

    market.fail("listings_by_ids", EtsyApiError(503, error="temporarily unavailable"))
    api.post("/api/orders/sync")
    assert api.rows()[RECEIPT]["listing_image_url"] == image


# --------------------------------------------------------------- the seller's actions


def test_skipping_and_undoing(api: Api, store: FollowUps) -> None:
    _shipped(store)

    skipped = api.post(f"{ACTIONS}/skip", SHIPPED_NOTE)["follow_up"]

    assert (skipped["group"], skipped["steps"][0]["skipped"]) == ("waiting", "seller")
    api.post(f"{ACTIONS}/unskip", SHIPPED_NOTE)
    assert api.get()["follow_up"]["due"] == "shipped"


def test_marking_sent_by_hand(api: Api, store: FollowUps) -> None:
    _shipped(store)

    api.post(f"{ACTIONS}/sent", SHIPPED_NOTE)

    assert store.require(RECEIPT).message("shipped").sent_at is not None
    [marked] = ConversationStore(store.workspace).load(RECEIPT).sends()
    assert (marked.kind, marked.how, marked.message_id) == ("shipped", "marked", None)
    assert (marked.text or "").startswith("Hi Sam,")
    page = api.get()
    assert page["follow_up"]["label"] == "On the way"
    [entry] = [e for e in page["entries"] if e["kind"] == "seller_message"]
    assert (entry["tag"], entry["message"]) == ("Shipped note", marked.text)


def test_the_sellers_reading_queues_the_review_request(api: Api, store: FollowUps) -> None:
    _checked_in(store, reading="unclear")

    row = api.post(f"{ACTIONS}/reading", {"reading": "happy"})["follow_up"]

    assert (row["due"], row["reply"]["read_by"]) == ("review-request", "seller")
    assert "review" in row["message"]


def test_the_seller_can_prepare_a_review_request_while_waiting(api: Api, store: FollowUps) -> None:
    _checked_in(store, replied=False)
    prepare = f"{ACTIONS}/prepare-review-request"

    def offered() -> Any:
        """What the extension's panel inserts when asked for the review request."""
        shown = api.get(f"/api/extension/orders/{RECEIPT}", message="review-request")
        return shown["message"] and shown["message"]["kind"]

    assert api.rows()[RECEIPT]["follow_up"]["can_prepare_review_request"] is True
    assert offered() is None

    row = api.post(prepare)["follow_up"]

    assert (row["due"], row["reply"]) == ("review-request", None)
    assert row["message"].startswith("Hi Sam,")
    assert offered() == "review-request"
    assert api.post(prepare)["follow_up"]["due_since"] == row["due_since"]
    assert not store.require(RECEIPT).message("review-request").settled

    message = {"id": "m9", "sender": "buyer", "text": "It hasn't arrived.", "at": NOW.isoformat()}
    api.post("/api/extension/messages", {"receipt": RECEIPT, "messages": [message]})
    assert api.get()["follow_up"]["due"] is None
    assert offered() is None
    api.post(prepare, status=422)


def test_a_t3_turn_records_its_reading_and_the_row_links_its_thread(
    api: Api, store: FollowUps
) -> None:
    _checked_in(store)
    thread = AgentThread(thread_id="t-1", link="http://t3/t-1")
    Owner(store.workspace, RECEIPT).save_thread(thread)

    api.post("/messages/m1/reading", {"value": "unhappy", "note": "too small"})
    api.post("/messages/nope/reading", {"value": "happy"}, 404)

    row = api.get()["follow_up"]
    assert (row["standing"], row["thread_link"]) == ("closed", "http://t3/t-1")
    assert row["reply"]["read_by"] == "ai"


# ----------------------------------------------------- the messages and their settings


def test_the_preview_fills_a_sample_order(api: Api) -> None:
    preview = "/api/follow-ups/messages/preview"

    filled = api.post(
        preview, {"text": "Hi {buyer_first_name}\nSigned {signature}\nFrom {shop_name}"}
    )

    def line(words: str, value: str, placeholder: str) -> list[dict[str, str | None]]:
        return [
            {"text": words, "placeholder": None},
            {"text": value, "placeholder": placeholder},
        ]

    lines = [line("Hi ", "Sam", "buyer_first_name"), line("From ", "TakeAHikeTees", "shop_name")]
    assert filled == {"lines": lines, "dropped": 1}
    assert "{oops}" in api.post(preview, {"text": "Hi {oops}"}, 422)["detail"]


def test_the_messages_take_their_text_from_common_copy_files(
    api: Api, workspace: Workspace
) -> None:
    shown = api.get("/api/follow-ups/messages")
    templates = shown["templates"]
    kinds = ["ship-by-extended", "shipped", "delivered", "review-request"]
    assert [t["kind"] for t in templates] == kinds
    assert "{new_ship_by}" in templates[0]["default_text"]
    assert "{tracking_url}" in templates[1]["default_text"]
    assert {"name": "signature", "label": "Your name"} in shown["placeholders"]
    ref = "common-copy/follow_up_messages/shipped.md"
    assert templates[1]["default_ref"] == ref
    assert [f["kinds"] for f in shown["files"] if f["ref"] == ref] == [["shipped"]]

    files = "/api/message-files/follow-ups"

    def save(name: str, body: str, status: int = 200) -> None:
        """Written as a file that isn't there yet."""
        headers = {"If-Match": "absent"}
        api.ask("PATCH", files, status, json={"ref": name, "body": body}, headers=headers)

    save(ref, "On its way: {tracking_url}")
    file = workspace.root / "common-copy" / "follow_up_messages" / "shipped.md"
    assert file.read_text(encoding="utf-8").endswith("---\nOn its way: {tracking_url}\n")
    save(ref, "Again", 412)
    save("common-copy/follow_up_messages/gone.md", "Hi", 404)
    api.post(files, {**SHIPPED_NOTE, "body": "Hi {oops}"}, 422)
    api.post(files, {"kind": "proof", "body": "Hi"}, 422)
    created = api.post(files, {**SHIPPED_NOTE, "body": "Hi there"})["ref"]
    assert created == "common-copy/follow_up_messages/shipped-2.md"
    assert created in [f["ref"] for f in api.get("/api/follow-ups/messages")["files"]]


def test_the_send_switches_and_the_delay_are_saved_through_settings(api: Api) -> None:
    settings = "/api/admin/settings"
    chosen = "common-copy/follow_up_messages/shipped-2.md"
    follow_ups = {
        "signature": "Eli",
        "delivered": {"after_days": 2},
        "shipped": {"ref": chosen},
    }

    headers = {"If-Match": api.get(settings)["revision"]}
    saved = api.ask("PATCH", settings, json={"follow_ups": follow_ups}, headers=headers)

    assert saved["follow_ups"]["delivered"] == {"send": True, "ref": None, "after_days": 2}
    assert saved["follow_ups"]["shipped"]["ref"] == chosen


def test_a_receipt_neither_custom_nor_followed_is_404(api: Api) -> None:
    api.get("/api/orders/1", 404)
    api.get("/api/extension/orders/1", 404)
    api.post("/api/extension/messages", {"receipt": 1, "messages": []}, 404)
    sent = {"receipt": 1, "message_id": "e1", "kind": None, "text": "Hi"}
    api.post("/api/extension/sent", sent, 404)
