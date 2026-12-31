"""Design runs (technical design, *Threads and turns*; ADR-0065; plan PR 8): the queue that
sends the custom-order-design skill's jobs as turns into each order's one T3 Code thread,
driven through a scripted ``t3`` and an agent that ends each turn with ``design finish``
(P4, P7)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from etsy_listings.core.application.orders.agent_api import (
    AgentVersion,
    add_version,
    context,
    finish,
    log,
    open_session,
    photo_crop,
    print_file,
    request_generate,
)
from etsy_listings.core.application.orders.design_runs import (
    STILL_OPEN,
    DesignRuns,
    TurnEnd,
    finish_resumed,
    request_run,
)
from etsy_listings.core.application.orders.t3_project import (
    SERVER_VAR,
    own_checkout,
    run_host_words,
)
from etsy_listings.core.config.custom_designs import CustomDesignsSettings
from etsy_listings.core.errors import ConflictError, MissingError, RefusedError
from etsy_listings.core.orders import transitions
from etsy_listings.core.orders.runs import (
    AgentThread,
    Owner,
    RunJob,
    RunLogLine,
    RunRecord,
    RunState,
    load_run,
    order_runs,
    run_dir,
    save_run,
)
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.custom_order import MODEL, RECEIPT, BoughtOrder, custom_designs, custom_shop
from tests.support.orders import assert_regular_order_untouched, order_run, seed_regular_order
from tests.support.print_files import FakeUpscaler
from tests.support.t3 import (
    LINK,
    THREAD,
    DesignAgent,
    JobAnswer,
    Turn,
    assert_order_group,
    crops_the_photo,
    design_queue,
    key_design,
    name_t3_project,
    run_until_idle,
    saves_a_version,
    t3_refused,
    turn_asking,
    turn_busy,
    turn_finished,
    turn_idle,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
SETTINGS = CustomDesignsSettings()


@dataclass
class Desk:
    """The order's queue and its agent. ``clock`` is the monotonic one a run's deadline and
    idle grace read, ``wall`` the time of day; a test moves them on."""

    workspace: Workspace
    clock: float = 1000.0
    wall: datetime = NOW
    queues: list[DesignRuns] = field(default_factory=list)

    @property
    def order(self) -> BoughtOrder:
        return BoughtOrder(self.workspace)

    def queue(
        self, jobs: Mapping[str, JobAnswer] | None = None, *, idle_grace: float = 0.0
    ) -> tuple[DesignRuns, DesignAgent]:
        """The queue, waited for at the test's end. The photo check passes and generate saves
        one version, unless ``jobs`` says otherwise."""
        passing = {
            "photo-check": crops_the_photo(self.workspace),
            "generate": saves_a_version(self.workspace),
        }
        agent = DesignAgent(self.workspace, {**passing, **(jobs or {})}, clock=lambda: self.wall)
        queue = design_queue(
            agent, idle_grace=idle_grace, clock=lambda: self.wall, monotonic=lambda: self.clock
        )
        self.queues.append(queue)
        return queue, agent

    def check_photo(self, receipt: int = RECEIPT, notes: str = "") -> RunRecord:
        return request_run(self.workspace, receipt, job="photo-check", at=NOW, notes=notes)

    def checked(self, jobs: Mapping[str, JobAnswer] | None = None) -> DesignRuns:
        """The photo check asked for, and the queue run until it has nothing left to send."""
        queue, _ = self.queue(jobs)
        self.check_photo()
        run_until_idle(queue)
        return queue

    def states(self, receipt: int = RECEIPT) -> list[RunState]:
        return [run.state for run in order_runs(self.workspace, receipt)]


@pytest.fixture
def desk(workspace_root: Path) -> Iterator[Desk]:
    name_t3_project(workspace_root)
    desk = Desk(custom_shop(workspace_root))
    desk.order.bought(NOW)
    yield desk
    for queue in desk.queues:
        assert queue.wait(timeout=60)


def _asks(_run: str) -> Turn:
    return turn_asking()


def _busy(_run: str) -> Turn:
    return turn_busy()


def _add_version(workspace: Workspace, run: str, verdict: str, model: str = MODEL) -> None:
    add_version(workspace, run, key_design(), AgentVersion(model, verdict), FakeUpscaler())


def test_a_photo_check_then_a_generate_move_the_order_to_pick_a_proof(desk: Desk) -> None:
    """The order page's **Open agent session** shows while each run works; the first version
    moves the order on while its run carries on."""
    order, workspace = desk.order, desk.workspace
    checking: list[RunRecord] = []
    at_first_version: list[str] = []
    crop = crops_the_photo(workspace)

    def check(run: str) -> Turn:
        checking.append(load_run(workspace, run))
        return crop(run)

    def generate(run: str) -> Turn:
        _add_version(workspace, run, "First")
        at_first_version.append(order.status)
        _add_version(workspace, run, "Second")
        return turn_finished({"summary": "Two versions; the markings match.", "spend": 0.12})

    queue, agent = desk.queue({"photo-check": check, "generate": generate})
    asked = desk.check_photo()

    run_until_idle(queue)

    part = order.part
    assert at_first_version == ["awaiting_review"]
    assert (part.status, part.current_version) == ("awaiting_review", "v1")
    assert [(v.id, v.model, v.verdict, v.warning) for v in part.versions] == [
        ("v1", MODEL, "First", None),
        ("v2", MODEL, "Second", None),
    ]
    checked, generated = order.payloads("agent_run")
    assert [(e["job"], e["outcome"], e["thread"]) for e in (checked, generated)] == [
        ("photo-check", "completed", THREAD),
        ("generate", "completed", THREAD),
    ]
    assert (generated["versions"], generated["spend"]) == (["v1", "v2"], 0.12)
    assert generated["summary"] == "Two versions; the markings match."
    assert desk.states() == ["finished", "finished"]

    assert agent.sent == [("start", THREAD), ("send", THREAD)], "one thread, the first starts it"
    assert agent.titles == [f"Custom order {RECEIPT}"]
    thread = Owner(workspace, RECEIPT).thread()
    assert thread is not None
    assert (thread.thread_id, thread.link, thread.started_at) == (THREAD, LINK, NOW)
    assert [(r.thread_id, r.link) for r in order.runs] == [(THREAD, LINK)] * 2
    [seen] = checking
    assert (seen.state, seen.thread_id, seen.link) == ("running", THREAD, LINK)
    said = [e for e in order.store.events(RECEIPT) if e.payload.get("run") == asked.id]
    assert [(e.kind, e.payload.get("what")) for e in said if e.kind != "status"] == [
        ("changed", "run"),
        ("agent_run", None),
    ]


def test_an_edit_run_makes_the_version_it_saved_current(desk: Desk) -> None:
    order, store = desk.order, desk.order.store
    queue = desk.checked({"edit": saves_a_version(desk.workspace)})
    transitions.proof_sent(store, RECEIPT, at=NOW, settings=SETTINGS)
    transitions.reply_classified(
        store, RECEIPT, classification="changes", at=NOW, settings=SETTINGS
    )

    request_run(desk.workspace, RECEIPT, job="edit", at=NOW, notes="Greener eyes")
    run_until_idle(queue)

    assert (order.status, order.part.current_version) == ("awaiting_review", "v2")
    assert [version.id for version in order.part.versions] == ["v1", "v2"]


def test_t3_not_running_blocks_the_order_and_blocked_retry_runs_it_once_t3_is_up(
    desk: Desk,
) -> None:
    queue, agent = desk.queue()
    agent.refuse = t3_refused()
    desk.check_photo()

    run_until_idle(queue)

    reason = desk.order.part.blocked_reason
    assert (desk.order.status, reason and reason.cause) == ("blocked", "t3_not_running")

    agent.refuse = None
    queue.retry_blocked()
    run_until_idle(queue)

    assert desk.order.status == "awaiting_review"
    assert desk.states() == ["finished", "finished"]


def test_a_classify_run_left_from_before_is_never_sent(desk: Desk) -> None:
    """Reading turns read buyer replies now (ADR-0070): the reading job takes such a run over."""
    queue, agent = desk.queue()
    desk.check_photo()
    run_until_idle(queue)
    transitions.proof_sent(desk.order.store, RECEIPT, at=NOW, settings=SETTINGS)
    sent = len(agent.sent)
    notes = {"notes": "Approved!", "messages": ["1"]}
    left = order_run(desk.workspace, RECEIPT, job="classify", at=NOW, **notes)

    run_until_idle(queue)
    queue.retry_blocked()
    run_until_idle(queue)

    assert len(agent.sent) == sent
    assert load_run(desk.workspace, left.id).state == "queued"
    assert desk.order.status == "proof_sent"


def test_a_turn_that_goes_idle_without_finish_keeps_its_run_open_and_says_so(desk: Desk) -> None:
    """An agent ends its turn while a render runs and carries on when it is done: an idle
    thread isn't the end of the run, and the later ``design finish`` still lands."""
    queue, _ = desk.queue({"photo-check": lambda _run: turn_idle()}, idle_grace=5.0)
    record = desk.check_photo()

    def said() -> list[str]:
        return [line.text for line in load_run(desk.workspace, record.id).log]

    queue.tick()
    _until_sent(desk.order)
    for _ in range(300):  # a second at a time, so the watch sees the idle spell start
        if said():
            break
        desk.clock += 1
        threading.Event().wait(0.02)
    assert said() == [STILL_OPEN]
    assert not queue.wait(timeout=0.3)
    assert desk.states() == ["running"]

    photo_crop(desk.workspace, record.id, key_design(), None)
    finish(desk.workspace, record.id, TurnEnd(summary="One dog, sharp, cropped to her head."))
    assert queue.wait(timeout=10)
    assert load_run(desk.workspace, record.id).state == "finished"
    assert said() == [STILL_OPEN]


def _until_sent(order: BoughtOrder) -> None:
    """Until the queue has sent the order's run: its watch's clock starts then."""
    for _ in range(500):
        if all(run.sent_at for run in order.runs):
            return
        threading.Event().wait(0.01)
    raise AssertionError("the run was never sent")


def test_a_stuck_run_is_stopped_at_its_timeout(desk: Desk) -> None:
    custom_designs(desk.workspace.root, design_runs={"timeout_minutes": 20})
    polled = threading.Event()

    def busy_turn(_run: str) -> Turn:
        polled.set()
        return turn_busy()

    queue, _ = desk.queue({"photo-check": busy_turn})
    desk.check_photo()

    queue.tick()
    assert polled.wait(timeout=10)
    desk.clock += 19 * 60
    assert not queue.wait(timeout=0.3)
    desk.clock += 60
    assert queue.wait(timeout=10)

    reason = desk.order.part.blocked_reason
    assert reason is not None
    assert reason.cause == "run_failed"
    assert "20 minutes" in reason.detail
    assert desk.states() == ["timed_out"]


def _another_order(desk: Desk, receipt: int) -> None:
    BoughtOrder(desk.workspace, receipt).bought(NOW)
    desk.check_photo(receipt)


def test_no_more_than_max_concurrent_runs_run_at_once(desk: Desk) -> None:
    custom_designs(desk.workspace.root, design_runs={"max_concurrent": 2})
    receipts = (RECEIPT, RECEIPT + 1, RECEIPT + 2)
    for receipt in receipts[1:]:
        _another_order(desk, receipt)
    desk.check_photo()
    queue, _ = desk.queue({"photo-check": _busy})

    queue.tick()
    queue.tick()
    states = sorted(state for receipt in receipts for state in desk.states(receipt))

    assert states == ["queued", "running", "running"]
    for receipt in receipts:
        transitions.cancelled(desk.order.store, receipt, at=NOW)
    queue.tick()


def test_a_cancelled_order_drops_its_queued_run_and_stops_watching_its_running_one(
    desk: Desk,
) -> None:
    custom_designs(desk.workspace.root, design_runs={"max_concurrent": 1})
    queue, _ = desk.queue({"photo-check": _busy})
    desk.check_photo()
    _another_order(desk, RECEIPT + 1)
    queue.tick()

    for receipt in (RECEIPT, RECEIPT + 1):
        transitions.cancelled(desk.order.store, receipt, at=NOW)
    queue.tick()
    assert queue.wait(timeout=10)

    assert desk.states() + desk.states(RECEIPT + 1) == ["cancelled", "cancelled"]
    assert desk.order.status == "cancelled"


# ------------------------------------------------------------------- after a restart


def test_a_restart_watches_a_sent_run_again_rather_than_sending_it_twice(desk: Desk) -> None:
    workspace, record = desk.workspace, desk.check_photo()
    sent = {"state": "running", "started_at": NOW, "sent_at": NOW, "thread_id": THREAD}
    save_run(workspace, record.model_copy(update=sent))
    Owner.of(workspace, record.id).save_thread(AgentThread(thread_id=THREAD))
    queue, agent = desk.queue(idle_grace=3600)

    queue.tick()
    assert not queue.wait(timeout=0.2)
    photo_crop(workspace, record.id, key_design(), None)
    finish(workspace, record.id, TurnEnd(summary="One dog."))
    run_until_idle(queue)

    assert agent.sent == [("send", THREAD)], "the generate run, not the photo check again"
    assert load_run(workspace, record.id).state == "finished"
    assert desk.order.status == "awaiting_review"


def test_a_restart_sends_a_run_whose_turn_was_never_sent(desk: Desk) -> None:
    record = desk.check_photo()
    save_run(desk.workspace, record.model_copy(update={"state": "running", "started_at": NOW}))
    queue, _ = desk.queue()

    run_until_idle(queue)

    first = desk.order.runs[0]
    assert (first.id, first.state) == (record.id, "finished")
    assert desk.order.status == "awaiting_review"


def test_a_restart_skips_the_runs_of_a_cancelled_order(desk: Desk) -> None:
    desk.check_photo()
    transitions.cancelled(desk.order.store, RECEIPT, at=NOW)
    queue, agent = desk.queue()

    run_until_idle(queue)

    assert (desk.states(), agent.sent) == (["cancelled"], [])


def test_a_run_whose_watch_raises_ends_failed_instead_of_starting_again(desk: Desk) -> None:
    calls: list[str] = []

    def crashes(run: str) -> Turn:
        calls.append(run)
        raise RuntimeError("brief.txt vanished")

    queue = desk.checked({"photo-check": crashes})
    queue.tick()
    run_until_idle(queue)

    assert (desk.states(), len(calls)) == (["failed"], 1)
    assert desk.order.status == "blocked"


# --------------------------------------------------------------- how the agent ends it


def test_the_seller_s_answer_continues_the_run_that_stopped_to_ask(desk: Desk) -> None:
    question = "Which of the two dogs is Maple?"
    queue = desk.checked({"photo-check": lambda _run: turn_asking(question)})

    assert (desk.order.status, desk.states()) == ("photo_check", ["asking"])
    [stopped] = desk.order.payloads("agent_run")
    assert (stopped["outcome"], stopped["thread"], stopped["link"]) == ("asking", THREAD, LINK)
    assert stopped["summary"] == question

    # The seller answers in the thread; the agent carries on in the same run.
    [record] = desk.order.runs
    photo_crop(desk.workspace, record.id, key_design(), None)
    finish(desk.workspace, record.id, TurnEnd(summary="Cropped to the left dog, as asked."))
    run_until_idle(queue)

    first = load_run(desk.workspace, record.id)
    assert (first.state, first.resumed_at is not None) == ("finished", True)
    outcomes = [e["outcome"] for e in desk.order.payloads("agent_run")]
    assert outcomes[:2] == ["asking", "completed"]
    assert desk.order.status == "awaiting_review"


def test_a_question_unanswered_for_four_hours_stops_the_run_and_blocks_the_order(
    desk: Desk,
) -> None:
    queue = desk.checked({"photo-check": _asks})

    desk.wall = NOW + timedelta(hours=3, minutes=59)
    queue.tick()
    assert desk.states() == ["asking"]

    desk.wall = NOW + timedelta(hours=4)
    queue.tick()

    [record] = desk.order.runs
    assert (record.state, record.thread_id) == ("timed_out", THREAD)
    reason = desk.order.part.blocked_reason
    assert desk.order.status == "blocked"
    assert reason is not None
    stopped = "Stopped: the design agent's question went unanswered for 4 hours"
    assert (reason.cause, reason.resume, reason.detail) == ("run_failed", "photo_check", stopped)
    assert desk.order.payloads("agent_run")[-1]["error"] == stopped


def test_a_question_the_seller_answered_is_not_stopped(desk: Desk) -> None:
    queue = desk.checked({"photo-check": _asks})
    [record] = desk.order.runs
    answered = NOW + timedelta(hours=1)
    log(desk.workspace, record.id, "Thanks, cropping to the left dog.", at=answered)

    desk.wall = NOW + timedelta(hours=5)
    queue.tick()

    assert (desk.order.status, desk.states()) == ("photo_check", ["asking"])


def test_finish_is_refused_for_an_ended_run_and_without_a_summary(desk: Desk) -> None:
    workspace, record = desk.workspace, desk.check_photo()
    save_run(workspace, record.model_copy(update={"state": "running"}))

    with pytest.raises(RefusedError):
        finish(workspace, record.id, TurnEnd(summary=" "))
    finish(workspace, record.id, TurnEnd(summary="Too dark.", photo_problem="Too dark."))
    with pytest.raises(ConflictError, match="design run"):
        finish(workspace, record.id, TurnEnd(summary="Again."))


@pytest.mark.parametrize(
    ("job", "resume", "says"),
    [
        ("photo-check", "photo_check", "saved no crop"),
        ("generate", "generating", "ended without saving a version"),
    ],
)
def test_a_turn_that_finished_without_its_files_blocks_the_order(
    desk: Desk, job: RunJob, resume: str, says: str
) -> None:
    """Left in its step, the order would get another paid run at every tick."""
    desk.checked({job: lambda _run: turn_finished({"summary": "Done."})})

    reason = desk.order.part.blocked_reason
    assert desk.order.status == "blocked"
    assert reason is not None
    assert (reason.cause, reason.resume) == ("run_failed", resume)
    assert says in reason.detail


def test_a_photo_check_ends_on_the_sentence_photo_crop_saved_with_its_log_lines(
    desk: Desk,
) -> None:
    """A check that fails the photo needs no crop."""
    sentence = "Two dogs are in the photo; which one should the design show?"

    def unclear(run: str) -> Turn:
        log(desk.workspace, run, "Two subjects found.")
        photo_crop(desk.workspace, run, None, sentence)
        return turn_finished({"summary": "Two subjects."})

    desk.checked({"photo-check": unclear})

    assert (desk.order.status, desk.order.part.photo_problem) == ("needs_photo", sentence)
    assert desk.order.payloads("agent_run")[0]["log"] == ["Two subjects found."]


# ------------------------------------------------------------- what the queue sends


def test_the_queue_rewrites_a_run_only_under_its_order_s_lock(desk: Desk) -> None:
    """``add-version`` and ``log`` write ``run.json`` under the order's lock; a queue that read
    the run before taking the lock would write back a copy without what they added."""
    workspace = desk.workspace
    queue, _ = desk.queue({"photo-check": _asks})
    record = desk.check_photo()
    tick = threading.Thread(target=queue.tick)
    line = RunLogLine(at=NOW, text="Written while the queue waited.")

    with desk.order.store.lock(RECEIPT):
        tick.start()
        tick.join(0.5)
        save_run(workspace, load_run(workspace, record.id).model_copy(update={"log": [line]}))
    tick.join(10)

    saved = load_run(workspace, record.id)
    assert saved.state != "queued"
    assert saved.log == [line]


def test_each_turn_sends_its_brief_with_this_server_s_checkout(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SERVER_VAR, "http://127.0.0.1:8123")
    queue, agent = desk.queue({"generate": _asks})
    record = desk.check_photo(notes="Crop to Bella")

    run_until_idle(queue)

    folder = desk.order.folder / "runs" / record.id
    brief = (folder / "brief.txt").read_text(encoding="utf-8")
    first, sent = agent.briefs
    assert first.partition("\n\n")[2] == brief + run_host_words()
    for thread_brief in (first, sent):
        assert_order_group(thread_brief)
        assert f"REPO: `{own_checkout()}`" in thread_brief
        assert "`--server http://127.0.0.1:8123`" in thread_brief
    assert f"Run: {record.id}" in brief
    assert f"`naturally-inked-workbench design finish {record.id}`" in brief
    assert "\n> Crop to Bella\n" in brief
    budget = yaml.safe_load((folder / "budget.json").read_text(encoding="utf-8"))
    assert budget == {
        "max_generations": 8,
        "max_spend": 0.6,
        "max_versions": 8,
        "allowed_models": [MODEL],
        "model_costs": {MODEL: 0.03},
        "providers": ["kittl", "kie"],
        "kittl_reserve_per_day": 10,
    }


def test_without_a_named_t3_project_the_thread_starts_in_the_workspace_s(desk: Desk) -> None:
    """``t3`` takes a path inside a project, so the workspace root names its project."""
    root = desk.workspace.root
    custom_designs(root, design_runs={"t3_project": None})
    queue, agent = desk.queue({"photo-check": _asks})
    desk.check_photo()

    run_until_idle(queue)

    [start] = agent.starts
    assert start[start.index("start") + 1] == str(root)


def test_a_regular_order_beside_a_custom_one_is_never_tended(desk: Desk) -> None:
    before = seed_regular_order(desk.workspace, at=NOW)

    desk.checked().retry_blocked()

    assert desk.order.payloads("agent_run")
    assert_regular_order_untouched(desk.workspace, before)


# --------------------------------------------------------------- what the agent may write

Write = Callable[[Workspace, str], object]


def _agent_run(desk: Desk, job: RunJob, state: RunState) -> RunRecord:
    """A run as the queue leaves it once its T3 thread has started."""
    record = desk.check_photo(notes="Crop to Bella")
    if job != "photo-check":
        transitions.photo_checked(desk.order.store, RECEIPT, problem=None, at=NOW)
        record = order_run(desk.workspace, RECEIPT, job=job, notes="", at=NOW)
        (run_dir(desk.workspace, record.id) / "brief.txt").write_bytes(b"Use the skill.")
    save_run(desk.workspace, record.model_copy(update={"state": state, "started_at": NOW}))
    return load_run(desk.workspace, record.id)


def _version(workspace: Workspace, run: str) -> None:
    _add_version(workspace, run, "Likeness ok")


def _other_model(workspace: Workspace, run: str) -> None:
    _add_version(workspace, run, "Likeness ok", model="gpt-image-2")


def _finish(receipt: int) -> Write:
    return lambda w, run: finish_resumed(w, receipt, run, at=NOW)


def _settled_photo_check(w: Workspace, _run: str) -> object:
    return photo_crop(w, open_session(w, str(RECEIPT)).id, key_design(), None)


REFUSED: dict[str, tuple[RunJob, RunState, Write, type[Exception], str]] = {
    "a model not allowed": ("generate", "running", _other_model, RefusedError, "gpt-image-2"),
    "a version after the run ended": (
        "photo-check",
        "finished",
        _version,
        ConflictError,
        "only while it runs",
    ),
    "a version from a photo check": (
        "photo-check",
        "running",
        _version,
        ConflictError,
        "it makes no designs",
    ),
    # Left from before reading turns: the buyer's words must never reach the order.
    "a version from a classify run": (
        "classify",
        "running",
        _version,
        ConflictError,
        "is a classify run: it makes no designs",
    ),
    "a print file from a photo check": (
        "photo-check",
        "running",
        lambda w, run: print_file(w, run, key_design()),
        ConflictError,
        "is a photo-check run: it makes no designs",
    ),
    "a log line after it ended": (
        "photo-check",
        "finished",
        lambda w, run: log(w, run, "x"),
        ConflictError,
        "a run takes writes only while it runs",
    ),
    "a blank log line": (
        "photo-check",
        "running",
        lambda w, run: log(w, run, "   "),
        RefusedError,
        "a log line needs some text",
    ),
    "a photo crop off a photo check": (
        "generate",
        "running",
        lambda w, run: photo_crop(w, run, None, "x"),
        ConflictError,
        "is a generate run, not a photo check",
    ),
    "a generate off a seller session": (
        "photo-check",
        "running",
        lambda w, run: request_generate(w, run, ""),
        ConflictError,
        "only a seller session",
    ),
    "a session's photo check once the photo is settled": (
        "generate",
        "running",
        _settled_photo_check,
        ConflictError,
        "not waiting for a photo",
    ),
    "finish, not resumed": (
        "generate",
        "asking",
        _finish(RECEIPT),
        ConflictError,
        "hasn't resumed",
    ),
    "finish, running": (
        "generate",
        "running",
        _finish(RECEIPT),
        ConflictError,
        "not stopped to ask",
    ),
    "finish, another order's run": (
        "generate",
        "asking",
        _finish(RECEIPT + 1),
        MissingError,
        "no design run",
    ),
    "the context of an unknown run": (
        "photo-check",
        "running",
        lambda w, _: context(w, f"{RECEIPT}-9"),
        MissingError,
        "no design run",
    ),
    "the context of no run": (
        "photo-check",
        "running",
        lambda w, _: context(w, "not-a-run"),
        MissingError,
        "no design run",
    ),
}


@pytest.mark.parametrize("case", REFUSED)
def test_a_refused_agent_write_changes_nothing(desk: Desk, case: str) -> None:
    job, state, write, refusal, says = REFUSED[case]
    run = _agent_run(desk, job, state)

    def stored() -> tuple[Any, ...]:
        record = load_run(desk.workspace, run.id).model_dump(exclude={"written_at"})
        return record, desk.order.store.require(RECEIPT)

    before = stored()

    with pytest.raises(refusal, match=says):
        write(desk.workspace, run.id)

    assert stored() == before


def test_finishing_a_resumed_run_needs_a_version_it_saved(desk: Desk) -> None:
    run = _agent_run(desk, "generate", "asking")
    save_run(desk.workspace, run.model_copy(update={"resumed_at": NOW}))

    with pytest.raises(ConflictError, match="has added no versions yet"):
        finish_resumed(desk.workspace, RECEIPT, run.id, at=NOW)
