"""The seller's orders API, ``/api/orders`` (technical design, *UI*; interactions, *Custom
orders page* and *The order page*; plan PR 10). Every status change goes through the
transition table; no route sends on Etsy or touches Printify."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.application.orders import agent_api
from etsy_listings.core.application.orders.design_runs import request_run
from etsy_listings.core.application.orders.shipping import close_delivered
from etsy_listings.core.application.scheduler import TimedJob
from etsy_listings.core.config.custom_designs import DesignBudgetSettings
from etsy_listings.core.conversations import ConversationStore, CustomRead, FollowUpRead, Message
from etsy_listings.core.errors import ConflictError
from etsy_listings.core.follow_ups import FollowUp
from etsy_listings.core.orders import Variant, transitions
from etsy_listings.core.orders.runs import AgentThread, Owner, load_run, run_dir, save_run
from etsy_listings.core.workspace.sqlite import KV_INTAKE_HEALTH, kv_set, state_db
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app
from etsy_listings.server.api.orders import OrderEventLog

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.clients import FakeClients
from tests.support.custom_order import MODEL, RECEIPT, Api, BoughtOrder, custom_shop
from tests.support.follow_ups import FollowUps
from tests.support.orders import Stage, advance_to, order_run
from tests.support.print_files import FakeUpscaler, blocked_on_its_print_file, print_png
from tests.support.t3 import LINK, THREAD, key_design

OTHER = 4270811300
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    return custom_shop(workspace_root)


@pytest.fixture
def order(workspace: Workspace) -> BoughtOrder:
    return BoughtOrder(workspace)


@pytest.fixture
def api(client: TestClient) -> Api:
    return Api(client)


def _walk(
    order: BoughtOrder,
    status: Stage = "paid",
    receipt: int = RECEIPT,
    *,
    at: datetime = NOW,
    picked: str | None = None,
) -> None:
    """Ana's order, walked to ``status``; a generate run leaves two candidates."""
    advance_to(
        order.store,
        receipt,
        status,
        at=at,
        model=MODEL,
        versions=2,
        picked=picked,
        buyer="Ana",
        current=False,
        variant=Variant(colour="Black", size="L"),
        answers={"photo": "photo/1.jpg"},
    )


def _said(order: BoughtOrder, sender: Any, text: str, message_id: str = "130219") -> None:
    said = Message(message_id=message_id, sender=sender, text=text, at=NOW, recorded_at=NOW)
    ConversationStore(order.workspace).append(RECEIPT, said)


def _budget(order: BoughtOrder, run: str) -> dict[str, Any]:
    return dict(json.loads((run_dir(order.workspace, run) / "budget.json").read_bytes()))


GENERATED = [
    ("Photo", "done"),
    ("Proof", "now"),
    ("Buyer approval", "todo"),
    ("Printing", "todo"),
    ("Shipped", "todo"),
]


def test_the_list_carries_each_order_with_its_presentation_and_the_needs_you_count(
    order: BoughtOrder, api: Api
) -> None:
    _walk(order, "awaiting_review")
    order.change(shared={"ship_by": NOW + timedelta(days=5)})
    _walk(order, receipt=OTHER, at=NOW + timedelta(hours=1))

    assert api.get("/api/orders")["needs_you"] == 1
    ours, other = api.rows()[RECEIPT], api.rows()[OTHER]
    assert (ours["label"], ours["group"]) == ("Pick a proof", "needs_you")
    assert (other["label"], other["group"]) == ("Generating", "waiting")
    assert other["waiting"] is True
    assert ours["next"] == "Pick the design for Ana's proof"
    assert (ours["photo"], ours["ship_by"]) == ("photo/1.jpg", "2026-12-07T12:00:00Z")
    assert (ours["listing"], ours["variant"]) == (LISTING, "Black · L")
    assert (ours["custom"], ours["follow_up"]) == (True, None)
    step = ours["next_step"]
    assert (step["kind"], step["title"]) == ("custom", "Pick the design for Ana's proof")
    assert step["body"]
    assert step["primary"]["label"] == "Send proof for approval"
    assert [(s["name"], s["state"]) for s in ours["stages"]] == GENERATED


def test_an_order_s_row_and_page_link_to_printify_once_it_is_made_there(
    order: BoughtOrder, api: Api
) -> None:
    """Its row keeps the ship-by date beside the day it shipped."""
    _walk(order, "awaiting_review")
    assert (api.rows()[RECEIPT]["printify_url"], api.get()["printify_url"]) == (None, None)

    made = {"printify_order_id": "abc", "printify_order_label": "28877318.6"}
    order.change(shared={**made, "ship_by": NOW + timedelta(days=5), "shipped_at": NOW})

    row = api.rows()[RECEIPT]
    assert row["printify_url"] == (
        "https://printify.com/app/store/28877318/orders/1?sort=-created_at&searchKey=28877318.6"
    )
    assert api.get()["printify_url"] == row["printify_url"]
    assert datetime.fromisoformat(row["ship_by"]) == NOW + timedelta(days=5)
    assert datetime.fromisoformat(row["shipped_at"]) == NOW


def test_the_order_page_carries_its_versions_timeline_and_the_row_s_status(
    order: BoughtOrder, api: Api
) -> None:
    _walk(order, "awaiting_review")

    page, row = api.get(), api.rows()[RECEIPT]

    shared = ("label", "tone", "group", "waiting", "next_step")
    assert {k: page[k] for k in shared} == {k: row[k] for k in shared}
    assert page["next_step"]["kind"] == "custom"
    assert page["custom"]["order"]["status"] == "awaiting_review"
    assert [v["id"] for v in page["custom"]["order"]["versions"]] == ["v1", "v2"]
    shown = page["custom"]["presentation"]
    assert (shown["label"], shown["stage"], shown["stage_warning"]) == ("Pick a proof", 1, False)
    assert shown["next"]["primary"] == {
        "label": "Send proof for approval",
        "does": "etsy",
        "message": None,
        "url": None,
    }
    assert [(s["name"], s["state"]) for s in page["stages"]] == GENERATED
    triggers = [e["payload"]["trigger"] for e in page["timeline"] if e["kind"] == "status"]
    assert triggers == ["intake", "run_requested", "photo_checked", "run_finished"]


def test_the_order_page_names_the_listing_s_questions_mockup_editor_and_colour(
    order: BoughtOrder, api: Api
) -> None:
    """The ordered colour is named as mockup photos are: ``exceptions.yaml``, else its slug. An
    order whose listing is gone still opens, without what the listing says."""
    workspace = order.workspace
    proofs = [{"model": "gpt-image-2"}, {"model": MODEL}, {"model": MODEL}]
    custom_shop(workspace.root, proofs=proofs, proof_mockup={"template": "flat-lay-01"})
    workspace.exceptions_file().write_bytes(b"Heather Prism Peach: prism-peach\n")
    _walk(order)
    order.change(variant=Variant(colour="Heather Prism Peach", size="L"))

    custom = api.get()["custom"]

    assert custom["questions"] == [{"id": "photo", "type": "photo", "label": "Photo of your pet"}]
    assert custom["listing_mockup"] == {"template": "flat-lay-01", "position": None}
    assert custom["colour_slug"] == "prism-peach"
    assert custom["editor"] == {
        "models": [{"id": "gpt-image-2", "cost": "0.05"}, {"id": MODEL, "cost": "0.03"}],
        "free_revisions": 2,
        "max_generations": 8,
        "style_reference": False,
    }

    order.change(listing="retired-and-deleted")
    gone = api.get()["custom"]
    assert (gone["questions"], gone["listing_mockup"]) == ([], None)


def test_the_order_serves_its_listing_s_style_reference_when_it_has_one(
    order: BoughtOrder, api: Api
) -> None:
    _walk(order)
    address = f"/api/files/style-references/{LISTING}/"
    assert api.client.get(address).status_code == 404
    reference = order.workspace.root / "designs" / "style.png"
    reference.parent.mkdir(exist_ok=True)
    reference.write_bytes(key_design((40, 50)))
    custom_shop(order.workspace.root, style_reference="designs/style.png")

    served = api.client.get(address)

    assert (served.status_code, served.content) == (200, reference.read_bytes())
    assert api.get()["custom"]["editor"]["style_reference"] is True


def _syncing(workspace: Workspace, run: Any) -> Api:
    def jobs(_workspace: Workspace, _clients: Any) -> tuple[TimedJob, ...]:
        return (TimedJob("etsy_receipts", timedelta(hours=1), run, label="Receipts"),)

    app = create_app(workspace, clients=FakeClients().factories(), timed_jobs=jobs)
    return Api(TestClient(app), "/api/orders")


def test_sync_orders_takes_in_receipts_now_and_says_when(order: BoughtOrder) -> None:
    orders = _syncing(order.workspace, lambda: _walk(order))
    assert orders.get()["synced_at"] is None

    synced = orders.post("/sync")

    assert [row["receipt"] for row in synced["orders"]] == [RECEIPT]
    assert synced["synced_at"] is not None
    assert orders.get()["synced_at"] == synced["synced_at"]


def test_a_sync_that_fails_says_so_and_needs_the_receipts_job(
    workspace: Workspace, api: Api
) -> None:
    def failing() -> None:
        raise RuntimeError("Etsy was down")

    assert "server log" in _syncing(workspace, failing).post("/sync", status=502)["detail"]
    api.post("/api/orders/sync", status=503)


def test_picking_a_version_makes_it_current_and_the_page_and_row_name_the_last_one(
    order: BoughtOrder, api: Api
) -> None:
    _walk(order, "awaiting_review")

    for version in ("v1", "v2"):
        part = api.post("/current-version", {"version": version})["custom"]["order"]
        assert (part["current_version"], part["status"]) == (version, "proof_ready")
        assert order.part.current_version == version
    page = api.post("/current-version", {"version": "v1"})

    assert page["next_step"]["primary"]["label"] == "Send Candidate A to Ana"
    assert api.rows()[RECEIPT]["next_step"]["primary"]["label"] == "Send Candidate A to Ana"
    assert page["custom"]["presentation"]["send_labels"] == {
        "v1": "Send Candidate A to Ana",
        "v2": "Send Candidate B to Ana",
    }


def test_the_order_takes_its_own_mockup_and_resets_to_the_listing(
    order: BoughtOrder, api: Api
) -> None:
    """Each change is one ``changed`` event the order's SSE stream carries to other open pages;
    saving the same mockup again sends nothing."""
    _walk(order, "awaiting_review")
    corners = [(300.0, 200.0), (700.0, 210.0), (690.0, 700.0), (290.0, 690.0)]
    position = {"bounding_box": [{"x": x, "y": y} for x, y in corners]}
    choice = {"template": "flat-lay-01", "position": position}

    adjusted = api.ask("PUT", "/mockup", json=choice)
    api.ask("PUT", "/mockup", json=choice)

    assert adjusted["custom"]["order"]["mockup"] == choice
    assert order.part.mockup is not None
    assert order.part.mockup.template == "flat-lay-01"
    assert order.payloads("changed") == [{"what": "mockup"}]

    api.ask("DELETE", "/mockup")

    assert order.part.mockup is None
    assert order.payloads("changed") == [{"what": "mockup"}] * 2


def test_not_right_on_an_approved_order_only_corrects_the_reading(
    order: BoughtOrder, api: Api
) -> None:
    _walk(order, "approved", picked="v1")
    read = CustomRead(at=NOW, recorded_at=NOW, messages=["130219"], by="ai", value="approval")
    _said(order, "buyer", "Love it!")
    ConversationStore(order.workspace).append(RECEIPT, read)

    api.post("/messages/130219/classification", {"classification": "changes"})

    assert (order.status, order.runs) == ("approved", [])
    readings = order.conversation.custom_readings()
    assert [(r.by, r.value) for r in readings] == [("ai", "approval"), ("seller", "changes")]


def test_the_design_editor_queues_an_edit_run_with_its_notes_and_budget(
    order: BoughtOrder, api: Api
) -> None:
    _walk(order, "proof_ready", picked="v2")
    budget = {"max_generations": 3, "max_spend": "0.30"}

    queued = api.post("/runs", {"job": "edit", "notes": "Greener eyes", "budget": budget}, 201)

    assert queued["custom"]["order"]["status"] == "generating"
    run = queued["custom"]["runs"][-1]
    assert (run["job"], run["state"], run["notes"]) == ("edit", "queued", "Greener eyes")
    saved = _budget(order, run["id"])
    assert (saved["max_generations"], saved["max_spend"], saved["max_versions"]) == (3, 0.3, 3)
    assert saved["allowed_models"] == [MODEL]


def test_the_design_editor_s_models_narrow_what_the_run_may_use(
    order: BoughtOrder, api: Api
) -> None:
    custom_shop(order.workspace.root, proofs=[{"model": MODEL}, {"model": "gpt-image-2"}])
    _walk(order, "awaiting_review")

    queued = api.post("/runs", {"job": "generate", "models": ["gpt-image-2"]}, 201)

    budget = _budget(order, queued["custom"]["runs"][-1]["id"])
    assert budget["allowed_models"] == ["gpt-image-2"]
    assert budget["model_costs"] == {"gpt-image-2": 0.05}


def test_the_order_page_links_the_order_s_thread_once_it_has_one(
    order: BoughtOrder, api: Api
) -> None:
    _walk(order)
    assert api.get()["custom"]["thread"] is None

    run = request_run(order.workspace, RECEIPT, job="photo-check", at=NOW)
    save_run(order.workspace, run.model_copy(update={"thread_id": THREAD, "link": LINK}))
    assert api.get()["custom"]["thread"] is None, "a run's own thread isn't the order's"

    thread = AgentThread(thread_id="mcp:new", link="https://t3/new")
    Owner.of(order.workspace, run.id).save_thread(thread)
    saved = api.get()["custom"]["thread"]
    assert (saved["thread_id"], saved["link"]) == ("mcp:new", "https://t3/new")


def test_retry_now_queues_a_failed_edit_run_again_with_its_notes_and_budget(
    order: BoughtOrder, api: Api
) -> None:
    _walk(order, "proof_ready")
    budget = DesignBudgetSettings(max_generations=2, max_spend=Decimal("0.20"))
    run = request_run(
        order.workspace, RECEIPT, job="edit", at=NOW, notes="Greener eyes", budget=budget
    )
    save_run(order.workspace, run.model_copy(update={"state": "failed", "ended_at": NOW}))
    transitions.blocked(order.store, RECEIPT, cause="run_failed", detail="It stopped.", at=NOW)

    api.post("/retry")

    assert order.status == "generating"
    failed, again = order.runs
    assert (failed.id, failed.state) == (run.id, "failed")
    assert (again.job, again.state, again.notes) == ("edit", "queued", "Greener eyes")
    queued = _budget(order, again.id)
    assert (queued["max_generations"], queued["max_spend"]) == (2, 0.2)


def test_finishing_a_resumed_generate_run_moves_the_order_to_pick_a_proof(
    order: BoughtOrder, api: Api
) -> None:
    """The run stopped to ask (exit 2) and carried on in its T3 thread."""
    _walk(order)
    transitions.run_requested(order.store, RECEIPT, job="photo-check", at=NOW)
    transitions.photo_checked(order.store, RECEIPT, problem=None, at=NOW)
    run = order_run(order.workspace, RECEIPT, job="generate", at=NOW, state="asking")
    asked = {"started_at": NOW, "ended_at": NOW, "thread_id": THREAD, "link": LINK}
    save_run(order.workspace, run.model_copy(update=asked))
    said = agent_api.AgentVersion(MODEL, "Ok")
    agent_api.add_version(order.workspace, run.id, key_design(), said, FakeUpscaler())

    finished = api.post(f"/runs/{run.id}/finish")

    assert finished["custom"]["order"]["status"] == "awaiting_review"
    assert load_run(order.workspace, run.id).state == "finished"
    [ended] = order.payloads("agent_run")
    assert (ended["run"], ended["outcome"]) == (run.id, "completed")
    assert (ended["versions"], ended["link"]) == (["v1"], LINK)


# --------------------------------------------------------------- the order's stream


def _stream(api: Api, after: int | None = None, **params: Any) -> list[dict[str, Any]]:
    """One dict per SSE frame past ``after``: ``id`` and ``event`` as sent, ``data`` decoded."""
    headers = {} if after is None else {"Last-Event-ID": str(after)}
    answer = api.client.get(f"{api.root}/events", headers=headers, params=params)
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/event-stream")
    frames = []
    for block in answer.text.strip("\n").split("\n\n") if answer.text else []:
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        frames.append({**fields, "data": json.loads(fields["data"])})
    return frames


def test_the_order_stream_pushes_a_status_event_when_a_transition_happens(
    order: BoughtOrder, api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    _walk(order)
    seen = len(order.store.events(RECEIPT))
    waiting = threading.Event()
    wait = OrderEventLog.wait_for_events

    def waited(log: OrderEventLog, after: int, /, *, timeout: float) -> Any:
        waiting.set()
        return wait(log, after, timeout=timeout)

    monkeypatch.setattr(OrderEventLog, "wait_for_events", waited)
    with ThreadPoolExecutor(1) as pool:
        stream = pool.submit(_stream, api, seen)
        assert waiting.wait(timeout=10), "the stream never opened"
        transitions.run_requested(order.store, RECEIPT, job="photo-check", at=NOW)
        transitions.cancelled(order.store, RECEIPT, at=NOW)
        frames = stream.result(timeout=15)

    sent = [(str(seen + 1), "status"), (str(seen + 2), "status")]
    assert [(f["id"], f["event"]) for f in frames] == sent
    assert [f["data"]["payload"]["to"] for f in frames] == ["photo_check", "cancelled"]
    assert frames[0]["data"]["kind"] == "status"
    assert [f["id"] for f in _stream(api)] == ["1", "2", "3"], "all of it from the start"
    assert [f["data"]["payload"]["to"] for f in _stream(api, after=2)] == ["cancelled"]


def test_the_order_stream_says_when_the_conversation_grows(order: BoughtOrder) -> None:
    """A captured message goes into the receipt's conversation, not the log: the stream sends a
    silent ``changed`` frame at the log's position so the page reloads."""
    _walk(order)
    seen = len(order.store.events(RECEIPT))
    log = OrderEventLog(order.store, RECEIPT)
    _said(order, "buyer", "Is it ready?")

    grew, done = log.wait_for_events(seen, timeout=1)
    quiet, _ = log.wait_for_events(seen, timeout=0)

    told = [(seen, "changed", {"what": "conversation"})]
    assert [(e.seq, e.kind, e.payload) for e in grew] == told
    assert (done, quiet) == (False, [])


def test_the_order_stream_tells_of_a_message_that_came_after_the_page_was_read(
    order: BoughtOrder, api: Api
) -> None:
    """A page opened from a copy read ahead of time opens its stream well after that read, and
    a message isn't in the log ``Last-Event-ID`` replays."""
    _walk(order)
    transitions.cancelled(order.store, RECEIPT, at=NOW)
    _said(order, "buyer", "First")
    page = api.get()
    read = {"after": len(page["timeline"]), "heard": page["conversation_entries"]}

    assert _stream(api, **read) == []
    _said(order, "buyer", "Second", message_id="130220")
    assert [f["event"] for f in _stream(api, **read)] == ["changed"]


def test_a_regular_order_s_stream_tells_its_page_of_a_new_fact(order: BoughtOrder) -> None:
    """Every order has a log (ADR-0070): a regular order's page hears its delivery."""
    follow_ups = FollowUps(order.workspace)
    follow_ups.save(FollowUp(receipt=RECEIPT, ordered_at=NOW, shipped_at=NOW))
    seen = len(order.store.events(RECEIPT))
    log = OrderEventLog(order.store, RECEIPT)
    delivered = NOW + timedelta(days=3)
    follow_ups.update(RECEIPT, lambda f: f.model_copy(update={"delivered_at": delivered}))

    told, done = log.wait_for_events(seen, timeout=1)

    assert [(e.seq, e.id, e.at) for e in told] == [(seen + 1, "follow-up-delivered", delivered)]
    assert done is False


def test_a_cancelled_order_s_stream_replays_its_log_and_ends(order: BoughtOrder, api: Api) -> None:
    cancelled = FollowUp(receipt=RECEIPT, ordered_at=NOW, cancelled_at=NOW + timedelta(hours=1))
    FollowUps(order.workspace).save(cancelled)
    heard = [f["data"]["id"] for f in _stream(api)]
    assert heard == ["follow-up-ordered", "follow-up-cancelled"]

    _walk(order, "proof_sent", receipt=OTHER, picked="v1")
    transitions.cancelled(order.store, OTHER, at=NOW)
    assert api.of(OTHER).get()["ended"] is True


def test_a_delivered_custom_order_s_page_keeps_hearing_its_follow_up(
    order: BoughtOrder, api: Api
) -> None:
    """Delivery closes the custom part, but the follow-up carries on: the check-in reply's
    reading still reaches the page."""
    _walk(order, "shipped", picked="v1")
    delivered = NOW + timedelta(days=3)
    order.change(shared={"delivered_at": delivered})
    close_delivered(order.store, RECEIPT, at=delivered)
    assert order.status == "closed"
    seen = len(order.store.events(RECEIPT))
    log = OrderEventLog(order.store, RECEIPT)
    ConversationStore(order.workspace).append(
        RECEIPT,
        Message(message_id="m1", sender="buyer", text="Love it!", at=delivered, recorded_at=NOW),
        FollowUpRead(at=delivered, recorded_at=NOW, messages=["m1"], by="ai", value="happy"),
    )

    told, done = log.wait_for_events(seen, timeout=1)

    assert api.get()["ended"] is False
    assert ([(e.seq, e.kind) for e in told], done) == ([(seen, "changed")], False)


# ----------------------------------------------------------- pictures and the print file


def test_a_cleared_order_answers_404_for_each_deleted_picture_and_lists_no_photo(
    order: BoughtOrder, api: Api
) -> None:
    """Technical design, *Retention and backups*: 90 days after delivery the photo and the
    versions are deleted. A page or a tab left open asks for them; each answer is a clean 404."""
    _walk(order, "awaiting_review")
    order.change(buyer_data_deleted_at=NOW)

    for path in ("photo/1.jpg", "photo/crop.png", "versions/v1.png"):
        for thumbnail in ({}, {"thumbnail": 1}):
            api.get(f"/api/files/orders/{RECEIPT}/{quote(path, safe='')}", 404, **thumbnail)
    design = f"orders/{RECEIPT}/versions/v1.png"
    api.get("/api/mockup-preview", 404, design=design, template="x")
    assert api.rows()[RECEIPT]["photo"] is None
    assert api.get()["custom"]["order"]["buyer_data_deleted_at"]


def test_a_row_shows_the_photo_check_s_crop_once_there_is_one(order: BoughtOrder, api: Api) -> None:
    _walk(order)
    (order.folder / "photo").mkdir(parents=True)
    (order.folder / "photo" / "crop.png").write_bytes(key_design(size=(64, 64)))

    assert api.rows()[RECEIPT]["photo"] == "photo/crop.png"


def test_fix_with_an_agent_queues_a_print_file_job_whose_file_is_checked_at_once(
    order: BoughtOrder, api: Api
) -> None:
    workspace = order.workspace
    blocked_on_its_print_file(order.store, RECEIPT, at=NOW)
    card = api.get()["custom"]["presentation"]["next"]
    assert card["title"] == "The print file needs fixing"
    assert card["print_file"] == {"problems": ["3.1% of it is semi-transparent."]}

    run = api.post("/print-file-run", status=201)["custom"]["runs"][-1]

    assert (run["job"], run["state"]) == ("print-file", "queued")
    brief = (run_dir(workspace, run["id"]) / "brief.txt").read_text(encoding="utf-8")
    for part in ("Job: print-file", "approved design (v1)", "semi-transparent"):
        assert part in brief
    save_run(workspace, load_run(workspace, run["id"]).model_copy(update={"state": "running"}))
    said = agent_api.AgentVersion(MODEL, "")
    with pytest.raises(ConflictError, match="it makes no designs"):
        agent_api.add_version(workspace, run["id"], key_design(), said, FakeUpscaler())
    agent_api.print_file(workspace, run["id"], print_png())
    assert order.status == "finishing"


def test_a_supplied_print_file_that_passes_leaves_nothing_to_print_anyway(
    order: BoughtOrder, api: Api
) -> None:
    blocked_on_its_print_file(order.store, RECEIPT, at=NOW)

    image = {"image": ("print.png", print_png(), "image/png")}
    supplied = api.ask("POST", "/print-file", files=image)

    assert supplied["custom"]["order"]["status"] == "finishing"
    api.post("/print-anyway", status=409)


def test_the_order_list_carries_the_intake_alert(workspace: Workspace, api: Api) -> None:
    with state_db(workspace).write() as conn:
        kv_set(conn, KV_INTAKE_HEALTH, json.dumps({"failures": 3, "error": "Etsy is down"}))

    alert = api.get("/api/orders")["intake_alert"]

    assert "last 3 order syncs" in alert
    assert "Etsy is down" in alert


# ------------------------------------------------------------------------- refusals


class _Refusal(NamedTuple):
    at: Stage | None
    """How far the order has come; ``None`` is no order at all."""
    route: str
    body: dict[str, Any] | None
    status: int
    detail: str = ""


READ_AS_APPROVAL = {"classification": "approval"}
_REFUSALS = {
    "unknown-order": _Refusal(None, "GET ", None, 404, str(RECEIPT)),
    "stream-unknown-order": _Refusal(None, "GET /events", None, 404),
    "pick-once-approved": _Refusal(
        "approved", "POST /current-version", {"version": "v2"}, 409, "approved"
    ),
    "pick-unknown": _Refusal("awaiting_review", "POST /current-version", {"version": "v9"}, 409),
    "mockup-unknown-template": _Refusal(
        "awaiting_review", "PUT /mockup", {"template": "no-such-template"}, 422
    ),
    "mockup-locked": _Refusal("approved", "PUT /mockup", {"template": "flat-lay-01"}, 409),
    "mockup-reset-locked": _Refusal("approved", "DELETE /mockup", None, 409),
    "reclassify-seller-message": _Refusal(
        "proof_sent", "POST /messages/130219/classification", READ_AS_APPROVAL, 409
    ),
    "reclassify-unknown-message": _Refusal(
        "proof_sent", "POST /messages/nope/classification", READ_AS_APPROVAL, 404
    ),
    "run-model-not-allowed": _Refusal(
        "awaiting_review",
        "POST /runs",
        {"job": "edit", "models": ["gpt-image-2"]},
        422,
        "gpt-image-2",
    ),
    "run-once-approved": _Refusal("approved", "POST /runs", {"job": "generate", "notes": "x"}, 409),
    "retry-not-blocked": _Refusal("awaiting_review", "POST /retry", None, 409),
    "print-job-not-blocked": _Refusal("paid", "POST /print-file-run", None, 409),
}


@pytest.mark.parametrize("case", _REFUSALS.values(), ids=_REFUSALS)
def test_a_refused_request_answers_its_status_and_changes_nothing(
    order: BoughtOrder, api: Api, case: _Refusal
) -> None:
    if case.at is not None:
        _walk(order, case.at, picked="v1" if case.at in ("approved", "proof_sent") else None)
        _said(order, "seller", "Here is your proof!")

    def stored() -> tuple[object, ...]:
        return order.store.load(RECEIPT), order.runs, order.store.events(RECEIPT)

    before = stored()

    method, path = case.route.split(" ")
    refused = api.ask(method, path, case.status, json=case.body)

    assert case.detail in str(refused["detail"])
    assert stored() == before
