"""The design agent's API, ``/api/design-runs/{run}/…`` (technical design, *What the agent
can call*; ADR-0065; plan PR 8b, P4 and P7): the agent writes only through these. None sends
a message or touches Printify, and only ``finish`` and a run's first version move the order,
through the transition table. A seller session also takes what the order's state waits for,
through the same rules as the order page."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from etsy_listings.core.application.orders.agent_api import open_session
from etsy_listings.core.application.orders.buyer_replies import CapturedMessage
from etsy_listings.core.application.orders.design_runs import request_run
from etsy_listings.core.application.receipts import reports
from etsy_listings.core.config.custom_designs import CustomDesignsSettings
from etsy_listings.core.conversations import CHECKOUT_NOTE, ConversationStore, Message
from etsy_listings.core.orders import Version, transitions
from etsy_listings.core.orders.runs import (
    RunCaps,
    RunJob,
    RunRecord,
    RunState,
    load_run,
    run_dir,
    save_run,
)
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.custom_order import MODEL, RECEIPT, Api, BoughtOrder, custom_shop
from tests.support.orders import order_run
from tests.support.print_files import approved_order, blocked_on_its_print_file, print_png
from tests.support.print_files import key_design as print_key_design
from tests.support.t3 import key_design

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
SETTINGS = CustomDesignsSettings()
SMALL = "928x1152 is below 2K: the short side needs at least 1536 px."


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    return custom_shop(workspace_root)


@pytest.fixture
def order(workspace: Workspace) -> BoughtOrder:
    return BoughtOrder(workspace)


@pytest.fixture
def bought(order: BoughtOrder) -> None:
    order.bought(NOW, answers={"photo": "photo/1.jpg"})


class Agent(Api):
    """One run's API, as the agent calls it."""

    def upload(self, path: str, image: bytes, status: int = 201, **form: str) -> Any:
        files = {"image": ("design.png", image, "image/png")}
        return self.ask("POST", path, status, files=files, data=form)

    def add(self, image: bytes, status: int = 201, **form: str) -> Any:
        fields = {"model": MODEL, "verdict": "Likeness ok", **form}
        return self.upload("/versions", image, status, **fields)

    def log(self, text: str) -> None:
        self.post("/log", {"text": text}, 201)


def _run(
    order: BoughtOrder,
    client: TestClient,
    job: RunJob = "photo-check",
    state: RunState = "running",
) -> tuple[RunRecord, Agent]:
    """A run as the queue leaves it once its T3 thread has started, and the agent's API to it."""
    workspace = order.workspace
    record = request_run(workspace, RECEIPT, job="photo-check", at=NOW, notes="Crop to Bella")
    if job != "photo-check":
        transitions.photo_checked(order.store, RECEIPT, problem=None, at=NOW)
        record = order_run(workspace, RECEIPT, job=job, at=NOW)
        (run_dir(workspace, record.id) / "brief.txt").write_bytes(
            b"Use the custom-order-design skill."
        )
    started = record.model_copy(update={"state": state, "started_at": NOW})
    save_run(workspace, started)
    return started, Agent(client, f"/api/design-runs/{record.id}")


@pytest.mark.usefixtures("bought")
def test_each_version_and_log_line_is_saved_and_is_a_step_on_the_order_s_timeline(
    order: BoughtOrder, client: TestClient
) -> None:
    """The order page's SSE stream carries the order's events, so a run's progress shows
    while it works (interactions, *Design editor*: "Design agent working" and the step)."""
    run, agent = _run(order, client, "generate")

    added = agent.add(key_design())
    agent.log("Regenerating for stray text")

    assert (added["id"], added["warning"]) == ("v1", None)
    with Image.open(order.folder / "versions" / "v1.png") as saved:
        assert (saved.mode, saved.size) == ("RGBA", (4500, 5400)), "cut out, ready to print"
        assert saved.getpixel((0, 0))[3] == 0
    assert load_run(order.workspace, run.id).versions == ["v1"]
    steps = [e.payload for e in order.store.events(RECEIPT) if "step" in e.payload]
    assert steps == [
        {"run": run.id, "step": f"Saved version v1 with {MODEL}.", "version": "v1"},
        {"run": run.id, "step": "Regenerating for stray text"},
    ]


@pytest.mark.usefixtures("bought")
def test_the_caps_come_from_run_json_not_the_budget_the_agent_can_write(
    order: BoughtOrder, client: TestClient
) -> None:
    run, agent = _run(order, client, "generate")
    caps = RunCaps(max_generations=1, max_spend=0.5, max_versions=1, allowed_models=[MODEL])
    save_run(order.workspace, run.model_copy(update={"caps": caps}))
    lifted = {"max_versions": 99, "allowed_models": [MODEL, "gpt-image-2"]}
    budget = run_dir(order.workspace, run.id) / "budget.json"
    budget.write_text(json.dumps(lifted), encoding="utf-8")
    agent.add(key_design(size=(928, 1152)), warning="The markings are approximate.")

    agent.add(key_design(), 409)
    agent.add(key_design(), 422, model="gpt-image-2")

    [version] = order.part.versions
    assert version.warning == f"The markings are approximate. {SMALL}"


@pytest.mark.usefixtures("bought")
def test_a_run_that_stopped_to_ask_takes_versions_and_records_that_it_resumed(
    order: BoughtOrder, client: TestClient
) -> None:
    """The seller answered in the run's T3 thread; the agent carries on through the app."""
    run, agent = _run(order, client, "generate", "asking")

    agent.add(key_design())
    agent.log("Retried")

    resumed = load_run(order.workspace, run.id)
    assert (resumed.versions, resumed.resumed_at is not None) == (["v1"], True)
    notes = [note for note in order.payloads("app") if "note" in note]
    assert notes == [{"run": run.id, "note": "The design run resumed in its T3 thread."}]


@pytest.mark.usefixtures("bought")
def test_context_gives_the_run_its_order_listing_budget_paths_messages_and_log(
    order: BoughtOrder, client: TestClient
) -> None:
    """The style reference upload saves ``./style-reference.png``, relative to the listing
    folder; the buyer's messages come checkout note first."""
    workspace = order.workspace
    reference = workspace.listing_dir(LISTING) / "style-reference.png"
    reference.write_bytes(key_design())
    custom_shop(workspace.root, style_reference="./style-reference.png")
    later = datetime(2026, 12, 2, 13, 0, tzinfo=UTC)
    note = {"text": "Keep the glasses", "at_checkout": True, "at": NOW}
    ConversationStore(workspace).append(
        RECEIPT,
        Message(message_id="1", sender="buyer", text="Any news?", at=later, recorded_at=later),
        Message(message_id="s1", sender="seller", text="Soon!", at=later, recorded_at=later),
        Message(message_id=CHECKOUT_NOTE, sender="buyer", recorded_at=later, **note),
    )
    run, agent = _run(order, client)
    agent.log("Cropped to her head.")

    body = agent.get("/context")

    assert [line["text"] for line in body["run"]["log"]] == ["Cropped to her head."]
    assert [(m["id"], m["text"], m["at_checkout"]) for m in body["buyer_messages"]] == [
        (CHECKOUT_NOTE, "Keep the glasses", True),
        ("1", "Any news?", False),
    ]
    assert (body["run"]["id"], body["run"]["job"]) == (run.id, "photo-check")
    assert body["run"]["notes"] == "Crop to Bella"
    assert body["order"]["receipt"] == RECEIPT
    assert body["order"]["answers"] == {"photo": "photo/1.jpg"}
    assert body["custom"]["brief"] == "A woodcut of the {subject}."
    assert body["brief"].startswith("Use the custom-order-design skill.")
    assert (body["allowed_models"], body["budget"]["max_versions"]) == ([MODEL], 8)
    assert body["paths"] == {
        "order": str(order.folder),
        "photo": str(order.folder / "photo"),
        "versions": str(order.folder / "versions"),
        "run": str(order.folder / "runs" / run.id),
        "ledger": str(order.folder / "runs" / run.id / "ledger.jsonl"),
        "style_reference": str(reference),
    }


@pytest.mark.usefixtures("bought")
def test_check_answers_the_problems_the_app_sees(order: BoughtOrder, client: TestClient) -> None:
    _, agent = _run(order, client)

    assert agent.upload("/check", key_design(), 200) == {"problems": []}
    assert agent.upload("/check", key_design(size=(928, 1152)), 200) == {"problems": [SMALL]}
    agent.upload("/check", b"not a png", 422)


@pytest.mark.usefixtures("bought")
def test_print_file_saves_the_supplied_file_with_its_problems(
    order: BoughtOrder, client: TestClient
) -> None:
    """A print file is made for the order's newest version."""
    _, agent = _run(order, client, "generate")
    order.change(versions=[Version(id="v1", model=MODEL, made_at=NOW)])

    answer = agent.upload("/print-file", key_design())

    supplied = order.folder / "print" / "supplied.png"
    assert answer["path"] == str(supplied)
    assert supplied.read_bytes() == key_design()
    assert json.loads((supplied.parent / "supplied.json").read_bytes()) == {"version": "v1"}
    assert answer["problems"] == [
        "The print file has no transparent background: supply a PNG with the artwork cut out."
    ]


@pytest.mark.usefixtures("bought")
def test_photo_crop_saves_the_crop_and_the_sentence_for_the_run_to_end_on(
    order: BoughtOrder, client: TestClient
) -> None:
    run, agent = _run(order, client)
    problem = "Her face is in shadow; a photo in daylight would help."

    answer = agent.upload("/photo-crop", key_design(), problem=problem)

    crop = order.folder / "photo" / "crop.png"
    assert (answer["crop"], crop.read_bytes()) == (str(crop), key_design())
    assert load_run(order.workspace, run.id).photo_problem == problem


@pytest.mark.usefixtures("bought")
def test_no_write_but_a_run_s_first_version_changes_status(
    order: BoughtOrder, client: TestClient
) -> None:
    run, agent = _run(order, client, "generate")
    save_run(order.workspace, run.model_copy(update={"versions": ["v0"]}))
    check = order_run(order.workspace, RECEIPT, job="photo-check", at=NOW, state="running")
    before = order.status, order.payloads("status")

    agent.get("/context")
    agent.upload("/check", key_design(), 200)
    agent.add(key_design())
    agent.log("Done")
    agent.upload("/print-file", key_design())
    agent.upload(f"/api/design-runs/{check.id}/photo-crop", key_design(), problem="Too dark")

    assert (order.status, order.payloads("status")) == before


@pytest.mark.usefixtures("bought")
def test_a_refused_write_changes_nothing(order: BoughtOrder, client: TestClient) -> None:
    """``written_at`` notes that the agent wrote at all, refused or not."""
    run, agent = _run(order, client)

    def stored() -> tuple[object, ...]:
        record = load_run(order.workspace, run.id).model_dump(exclude={"written_at"})
        return record, order.store.require(RECEIPT)

    before = stored()

    agent.post("/finish", {}, 422)
    assert stored() == before
    refused = agent.post("/generate", {"notes": ""}, 409)
    assert "only a seller session" in refused["detail"]
    assert stored() == before


# --------------------------------------------------------------------- seller sessions


def _session(order: BoughtOrder, client: TestClient) -> Agent:
    run = open_session(order.workspace, str(RECEIPT))
    return Agent(client, f"/api/design-runs/{run.id}")


def _queued(order: BoughtOrder, run: str) -> tuple[str, str, str]:
    record = load_run(order.workspace, run)
    return record.job, record.state, record.notes


@pytest.mark.usefixtures("bought")
def test_session_opens_a_seller_session_and_answers_its_run(
    order: BoughtOrder, client: TestClient
) -> None:
    api = Api(client, "/api/design-runs/sessions")

    run = api.post("", {"owner": str(RECEIPT)}, 201)["run"]

    assert _queued(order, run)[:2] == ("session", "interactive")
    assert api.post("", {"owner": str(RECEIPT)}, 201) == {"run": run}
    api.post("", {"owner": "999"}, 404)


@pytest.fixture
def needs_photo(order: BoughtOrder, bought: None) -> None:
    request_run(order.workspace, RECEIPT, job="photo-check", at=NOW)
    problem = "The glasses hide the eyes."
    transitions.photo_checked(order.store, RECEIPT, problem=problem, at=NOW)


@pytest.mark.usefixtures("needs_photo")
def test_a_seller_session_rewrites_the_photo_request_then_generates_past_it(
    order: BoughtOrder, client: TestClient
) -> None:
    session = _session(order, client)

    session.ask("POST", "/photo-crop", 201, data={"problem": "Please send a side view."})
    assert (order.status, order.part.photo_problem) == ("needs_photo", "Please send a side view.")

    notes = "The buyer wants the glasses."
    queued = session.post("/generate", {"notes": notes}, 201)
    assert _queued(order, queued["run"]) == ("generate", "queued", notes)
    assert order.status == "generating"


@pytest.mark.usefixtures("needs_photo")
def test_a_seller_session_saves_the_crop_of_an_order_that_needs_a_photo(
    order: BoughtOrder, client: TestClient
) -> None:
    """The seller overrules the photo check: the session's crop accepts the photo and the
    design starts, as a passing check would have started it."""
    _session(order, client).upload("/photo-crop", key_design())

    assert (order.folder / "photo" / "crop.png").read_bytes() == key_design()
    assert order.status == "generating"
    assert [r.state for r in order.runs if r.job == "generate"] == ["queued"]


@pytest.mark.usefixtures("needs_photo")
def test_a_design_the_seller_has_made_on_the_photo_overrides_the_photo_check(
    order: BoughtOrder, client: TestClient
) -> None:
    _session(order, client).add(key_design(), verdict="Kept the glasses")

    part = order.part
    assert (part.status, part.current_version) == ("awaiting_review", "v1")
    assert part.photo_problem is None


@pytest.fixture
def reviewing(order: BoughtOrder, bought: None) -> None:
    """Two candidates, the first one current."""
    request_run(order.workspace, RECEIPT, job="photo-check", at=NOW)
    transitions.photo_checked(order.store, RECEIPT, problem=None, at=NOW)
    order.change(versions=[Version(id=f"v{n}", model=MODEL, made_at=NOW) for n in (1, 2)])
    transitions.run_finished(order.store, RECEIPT, at=NOW, current="v1")


@pytest.mark.usefixtures("reviewing")
def test_a_session_picks_the_proof_only_while_one_is_being_chosen(
    order: BoughtOrder, client: TestClient
) -> None:
    session = _session(order, client)

    picked = session.post("/pick", {"version": "v2"})

    assert picked == {"status": "proof_ready", "current_version": "v2"}
    transitions.proof_sent(order.store, RECEIPT, at=NOW, settings=SETTINGS)
    _session(order, client).post("/pick", {"version": "v1"}, 409)
    assert order.part.current_version == "v2"


@pytest.mark.usefixtures("reviewing")
def test_a_session_queues_an_edit_run_on_the_current_version(
    order: BoughtOrder, client: TestClient
) -> None:
    queued = _session(order, client).post("/edit", {"notes": "Make the collar red."}, 201)

    [edit] = [r for r in order.runs if r.job == "edit"]
    assert (edit.id, edit.state) == (queued["run"], "queued")
    assert (edit.notes, order.status) == ("Make the collar red.", "generating")


@pytest.mark.usefixtures("reviewing")
def test_a_session_makes_an_extra_revision_anyway(order: BoughtOrder, client: TestClient) -> None:
    transitions.proof_sent(order.store, RECEIPT, at=NOW, settings=SETTINGS)
    order.change(revisions_used=99)
    transitions.reply_classified(
        order.store, RECEIPT, classification="changes", at=NOW, settings=SETTINGS
    )
    assert order.status == "extra_revision_requested"

    queued = _session(order, client).post("/edit", {"notes": ""}, 201)

    [edit] = [r for r in order.runs if r.job == "edit"]
    assert (edit.id, edit.state, order.status) == (queued["run"], "queued", "generating")


@pytest.mark.usefixtures("reviewing")
def test_a_session_reads_a_buyer_message_again(order: BoughtOrder, client: TestClient) -> None:
    transitions.proof_sent(order.store, RECEIPT, at=NOW, settings=SETTINGS)
    said = CapturedMessage(id="1302", sender="buyer", text="Love it!")
    reports.record_captured(order.workspace, RECEIPT, [said], at=NOW)

    reading = {"message": "1302", "classification": "approval"}
    _session(order, client).post("/reclassify", reading)

    assert order.status == "approved"


def test_a_session_fixes_the_print_file_of_an_approved_order_blocked_on_it(
    order: BoughtOrder, client: TestClient
) -> None:
    blocked_on_its_print_file(order.store, RECEIPT, at=NOW)
    session = _session(order, client)

    session.add(key_design(), 409)
    session.upload("/print-file", print_png())

    assert order.status == "finishing"


def test_no_session_opens_on_an_approved_order_with_nothing_to_fix(
    order: BoughtOrder, client: TestClient
) -> None:
    approved_order(order.store, RECEIPT, print_key_design())

    Api(client).post("/api/design-runs/sessions", {"owner": str(RECEIPT)}, 409)
