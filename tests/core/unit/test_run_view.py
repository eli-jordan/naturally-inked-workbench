"""``core/application/deploy/run_view.py``: the view each deploy run keeps of itself, folded
from its events as they are appended, and the delta each event streams. Driven through
:class:`RunRegistry`, which seeds an apply from the run its page showed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from etsy_listings.core.application.deploy.deployments import Deployments
from etsy_listings.core.application.deploy.events import PlanView
from etsy_listings.core.application.deploy.run import Run
from etsy_listings.core.application.deploy.run_view import Applied, Applying, Failed
from etsy_listings.core.engine.change import Plan, StagePlan, StageWork
from etsy_listings.core.engine.events import (
    EngineListingFailed,
    EngineListingPlanned,
    EnginePreviewRendered,
    EngineProgress,
    EngineStageApplied,
    EngineStageApplying,
    EngineStageChecking,
    EngineStageFailed,
    EngineStagePlanned,
)
from etsy_listings.core.engine.plan import PlannedRun
from etsy_listings.core.engine.run import StalePlanError, plan_fingerprint
from etsy_listings.core.engine.stages.render import (
    RenderLayerSnapshot,
    RenderSceneSnapshot,
    RenderSnapshot,
)
from etsy_listings.core.errors import UserFacingError
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import offline_context
from tests.support.run_requests import apply, plan, run_of

RENDER = StagePlan.work("render", StageWork("artwork changed"))
PUBLISH = StagePlan.no_work("publish")
ACTIVATE = StagePlan.work("etsy_activate", StageWork("still a draft"))


@pytest.fixture
def idle(workspace: Workspace) -> Deployments:
    return Deployments(workspace, offline_context)


def _plan(listing: str, *stages: StagePlan) -> Plan:
    return Plan(listing, is_live=True, etsy_listing_id=42, stage_plans=stages or (RENDER, PUBLISH))


def _shown(listing: str, *stages: StagePlan) -> PlanView:
    return PlanView.model_validate(_plan(listing, *stages))


def _at(seconds: float) -> datetime:
    return datetime(2026, 9, 21, 10, 0, tzinfo=UTC) + timedelta(seconds=seconds)


def _feed(run: Run, *events: Any) -> None:
    for event in events:
        run.record(*(event if isinstance(event, tuple) else (event,)))


def _fp(listing: str, *stages: StagePlan) -> str:
    return plan_fingerprint(_plan(listing, *stages))


def _planned(listing: str, *stages: StagePlan) -> EngineListingPlanned:
    return EngineListingPlanned(listing, _plan(listing, *stages))


def _preview(listing: str, template: str, colour: str | None) -> EnginePreviewRendered:
    return EnginePreviewRendered(listing, template, colour)


def _failed(listing: str, message: str) -> EngineListingFailed:
    return EngineListingFailed(listing, UserFacingError(message))


def _reviewed(idle: Deployments) -> Run:
    """A batch review of ``alpha`` and ``bravo``, ready."""
    run = run_of(idle, plan("alpha", "bravo", scope="batch", batch_id="b1"))
    run.enter("planning")
    _feed(
        run,
        EngineStageChecking("alpha", "render"),
        _planned("alpha"),
        _preview("alpha", "flat-lay", "black"),
        _planned("bravo"),
        _preview("bravo", "flat-lay", None),
    )
    run.enter("planned")
    run.enter("ready")
    return run


def _reviewed_apply(idle: Deployments, reviewed: Run) -> Run:
    expect = {name: view.fingerprint for name, view in reviewed.view.listings.items()}
    fields = {"batch_id": "b1", "reviewed_run_id": reviewed.id, "expect": expect}
    return run_of(idle, apply(*expect, scope="batch", **fields))


def _merged(run: Run) -> dict[str, Any]:
    """The view a page builds from the stream alone: each delta merged over the last."""
    view: dict[str, Any] = {"listings": {}}
    for delta in run.events:
        data = delta.model_dump(mode="json")
        view |= data["run"]
        for name, patch in data["listings"].items():
            view["listings"][name] = view["listings"].get(name, {}) | patch
    return view


def test_a_listing_plan_walks_to_ready_with_its_plan_and_previews(idle: Deployments) -> None:
    run = run_of(idle, plan("tee"))
    run.enter("planning")
    _feed(run, EngineStageChecking(listing="tee", stage="render"))
    assert run.view.listings["tee"].checking_stage == "render"
    assert run.view.listings["tee"].plan is None

    _feed(
        run,
        EngineStagePlanned(listing="tee", stage_plan=RENDER),
        _planned("tee"),
    )
    run.enter("planned")
    run.enter("previewing")
    _feed(run, _preview("tee", "lifestyle-02", "moss"), _preview("tee", "lifestyle-02", "moss"))
    run.enter("ready")

    view = run.view
    listing = view.listings["tee"]
    assert (view.phase, view.version, view.apply_started) == ("ready", len(run.events), False)
    assert (listing.plan, listing.fingerprint) == (_shown("tee"), _fp("tee"))
    assert (listing.reviewed_plan, listing.checking_stage, listing.stale) == (
        _shown("tee"),
        None,
        False,
    )
    assert view.reviewed_listing_order == ("tee",)
    assert listing.previews_rendered == ("lifestyle-02|moss",)
    assert view.generated_at == run.view.phase_times["planned"]
    assert view.phase_times["ready"] == run.view.phase_times["ready"]
    assert view.result_at is None


def test_a_review_keeps_each_listing_plan_preview_and_order_to_itself(idle: Deployments) -> None:
    run = run_of(idle, plan("10", "2", scope="batch", batch_id="b1"))
    _feed(run, _planned("10"), _planned("2"))
    assert run.view.reviewed_listing_order == ("10", "2")

    view = _reviewed(idle).view
    assert view.listings["alpha"].reviewed_plan == view.listings["alpha"].plan == _shown("alpha")
    assert view.listings["bravo"].fingerprint == _fp("bravo")
    assert view.listings["alpha"].previews_rendered == ("flat-lay|black",)
    assert view.listings["bravo"].previews_rendered == ("flat-lay|",)
    assert (view.current_listing, view.current_stage) == ("alpha", "render")


def _with_scenes(listing: str) -> Plan:
    scenes = (
        RenderSceneSnapshot(
            scene="flat-lay/black",
            template="flat-lay",
            colour="black",
            entries=("front", "back"),
            state="stale",
            preview=False,
            scene_hash="h1",
        ),
        RenderSceneSnapshot(
            scene="flat-lay/moss",
            template="flat-lay",
            colour="moss",
            entries=("moss",),
            state="stale",
            preview=False,
            scene_hash="h2",
        ),
    )
    layers = (
        RenderLayerSnapshot(
            entry="back", scene="flat-lay/black", state="missing", preview=False, layers_hash="l1"
        ),
    )
    render = StagePlan.work(
        "render",
        StageWork("artwork changed"),
        snapshot=RenderSnapshot(scenes=scenes, layers=layers),
    )
    return _plan(listing, render, PUBLISH)


def test_previews_are_ready_per_entry_and_a_layered_entry_waits_for_its_layers(
    idle: Deployments,
) -> None:
    run = run_of(idle, plan("tee"))
    _feed(run, EngineListingPlanned("tee", _with_scenes("tee")))
    assert run.view.listings["tee"].previews_waiting == ("front", "moss", "back+layers")

    _feed(
        run,
        EnginePreviewRendered(
            listing="tee", template="flat-lay", colour="black", entries=("front", "back")
        ),
        EnginePreviewRendered(
            listing="tee",
            template="flat-lay",
            colour="black",
            entries=("back",),
            layers=True,
        ),
    )
    assert run.view.listings["tee"].previews_waiting == ("moss",)


def test_an_old_preview_event_without_entries_readies_its_scene_entries(idle: Deployments) -> None:
    run = run_of(idle, plan("tee"))
    _feed(
        run, EngineListingPlanned("tee", _with_scenes("tee")), _preview("tee", "flat-lay", "moss")
    )

    assert run.view.listings["tee"].previews_rendered == ("moss",)
    assert run.view.listings["tee"].previews_waiting == ("front", "back+layers")


def test_a_reviewed_apply_overlays_its_progress_on_the_review(idle: Deployments) -> None:
    reviewed = _reviewed(idle)
    run = _reviewed_apply(idle, reviewed)
    run.enter("applying")
    _feed(
        run,
        _planned("alpha"),
        (EngineStageApplying(listing="alpha", stage="render"), _at(1)),
        (EngineStageApplied(listing="alpha", stage="render"), _at(3)),
        (EngineStageApplying(listing="bravo", stage="render"), _at(4)),
        (EngineStageFailed(listing="bravo", stage="render", message="render failed"), _at(5)),
        _failed("bravo", "render failed"),
    )
    run.enter("failed")

    view = run.view
    alpha, bravo = view.listings["alpha"], view.listings["bravo"]
    assert (view.phase, view.apply_started) == ("failed", True)
    assert view.result_at == run.view.phase_times["failed"]
    assert view.generated_at == reviewed.view.generated_at
    assert view.reviewed_listing_order == ("alpha", "bravo")
    assert alpha.plan == alpha.reviewed_plan == _shown("alpha")
    assert alpha.fingerprint == _fp("alpha")
    assert alpha.stage_runtime["render"] == Applied(started_at=_at(1), finished_at=_at(3))
    assert bravo.stage_runtime["render"] == Failed(
        message="render failed", started_at=_at(4), finished_at=_at(5)
    )
    assert (bravo.failure_message, bravo.plan_failure) == ("render failed", None)
    assert (view.current_listing, view.current_stage) == ("bravo", "render")
    assert reviewed.view.listings["alpha"].stage_runtime == {}


def test_a_reviewed_apply_adopts_only_the_publish_step_chosen_at_apply(idle: Deployments) -> None:
    run = _reviewed_apply(idle, _reviewed(idle))
    _feed(run, _planned("alpha", StagePlan.no_work("render"), ACTIVATE))

    assert run.view.listings["alpha"].reviewed_plan == _shown("alpha")
    assert run.view.listings["alpha"].plan == _shown("alpha", RENDER, PUBLISH, ACTIVATE)


def test_a_stale_plan_replaces_the_one_shown_but_not_the_review(idle: Deployments) -> None:
    run = _reviewed_apply(idle, _reviewed(idle))
    stale = StalePlanError("alpha", PlannedRun(_plan("alpha", PUBLISH), ()))
    _feed(run, EngineListingFailed("alpha", stale))
    run.enter("stale")

    alpha = run.view.listings["alpha"]
    assert (alpha.reviewed_plan, alpha.plan) == (_shown("alpha"), _shown("alpha", PUBLISH))
    assert (alpha.fingerprint, alpha.stale, run.view.phase) == (None, True, "stale")


def test_a_listing_that_cannot_be_planned_keeps_its_failure(idle: Deployments) -> None:
    run = run_of(idle, plan("missing", scope="batch", batch_id="b1"))
    _feed(run, _failed("missing", "listing is invalid"))

    missing = run.view.listings["missing"]
    assert (missing.plan, missing.plan_failure) == (None, "listing is invalid")
    assert missing.failure_message == "listing is invalid"
    assert run.view.current_listing == "missing"


def test_stage_runtime_follows_progress_only_while_applying(idle: Deployments) -> None:
    run = run_of(idle, apply("tee"))

    def progress(message: str) -> Any:
        return EngineProgress(listing="tee", stage="render", message=message)

    _feed(run, progress("ignored before applying"))
    assert run.view.listings["tee"].stage_runtime == {}
    assert (run.view.current_listing, run.view.current_stage) == ("tee", "render")

    _feed(
        run,
        (EngineStageApplying(listing="tee", stage="render"), _at(0)),
        progress("rendering 1 scene"),
    )
    assert run.view.listings["tee"].stage_runtime["render"] == Applying(
        log="rendering 1 scene", started_at=_at(0)
    )

    _feed(
        run,
        (EngineStageFailed(listing="tee", stage="publish", message="nope"), _at(9)),
    )
    assert run.view.listings["tee"].stage_runtime["publish"] == Failed(
        message="nope", started_at=_at(9), finished_at=_at(9)
    )
    assert run.view.current_stage == "publish"


def test_a_listing_apply_keeps_the_shown_plan_until_it_re_plans(idle: Deployments) -> None:
    planned = run_of(idle, plan("tee"))
    _feed(planned, _planned("tee"))
    planned.enter("ready")

    run = run_of(idle, apply("tee"))
    assert (run.view.listings["tee"].plan, run.view.listings["tee"].fingerprint) == (
        _shown("tee"),
        _fp("tee"),
    )
    assert (run.view.phase, run.view.apply_started) == ("queued", True)
    assert run.view.reviewed_listing_order == ("tee",)

    _feed(run, _failed("tee", "Printify rejected the request"))
    assert run.view.listings["tee"].plan_failure is None
    blocked = StagePlan.block("render", "no art")
    _feed(run, _planned("tee", blocked))
    assert run.view.listings["tee"].plan == _shown("tee", blocked)
    assert run.view.listings["tee"].fingerprint == _fp("tee", blocked)
    assert run.view.listings["tee"].reviewed_plan == _shown("tee")


def test_the_merged_deltas_are_the_view(idle: Deployments) -> None:
    reviewed = _reviewed(idle)
    run = _reviewed_apply(idle, reviewed)
    _feed(
        run,
        EngineStageApplying(listing="alpha", stage="render"),
        EngineProgress(listing="alpha", stage="render", message="halfway"),
    )

    for each in (reviewed, run):
        assert [delta.id for delta in each.events] == list(range(1, len(each.events) + 1))
        assert _merged(each) == each.view.model_dump(mode="json")
    assert set(run.events[0].listings) == {"alpha", "bravo"}
    progress = run.events[-1]
    assert set(progress.run) <= {"version", "current_listing", "current_stage"}
    assert set(progress.listings) == {"alpha"}
    assert set(progress.listings["alpha"]) == {
        "stage_runtime",
        "group",
        "status",
        "previews_waiting",
    }


def test_an_event_that_changes_nothing_sends_only_its_version(idle: Deployments) -> None:
    run = run_of(idle, plan("tee"))
    _feed(run, EngineStagePlanned(listing="tee", stage_plan=RENDER))
    _feed(run, EngineStagePlanned(listing="tee", stage_plan=RENDER))

    last = run.events[-1]
    assert run.events[-1].model_dump() == {
        "type": "delta",
        "id": last.id,
        "run": {"version": last.id},
        "listings": {},
    }
