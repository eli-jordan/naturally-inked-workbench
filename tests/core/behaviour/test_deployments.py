"""``core/application/deploy/deployments.py``: deployment coordination called
directly -- no FastAPI, no TestClient (module-structure plan, PR 8).

Conflicts, the exact reviewed set a workspace apply must name (ADR-0042),
FIFO execution and the deploy-to-AI handoff (ADR-0041, ADR-0050),
retention, cancellation, shutdown and replay after an event id. The HTTP
mapping of each answer stays in ``tests/server/contract/test_runs_api.py``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from itertools import groupby
from pathlib import Path
from typing import NoReturn

import pytest

from etsy_listings.core.ai.proposals import ProposalStore
from etsy_listings.core.application import shop_settings
from etsy_listings.core.application.ai.coordinator import AiCoordinator
from etsy_listings.core.application.deploy.deployments import Conflict, Deployments
from etsy_listings.core.application.deploy.run import Run
from etsy_listings.core.application.job_gate import JobGate, Ticket
from etsy_listings.core.application.refusals import ReviewedPlanRefusedError
from etsy_listings.core.batches import BatchStore
from etsy_listings.core.clients.printify.fakes import FakeCatalogClient
from etsy_listings.core.engine.change import Plan
from etsy_listings.core.engine.context import EventSink, RunContext
from etsy_listings.core.engine.events import EngineListingPlanned, EngineStageChecking
from etsy_listings.core.engine.run import plan_fingerprint
from etsy_listings.core.errors import INTERNAL_ERROR_MESSAGE
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.builders import copy_listing, edit_listing, set_copy, set_shop_id
from tests.support.pipeline import at_print_area
from tests.support.run_requests import Asked, apply, plan, run_of


def _planned(name: str, *, live: bool = False) -> Plan:
    return Plan(listing=name, is_live=live, etsy_listing_id=None, stage_plans=())


def _expect(*names: str) -> dict[str, str]:
    return {name: plan_fingerprint(_planned(name)) for name in names}


def _context(workspace: Workspace, on_event: EventSink | None = None) -> RunContext:
    """No shop configured: only ``render`` has work, which is enough to run
    every phase without a client."""
    kwargs = {"on_event": on_event} if on_event is not None else {}
    return RunContext(
        workspace=workspace,
        catalog=FakeCatalogClient([], {}, {}),
        printify=None,
        etsy=None,
        **kwargs,
    )


def _wait_until_terminal(run: Run, *, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if run.finished:
            return
        time.sleep(0.02)
    pytest.fail(f"run {run.id} never reached a terminal phase (stuck at {run.phase!r})")


@pytest.fixture
def idle(workspace: Workspace) -> Deployments:
    """Never started: runs queue and nothing executes them."""
    return Deployments(workspace, _context)


def _reviewed(deployments: Deployments, *names: str, **asked: object) -> Run:
    """A ready plan of its scope that reviewed ``names``, without executing it."""
    run = run_of(deployments, plan(*names, **{"scope": "workspace", **asked}))
    run.enter("planning")
    for name in names:
        run.record(EngineListingPlanned(name, _planned(name)))
    run.enter("planned")
    run.enter("ready")
    return run


# ------------------------------------------------------------------ lifetime


def test_construction_starts_no_thread_and_runs_wait_for_start(
    workspace: Workspace,
) -> None:
    before = {thread.name for thread in threading.enumerate()}

    deployments = Deployments(workspace, _context)
    run = run_of(deployments, plan(LISTING))
    time.sleep(0.2)

    assert {thread.name for thread in threading.enumerate()} == before
    assert run.phase == "queued"

    deployments.start()
    try:
        _wait_until_terminal(run)
    finally:
        deployments.stop()
    assert run.phase == "ready"


# ----------------------------------------------------------------- conflicts


def test_a_run_for_a_listing_already_in_flight_is_a_conflict_naming_it(
    idle: Deployments,
) -> None:
    first = run_of(idle, plan(LISTING))

    second = idle.submit(*apply(LISTING, expect=_expect(LISTING)))

    assert second == Conflict(active_run=first.id)


def test_a_workspace_run_conflicts_with_an_active_listing_run(idle: Deployments) -> None:
    first = run_of(idle, plan(LISTING))

    assert idle.submit(*plan(LISTING, scope="workspace")) == Conflict(active_run=first.id)


# -------------------------------------------------------- the reviewed set


def test_a_workspace_apply_naming_exactly_the_reviewed_set_is_queued(idle: Deployments) -> None:
    reviewed = _reviewed(idle, "a", "b")

    run = run_of(
        idle,
        apply("a", "b", scope="workspace", expect=_expect("a", "b"), reviewed_run_id=reviewed.id),
    )

    assert run.reviewed_run_id == reviewed.id
    assert run.phase == "queued"


@pytest.mark.parametrize(
    ("listings", "expect", "message"),
    [
        (
            ("a",),
            _expect("a"),
            "apply listings must exactly match the reviewed workspace plan",
        ),
        (
            ("a", "b", "c"),
            _expect("a", "b", "c"),
            "apply listings must exactly match the reviewed workspace plan",
        ),
        (("b", "a"), _expect("a", "b"), "apply listings must exactly match"),
        (
            ("a", "b"),
            {**_expect("a"), "b": "sha256:" + "0" * 64},
            "apply fingerprints must exactly match the reviewed workspace plan",
        ),
        (("a", "b"), _expect("a"), "apply fingerprints must exactly match"),
    ],
    ids=["omitted", "added", "reordered", "fingerprint", "missing-fingerprint"],
)
def test_a_workspace_apply_differing_from_the_reviewed_set_is_refused(
    idle: Deployments, listings: tuple[str, ...], expect: dict[str, str], message: str
) -> None:
    reviewed = _reviewed(idle, "a", "b")

    with pytest.raises(ReviewedPlanRefusedError, match=message):
        idle.submit(
            *apply(*listings, scope="workspace", expect=expect, reviewed_run_id=reviewed.id)
        )

    assert idle.runs(scope="workspace") == [reviewed], "a refusal queues nothing"


@pytest.mark.parametrize("planned", [False, True], ids=["apply-adds-publish", "apply-drops-it"])
def test_a_workspace_apply_makes_its_own_publish_choice(
    idle: Deployments, *, planned: bool
) -> None:
    """The seller opts in when applying: the publish step is left out of the
    fingerprint, so the review need not have planned it (spec 12)."""
    reviewed = _reviewed(idle, "a", publish=planned)

    run = run_of(
        idle,
        apply(
            "a",
            scope="workspace",
            expect=_expect("a"),
            reviewed_run_id=reviewed.id,
            publish=not planned,
        ),
    )

    assert run.publish is not planned


def test_a_listing_planned_again_after_its_previews_is_reviewed_at_its_later_fingerprint(
    idle: Deployments,
) -> None:
    run = _reviewed(idle, "a", "b")
    run.record(EngineListingPlanned("a", _planned("a", live=True)))
    replanned = {**_expect("b"), "a": plan_fingerprint(_planned("a", live=True))}

    def repeating(expect: dict[str, str]) -> Asked:
        return apply("a", "b", scope="workspace", expect=expect, reviewed_run_id=run.id)

    with pytest.raises(ReviewedPlanRefusedError, match="apply fingerprints must exactly match"):
        idle.submit(*repeating(_expect("a", "b")))
    assert run_of(idle, repeating(replanned)).reviewed_run_id == run.id


def test_a_workspace_apply_needs_a_ready_review(idle: Deployments) -> None:
    queued = run_of(idle, plan("a", scope="workspace"))

    with pytest.raises(ReviewedPlanRefusedError, match="reviewed workspace plan is not ready"):
        idle.submit(*apply(scope="workspace", reviewed_run_id=queued.id))


@pytest.mark.parametrize("source", ["missing", "listing-plan", "apply"])
def test_a_workspace_apply_needs_a_workspace_plan_as_its_review(
    idle: Deployments, source: str
) -> None:
    if source == "missing":
        reviewed_id = "missing-review"
    elif source == "listing-plan":
        reviewed_id = run_of(idle, plan("a")).id
    else:
        reviewed_id = run_of(idle, apply("a", expect=_expect("a"))).id

    with pytest.raises(ReviewedPlanRefusedError, match="reviewed_run_id is not a workspace plan"):
        idle.submit(*apply(scope="workspace", reviewed_run_id=reviewed_id))


def test_a_batch_apply_naming_exactly_its_batch_review_is_queued(idle: Deployments) -> None:
    reviewed = _reviewed(idle, "a", "b", scope="batch", batch_id="b1")

    run = run_of(
        idle,
        apply(
            "a",
            "b",
            scope="batch",
            batch_id="b1",
            expect=_expect("a", "b"),
            reviewed_run_id=reviewed.id,
        ),
    )

    assert run.scope == "batch"
    assert run.reviewed_run_id == reviewed.id
    assert idle.runs(scope="batch", batch="b1") == [run]
    assert idle.get(reviewed.id) is reviewed


def test_a_batch_apply_differing_from_its_review_is_refused(idle: Deployments) -> None:
    reviewed = _reviewed(idle, "a", "b", scope="batch", batch_id="b1")

    with pytest.raises(ReviewedPlanRefusedError, match="exactly match the reviewed batch plan"):
        idle.submit(
            *apply(
                "a", scope="batch", batch_id="b1", expect=_expect("a"), reviewed_run_id=reviewed.id
            )
        )

    assert idle.runs(scope="batch", batch="b1") == [reviewed], "a refusal queues nothing"


@pytest.mark.parametrize("source", ["other-batch", "workspace-plan"])
def test_a_batch_apply_needs_a_plan_of_its_own_batch(idle: Deployments, source: str) -> None:
    if source == "other-batch":
        reviewed = _reviewed(idle, "a", scope="batch", batch_id="b2")
    else:
        reviewed = _reviewed(idle, "a")

    with pytest.raises(ReviewedPlanRefusedError, match="reviewed_run_id is not a batch plan"):
        idle.submit(
            *apply(
                "a", scope="batch", batch_id="b1", expect=_expect("a"), reviewed_run_id=reviewed.id
            )
        )


def test_a_workspace_apply_cannot_name_a_batch_review(idle: Deployments) -> None:
    reviewed = _reviewed(idle, "a", scope="batch", batch_id="b1")

    with pytest.raises(ReviewedPlanRefusedError, match="reviewed_run_id is not a workspace plan"):
        idle.submit(
            *apply("a", scope="workspace", expect=_expect("a"), reviewed_run_id=reviewed.id)
        )


@pytest.mark.parametrize(
    ("active", "asked", "blocked"),
    [
        (plan("a", "b"), plan("b"), True),
        (plan("a"), plan("b"), False),
        (plan(scope="workspace"), plan("a"), True),
        (plan("a", "b", scope="batch", batch_id="b1"), plan("b"), True),
        (plan("a", "b", scope="batch", batch_id="b1"), plan("c"), False),
        (plan("a", scope="batch", batch_id="b1"), plan("a", scope="batch", batch_id="b2"), True),
        (plan("a"), plan("a", "b", scope="batch", batch_id="b1"), True),
        (plan("a"), plan(scope="workspace"), True),
        (plan(scope="workspace"), plan("a", scope="batch", batch_id="b1"), True),
        (plan("a", scope="batch", batch_id="b1"), plan(scope="workspace"), True),
    ],
)
def test_an_active_run_blocks_what_shares_a_listing_with_it(
    idle: Deployments, active: Asked, asked: Asked, *, blocked: bool
) -> None:
    first = run_of(idle, active)

    assert (idle.submit(*asked) == Conflict(first.id)) is blocked
    first.enter("cancelled")
    if blocked:
        assert run_of(idle, asked).phase == "queued"


# ------------------------------------------------------------------ retention


def test_a_batch_run_is_never_its_listings_current_run(idle: Deployments) -> None:
    run_of(idle, plan("a", scope="batch", batch_id="b1"))

    assert idle.runs(listing="a") == []
    assert idle.runs(scope="batch", batch="b2") == []


def test_a_finished_run_answers_for_its_listing_until_the_next_run_supersedes_it(
    idle: Deployments,
) -> None:
    first = run_of(idle, plan(LISTING))
    first.enter("cancelled")

    assert idle.runs(listing=LISTING) == [first]

    second = run_of(idle, plan(LISTING))

    assert idle.runs(listing=LISTING) == [second]
    assert idle.get(first.id) is first, "superseded, but still answers by id"


def test_the_review_stays_retained_beside_the_apply_that_names_it(idle: Deployments) -> None:
    reviewed = _reviewed(idle, "a")

    applied = run_of(
        idle, apply("a", scope="workspace", expect=_expect("a"), reviewed_run_id=reviewed.id)
    )

    assert idle.runs(scope="workspace") == [applied]
    assert idle.get(reviewed.id) is reviewed
    assert reviewed.phase == "ready"


def test_runs_with_no_filter_are_every_run_remembered(idle: Deployments) -> None:
    a = run_of(idle, plan("a"))
    b = run_of(idle, plan("b"))

    assert idle.runs() == [a, b]
    assert idle.runs(scope="listings") == [a, b]
    assert idle.runs(listing="never-touched") == []


# ------------------------------------------------------------ FIFO and handoff


def test_runs_execute_one_at_a_time_in_the_order_queued_after_yielding_ai_work(
    workspace_root: Path, workspace: Workspace
) -> None:
    """ADR-0041's single worker, and ADR-0050's precedence: each run takes
    its listings from AI work before reading them and holds them until it
    ends."""
    copy_listing(workspace_root, "second")
    ai = AiCoordinator(
        workspace,
        proposals=ProposalStore(workspace),
        batches=BatchStore(workspace),
        providers=lambda _workspace, _ai: [],
        market_client=lambda _workspace: None,
    )
    held: list[tuple[bool, bool]] = []

    def context(workspace: Workspace, on_event: EventSink | None = None) -> RunContext:
        """Called as a run is about to read its listings: which of the two
        does AI work have to leave alone right now?"""
        held.append((ai.registry.deploying(LISTING), ai.registry.deploying("second")))
        return _context(workspace, on_event)

    deployments = Deployments(workspace, context, ai=ai)
    first = run_of(deployments, apply(LISTING))
    second = run_of(deployments, plan("second"))
    deployments.start()
    try:
        _wait_until_terminal(first)
        _wait_until_terminal(second)
    finally:
        deployments.stop()

    assert held == [(True, False), (False, True)]
    assert not ai.registry.deploying(LISTING)
    assert not ai.registry.deploying("second")
    assert (first.phase, second.phase) == ("applied", "ready")


# --------------------------------------------------------------- cancellation


def test_an_apply_cannot_be_cancelled(idle: Deployments) -> None:
    run = run_of(idle, apply(LISTING))

    assert not idle.cancel(run)
    assert run.phase == "queued"


def test_a_queued_plan_is_cancelled_outright(idle: Deployments) -> None:
    run = run_of(idle, plan(LISTING))

    assert idle.cancel(run)
    assert run.phase == "cancelled"
    assert not idle.cancel(run), "a finished run cannot be cancelled again"


def test_a_planning_run_stops_before_its_next_listing(
    workspace_root: Path, workspace: Workspace
) -> None:
    """Cancelling is honoured at the engine's safe points -- here, before
    the first listing's plan starts -- not by interrupting one."""
    copy_listing(workspace_root, "second")
    planning = threading.Event()
    cancelled = threading.Event()

    def gated(ws: Workspace, on_event: EventSink | None) -> RunContext:
        planning.set()
        assert cancelled.wait(timeout=10)
        return _context(ws, on_event)

    deployments = Deployments(workspace, gated)
    run = run_of(deployments, plan(LISTING, "second"))
    deployments.start()
    try:
        assert planning.wait(timeout=10)
        assert run.phase == "planning"
        assert deployments.cancel(run)
        assert run.phase == "planning", "a running plan is asked, not forced"
        cancelled.set()
        _wait_until_terminal(run)
    finally:
        deployments.stop()

    assert run.phase == "cancelled"
    assert run.view.listings == {}


# ------------------------------------------------------------------- shutdown


def test_stop_finishes_the_work_in_flight_keeps_its_progress_and_starts_nothing_else(
    workspace_root: Path, workspace: Workspace
) -> None:
    """Shutdown (ADR-0041): the stage in progress finishes and its lockfile
    entry is kept (ADR-0037); the apply's next listing and every queued run
    never start -- a queued plan is cancelled, a queued apply fails."""
    copy_listing(workspace_root, "second")
    copy_listing(workspace_root, "third")
    copy_listing(workspace_root, "fourth")
    in_flight = threading.Event()
    stopping = threading.Event()

    def stalls_first_progress(ws: Workspace, on_event: EventSink | None) -> RunContext:
        def sink(event: object) -> None:
            if not in_flight.is_set():
                in_flight.set()
                assert stopping.wait(timeout=10)

        return _context(ws, sink)

    assert not workspace.lock_file(LISTING).exists()
    deployments = Deployments(workspace, stalls_first_progress)
    applying = run_of(deployments, apply(LISTING, "second"))
    queued_plan = run_of(deployments, plan("third"))
    queued_apply = run_of(deployments, apply("fourth"))
    deployments.start()
    assert in_flight.wait(timeout=10)

    stopper = threading.Thread(target=deployments.stop)
    stopper.start()
    deadline = time.monotonic() + 10
    while queued_plan.phase != "cancelled" and time.monotonic() < deadline:
        time.sleep(0.01)
    stopping.set()
    stopper.join(timeout=30)

    assert not stopper.is_alive()
    assert applying.finished
    assert workspace.lock_file(LISTING).exists(), "the finished stage's progress is kept"
    assert not workspace.lock_file("second").exists()
    assert "second" not in applying.view.listings
    assert queued_plan.phase == "cancelled"
    assert queued_apply.phase == "failed"
    assert (len(queued_apply.events), queued_apply.view.listings) == (2, {})


def test_stop_leaves_the_run_the_worker_has_to_end_itself(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run is still ``queued`` while AI work or a backup lets it in, and must not end twice."""
    taken, let_in = threading.Event(), threading.Event()
    gate = JobGate()
    wait_admit = gate.wait_admit

    def slow(job: str) -> Ticket | None:
        taken.set()
        assert let_in.wait(timeout=10)
        return wait_admit(job)

    monkeypatch.setattr(gate, "wait_admit", slow)
    deployments = Deployments(workspace, _context, gate=gate)
    in_hand, in_line = run_of(deployments, plan(LISTING)), run_of(deployments, plan("second"))
    deployments.start()
    assert taken.wait(timeout=10)
    stopper = threading.Thread(target=deployments.stop)
    stopper.start()
    stopper.join(0.2)

    assert (in_hand.phase, in_line.phase) == ("queued", "cancelled")
    let_in.set()
    stopper.join(timeout=10)
    assert list(in_hand.view.phase_times) == ["queued", "planning", "cancelled"]


# ------------------------------------------------------- pausing for a backup


def _waiting_for(gate: JobGate) -> tuple[threading.Thread, list[str], list[bool]]:
    """A backup's wait for quiet, on its own thread: what it named, and its
    answer once it returns."""
    named: list[str] = []
    result: list[bool] = []
    thread = threading.Thread(
        target=lambda: result.append(gate.wait_idle(waiting=named.append)), daemon=True
    )
    thread.start()
    return thread, named, result


def test_while_paused_no_run_starts_and_each_waits_for_backup_until_resume_runs_them_in_order(
    workspace_root: Path, workspace: Workspace
) -> None:
    """Workspace-backup spec, *Backup run* steps 2 and 4: a submission
    during the pause is accepted and held, and resume releases the held runs
    in the order they were submitted."""
    copy_listing(workspace_root, "second")
    runs: list[Run] = []
    seen: list[tuple[str, ...]] = []

    def context(ws: Workspace, on_event: EventSink | None = None) -> RunContext:
        """As each run starts reading: every run's phase at that moment."""
        seen.append(tuple(run.phase for run in runs))
        return _context(ws, on_event)

    gate = JobGate()
    gate.pause()
    deployments = Deployments(workspace, context, gate=gate)
    runs.append(run_of(deployments, apply(LISTING)))
    runs.append(run_of(deployments, plan("second")))
    deployments.start()
    try:
        time.sleep(0.3)
        assert seen == [], "a run started while the gate was paused"
        assert [run.phase for run in runs] == ["queued", "queued"]
        assert [deployments.waiting_for_backup(run) for run in runs] == [True, True]

        gate.resume()
        for run in runs:
            _wait_until_terminal(run)
    finally:
        gate.stop()  # first, as the lifespan does: it lets a held run go
        deployments.stop()

    assert seen == [("applying", "queued"), ("applied", "planning")]
    assert [deployments.waiting_for_backup(run) for run in runs] == [False, False]


def test_a_batch_deploy_waits_for_backup_while_paused_and_runs_on_resume(
    workspace_root: Path, workspace: Workspace
) -> None:
    """A batch's reviewed deploy (ADR-0059) is held by the same gate as a
    listing's or the workspace's: accepted, waiting for backup, and run once
    the backup resumes."""
    copy_listing(workspace_root, "second")
    started: list[str] = []

    def context(ws: Workspace, on_event: EventSink | None = None) -> RunContext:
        started.append("started")
        return _context(ws, on_event)

    gate = JobGate()
    gate.pause()
    deployments = Deployments(workspace, context, gate=gate)
    run = run_of(deployments, plan(LISTING, "second", scope="batch", batch_id="b1"))
    deployments.start()
    try:
        time.sleep(0.3)
        assert started == [], "a batch deploy started while the gate was paused"
        assert run.phase == "queued"
        assert deployments.waiting_for_backup(run)

        gate.resume()
        _wait_until_terminal(run)
    finally:
        gate.stop()  # first, as the lifespan does: it lets a held run go
        deployments.stop()

    assert started == ["started"]
    assert run.phase == "ready"
    assert not deployments.waiting_for_backup(run)


def test_a_backup_waits_for_the_run_in_flight_and_names_it(workspace: Workspace) -> None:
    planning = threading.Event()
    release = threading.Event()

    def held(ws: Workspace, on_event: EventSink | None) -> RunContext:
        planning.set()
        assert release.wait(timeout=10)
        return _context(ws, on_event)

    gate = JobGate()
    deployments = Deployments(workspace, held, gate=gate)
    run = run_of(deployments, plan(LISTING))
    deployments.start()
    try:
        assert planning.wait(timeout=10)
        gate.pause()
        waiter, named, result = _waiting_for(gate)
        waiter.join(0.2)
        assert waiter.is_alive(), "the backup did not wait for the plan in flight"

        release.set()
        waiter.join(10)
        assert result == [True]
        assert named == [f"Deploy plan for {LISTING}"]
        assert run.finished
    finally:
        gate.resume()
        deployments.stop()


def test_shutdown_during_a_pause_drops_the_held_runs(workspace: Workspace) -> None:
    """As shutdown drops queued runs today: a plan cancelled, an apply
    failed, neither started."""
    gate = JobGate()
    gate.pause()
    deployments = Deployments(workspace, _context, gate=gate)
    planned = run_of(deployments, plan(LISTING))
    applying = run_of(deployments, apply("second"))
    deployments.start()
    time.sleep(0.2)

    gate.stop()  # no backup will end the wait now, so each run ends without the deploys' own stop
    _wait_until_terminal(planned)
    _wait_until_terminal(applying)
    deployments.stop()

    assert planned.phase == "cancelled"
    assert applying.phase == "failed"
    assert (len(planned.events), planned.view.listings) == (2, {})


# --------------------------------------------------------------------- replay


def test_waiting_after_an_event_id_replays_what_followed_in_order_then_blocks(
    idle: Deployments,
) -> None:
    run = run_of(idle, plan(LISTING))
    run.enter("planning")
    for stage in ("render", "publish", "etsy_listing"):
        run.record(EngineStageChecking(LISTING, stage))
    last_seen = run.events[2].id

    replayed, done = run.wait_for_events(last_seen, timeout=0.01)

    assert [event.id for event in replayed] == [last_seen + 1, last_seen + 2]
    assert [delta.run["current_stage"] for delta in replayed] == [
        "publish",
        "etsy_listing",
    ]
    assert not done

    waited: list[list[int]] = []
    waiter = threading.Thread(
        target=lambda: waited.append(
            [e.id for e in run.wait_for_events(run.events[-1].id, timeout=10)[0]]
        )
    )
    waiter.start()
    time.sleep(0.1)
    run.enter("cancelled")
    waiter.join(timeout=10)

    assert waited == [[run.events[-1].id]]
    rest, done = run.wait_for_events(run.events[-1].id, timeout=0.01)
    assert (rest, done) == ([], True)


# ------------------------------------------------------------ what a run walks


@pytest.fixture
def started(workspace: Workspace) -> Iterator[Deployments]:
    deployments = Deployments(workspace, _context)
    deployments.start()
    yield deployments
    deployments.stop()


def _walked(run: Run) -> list[str]:
    """The stages ``run``'s page was sent, in order, without repeats."""
    stages = [delta.run["current_stage"] for delta in run.events if delta.run.get("current_stage")]
    return [stage for stage, _ in groupby(stages)]


def test_a_plan_previews_then_plans_again_over_the_previews(started: Deployments) -> None:
    """The previews are the bytes apply will upload, so the plan reviewed is made after them."""
    run = run_of(started, plan(LISTING))
    _wait_until_terminal(run)

    pipeline = ["render", "printify_product", "publish", "etsy_listing", "etsy_media"]
    assert _walked(run) == 2 * [*pipeline, "etsy_videos"]
    assert list(run.view.phase_times) == ["queued", "planning", "planned", "previewing", "ready"]
    listing = run.view.listings[LISTING]
    assert listing.fingerprint
    assert (len(listing.previews_rendered), listing.previews_waiting) == (4, ())

    again = run_of(started, plan(LISTING))
    _wait_until_terminal(again)
    assert "previewing" not in again.view.phase_times, "every preview is cached"


def test_a_workspace_run_keeps_the_order_it_was_given(
    workspace_root: Path, started: Deployments
) -> None:
    copy_listing(workspace_root, "second")
    run = run_of(started, plan("second", LISTING, scope="workspace"))
    _wait_until_terminal(run)

    assert run.view.reviewed_listing_order == ("second", LISTING)


def test_an_apply_reports_each_stage_it_runs(started: Deployments) -> None:
    run = run_of(started, apply(LISTING))
    _wait_until_terminal(run)

    assert list(run.view.phase_times) == ["queued", "applying", "applied"]
    runtime = run.view.listings[LISTING].stage_runtime
    assert {stage: each.kind for stage, each in runtime.items()} == {"render": "applied"}

    sent = [delta.listings.get(LISTING, {}).get("stage_runtime") for delta in run.events]
    started, *logged, _applied = [each["render"] for each in sent if each]
    assert (started.kind, started.log) == ("applying", None)
    assert logged
    assert all(scene.kind == "applying" and scene.log for scene in logged)


def test_an_apply_of_another_plan_ends_stale_with_the_fresh_one(started: Deployments) -> None:
    run = run_of(started, apply(LISTING, expect={LISTING: "sha256:" + "0" * 64}))
    _wait_until_terminal(run)

    assert run.phase == "stale"
    shown = run.view.listings[LISTING]
    assert shown.stale
    assert shown.plan is not None


def test_a_deleted_listing_plans_only_its_retract(
    workspace_root: Path, started: Deployments
) -> None:
    edit_listing(workspace_root, LISTING, lifecycle="deleted")
    run = run_of(started, plan(LISTING))
    _wait_until_terminal(run)

    assert (run.phase, _walked(run)) == ("ready", ["retract"])
    assert "previewing" not in run.view.phase_times


class _ExplodingCatalog(FakeCatalogClient):
    def blueprints(self) -> NoReturn:
        raise RuntimeError("boom -- not a UserFacingError")


def test_a_defect_ends_the_run_failed_with_the_generic_message(workspace_root: Path) -> None:
    """A shop id and copy let the product stage reach the catalog, which raises."""
    set_shop_id(workspace_root, 28819281)
    set_copy(workspace_root, title="Take a Hike", description="A shirt for walking.")
    at_print_area(workspace_root)

    def factory(ws: Workspace, on_event: EventSink | None) -> RunContext:
        return RunContext(workspace=ws, catalog=_ExplodingCatalog([], {}, {}))

    deployments = Deployments(Workspace.discover(root_override=workspace_root), factory)
    run = run_of(deployments, plan(LISTING))
    deployments.start()
    try:
        _wait_until_terminal(run)
    finally:
        deployments.stop()

    assert run.phase == "failed"
    assert run.view.listings[LISTING].failure_message == INTERNAL_ERROR_MESSAGE


@pytest.mark.parametrize("asked", [plan(LISTING), apply(LISTING)], ids=["plan", "apply"])
def test_a_run_keeps_the_shop_it_started_with(workspace_root: Path, asked: Asked) -> None:
    live = Workspace.discover(root_override=workspace_root)
    seen: list[Workspace] = []

    def context(workspace: Workspace, on_event: EventSink | None) -> RunContext:
        seen.append(workspace)
        if len(seen) == 1:
            # The seller saves on the Admin page while this run is under way.
            revision = shop_settings.read_shop(live).revision
            shop_settings.edit_shop(
                live, expected_revision=revision, changes={"etsy.currency": "EUR"}
            )
        return _context(workspace)

    deployments = Deployments(live, context)
    deployments.start()
    try:
        for _ in range(2):
            _wait_until_terminal(run_of(deployments, asked))
    finally:
        deployments.stop()

    assert live.defaults.etsy.currency == "EUR"
    assert seen[0].defaults.etsy.currency == "NOK"
    assert seen[-1].defaults.etsy.currency == "EUR"


def test_a_run_has_only_the_phases_of_its_kind(idle: Deployments) -> None:
    with pytest.raises(TypeError):
        run_of(idle, plan("a")).enter("applying")
    with pytest.raises(TypeError):
        run_of(idle, apply("b")).enter("ready")
