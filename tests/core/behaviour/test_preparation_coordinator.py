from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import numpy as np
import pytest
from PIL import Image

import etsy_listings.core.preparation.artifacts as policy
from etsy_listings.core.application.job_gate import JobGate
from etsy_listings.core.application.preparation.coordinator import (
    PreparationRefusedError,
    PreparationRequest,
    Preparations,
)
from etsy_listings.core.application.preparation.models import TERMINAL
from etsy_listings.core.errors import ConflictError, StaleError
from etsy_listings.core.preparation.artifacts import Artifacts
from etsy_listings.core.preparation.runtime import Capability
from etsy_listings.core.render import (
    MarigoldAppearance,
    MaterialLayer,
    load_template_config,
    render_marigold_scene,
)
from etsy_listings.core.workspace.calibration import (
    CalibrationStore,
    MaskEdit,
    MaskPhotoMismatchError,
    MaskUnavailableError,
    Stroke,
)

from tests.support.gates import Gate, backup_waits_out
from tests.support.marigold import (
    PreparationRuntime,
    PreparationWorker,
    interrupted_save,
    marigold_template,
    wait_until,
)

ROLES = ["normals", "lighting", "depth"]
LEFT, RIGHT = "left-shirt", "right-shirt"


class ProcessExit(BaseException):
    pass


class HoldAt(Gate):
    """A coordinator's checkpoint that holds the first job to reach ``step``."""

    def __call__(self, _job, step):
        if step == self.what and not self.entered:
            self.hold()


class CrashAt(HoldAt):
    """The process dies at ``step``."""

    def hold(self):
        self._entered.set()
        raise ProcessExit


class Studio:
    """A workspace with a ``shirt`` template, its model runtime, and the server
    process preparing it, which ``restart`` replaces."""

    def __init__(self, root, kind):
        self.workspace = marigold_template(root, kind)
        self.runtime = PreparationRuntime()
        self.store = CalibrationStore(self.workspace)
        self.artifacts = Artifacts(self.workspace)
        self.jobs = Preparations(self.workspace, runtime=self.runtime)
        self.first = None

    def restart(self, **options):
        if not self.jobs.closing:
            self.jobs.close()
        self.jobs = Preparations(self.workspace, runtime=self.runtime, **options)

    def restart_held_at(self, step):
        hold = HoldAt(step)
        self.restart(checkpoint=hold)
        return hold

    def held_worker(self):
        """The next worker, whose first model call waits for its ``release``."""
        worker = PreparationWorker(self.workspace.cache("preparation"))
        worker.release.clear()
        self.runtime.factory = lambda root: worker
        return worker

    def submit(self, request_id, template="shirt", **fields):
        """Ask for a preparation, of the saved calibration unless told otherwise."""
        fields.setdefault("config_revision", self.store.read(template).revision)
        return self.jobs.submit(template, PreparationRequest(request_id=request_id, **fields))

    def finish(self, job, phase="completed"):
        deadline = time.monotonic() + 30
        while (current := self.jobs.status(job.id)).phase not in TERMINAL:
            assert time.monotonic() < deadline, "Preparation did not finish"
            self.jobs.events(job.id, after=current.last_event_sequence, wait=0.1)
        assert current.phase == phase, current.error
        return current

    def crash_at(self, step, request_id="first", **fields):
        """Run a job in a process that dies at ``step``."""
        crash = CrashAt(step)
        self.restart(checkpoint=crash)
        job = self.submit(request_id, **fields)
        self.jobs.start()
        deadline = time.monotonic() + 30
        while not crash.entered:
            current = self.jobs.status(job.id)
            assert current.phase not in TERMINAL, current.model_dump(mode="json")
            assert time.monotonic() < deadline, current.model_dump(mode="json")
            self.jobs.events(job.id, after=current.last_event_sequence, wait=0.1)
        with pytest.raises(ProcessExit):
            self.jobs.close()
        return job

    def move_box(self, amount, template="shirt"):
        current = self.store.read(template)
        box = [p.model_copy(update={"x": p.x + amount}) for p in current.config.bounding_box]
        config = current.config.model_copy(update={"bounding_box": tuple(box)})
        return self.store.save(
            template, config, expected_revision=current.revision, request_id=f"move{amount}"
        )

    def paint_mask(self, placement_id=None):
        """The seller's own correction, as the saved mask's checksum."""
        current = self.store.read("shirt")
        stroke = Stroke(type="stroke", mode="mask", diameter_px=5, points=[(30, 30), (35, 35)])
        self.store.save(
            "shirt",
            current.config,
            expected_revision=current.revision,
            request_id="manual",
            mask_edits=[MaskEdit(placement_id=placement_id, operations=[stroke])],
        )
        return self.store.mask("shirt", placement_id).checksum

    def new_photo(self, colour):
        Image.new("RGB", (64, 64), colour).save(self.workspace.template_scene_image("shirt"))

    def readiness(self):
        return self.artifacts.readiness("shirt", self.artifacts.saved_inputs("shirt"))

    def published(self):
        return self.artifacts.acquire("shirt", self.artifacts.saved_inputs("shirt"))

    def mask(self, placement_id=None):
        return self.workspace.template_mask_file("shirt", placement_id)

    def current_maps(self):
        return self.workspace.template_map_current("shirt")

    def current_predictions(self):
        pointer = self.workspace.preparation_prediction_current("shirt")
        return json.loads(pointer.read_bytes())["id"]

    def prediction_sets(self):
        return set(self.workspace.preparation_prediction_sets("shirt"))

    def roles(self):
        """Every model call, over every worker started."""
        return [call[0] for worker in self.runtime.workers for call in worker.calls]


@pytest.fixture
def studio(workspace_root, request):
    studio = Studio(workspace_root, getattr(request, "param", "single"))
    yield studio
    if not studio.jobs.closing:
        studio.jobs.close()


@pytest.fixture
def prepared(studio):
    """The studio once its shirt has been prepared, the server still running."""
    job = studio.submit("prepare")
    studio.jobs.start()
    studio.first = studio.finish(job)
    return studio


two_shirts = pytest.mark.parametrize("studio", ["multiple"], indirect=True)


def test_starting_rolls_forward_what_a_crash_left_before_any_job_resumes(studio):
    transaction = interrupted_save(studio.workspace)

    studio.jobs.recover()

    assert not transaction.exists()


def test_a_prepare_against_a_moved_revision_is_stale_and_queues_nothing(studio):
    with pytest.raises(StaleError):
        studio.submit("one", config_revision="old")
    assert studio.jobs.list_jobs() == []


def test_a_repeated_submission_joins_its_job_and_a_cancelled_one_stays_cancelled(studio):
    job = studio.submit("one")
    assert job.phase == "queued"
    assert {studio.submit(name).id for name in ["one", "two", *"0123456789"]} == {job.id}
    with pytest.raises(PreparationRefusedError, match="request ID"):
        studio.submit("one", action="prepare_again")
    assert studio.jobs.status(job.id).last_event_sequence == 1
    assert studio.jobs.events(job.id, after=1) == ()
    with pytest.raises(ValueError, match="resync"):
        studio.jobs.events(job.id, after=2)

    assert studio.jobs.cancel(job.id).phase == "cancelled"
    studio.restart()
    studio.jobs.recover()

    assert studio.jobs.status(job.id).phase == "cancelled"
    events = studio.jobs.events(job.id)
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    assert events[-1].phase == "cancelled"


@pytest.mark.parametrize(
    ("studio", "placements"),
    [("single", {None}), ("colour-matrix", {None}), ("multiple", {LEFT, RIGHT})],
    indirect=["studio"],
)
def test_explicit_preparation_publishes_every_required_placement(prepared, placements):
    assert prepared.readiness().state == "ready"
    with prepared.published() as generation:
        assert set(generation.maps) == placements
    assert prepared.roles() == ROLES


def test_a_covered_save_rebuilds_with_no_model_or_installation_even_after_a_rename(prepared):
    prepared.runtime.capability = Capability(False, "Runtime removed")
    saved = prepared.move_box(1)
    job = prepared.jobs.reconcile_saved("shirt")
    assert job.kind == "rebuild"
    assert job.config_revision == saved.revision
    result = prepared.finish(job)
    assert result.result.generation_id != prepared.first.result.generation_id

    workspace = prepared.workspace
    assert prepared.jobs.gate.wait_idle()
    prepared.jobs.rename_template(
        "shirt",
        "tee",
        lambda: workspace.template_dir("shirt").rename(workspace.template_dir("tee")),
    )
    assert [job.template for job in prepared.jobs.list_jobs()] == ["tee", "tee"]
    assert not workspace.preparation_predictions_dir("shirt").exists()
    prepared.move_box(2, template="tee")
    job = prepared.jobs.reconcile_saved("tee")
    assert job.kind == "rebuild"
    prepared.finish(job)
    assert prepared.roles() == ROLES


def test_a_queued_job_refuses_a_rename_before_the_move(studio):
    studio.submit("queued")
    moved = []

    with pytest.raises(ConflictError):
        studio.jobs.rename_template("shirt", "tee", lambda: moved.append(True))

    assert moved == []


def test_save_without_covered_evidence_waits_for_explicit_prepare(studio):
    studio.move_box(1)
    assert studio.jobs.reconcile_saved("shirt") is None
    assert studio.jobs.list_jobs() == []


def test_startup_closes_gap_between_calibration_commit_and_cpu_job(prepared):
    prepared.jobs.close()
    prepared.move_box(1)
    prepared.restart()
    prepared.jobs.start()
    _, rebuild = prepared.jobs.list_jobs()
    assert prepared.finish(rebuild).kind == "rebuild"
    assert len(prepared.runtime.workers) == 1


def _stuck_while_another_job_answers(studio, hold, work, other):
    """What ``work`` returns, after Status and Cancel answered for ``other`` during it."""
    with ThreadPoolExecutor(max_workers=2) as executor:
        pending = executor.submit(work)
        hold.wait_entered()
        try:
            status, cancel = studio.jobs.status, studio.jobs.cancel
            assert executor.submit(status, other.id).result(timeout=1).phase == "queued"
            assert executor.submit(cancel, other.id).result(timeout=1).phase == "cancelled"
        finally:
            hold.release()
        return pending.result()


def test_status_and_cancel_remain_available_during_another_runtime_probe(studio):
    marigold_template(studio.workspace.root, name="second")
    first = studio.submit("first")
    hold = Gate("the slow check")

    def inspect():
        hold.hold()
        return studio.runtime.capability

    studio.runtime.inspect = inspect
    second = _stuck_while_another_job_answers(
        studio, hold, lambda: studio.submit("second", template="second"), first
    )
    assert second.phase == "queued"


def test_status_and_cancel_remain_available_while_a_save_verifies_maps(prepared):
    marigold_template(prepared.workspace.root, name="second")
    prepared.move_box(1)
    hold = Gate("the slow check")

    class HeldArtifacts(Artifacts):
        def readiness(self, *args, **kwargs):
            hold.hold()
            return super().readiness(*args, **kwargs)

    prepared.restart(artifacts=HeldArtifacts(prepared.workspace))
    other = prepared.submit("other", template="second")
    rebuild = _stuck_while_another_job_answers(
        prepared, hold, lambda: prepared.jobs.reconcile_saved("shirt"), other
    )
    assert rebuild.kind == "rebuild"


def test_active_cancel_saves_current_role_and_retry_reuses_it_with_warm_worker(studio):
    worker = studio.held_worker()
    job = studio.submit("first")
    studio.jobs.start()
    assert worker.entered.wait(5)
    assert studio.jobs.cancel(job.id).phase == "cancelling"
    assert worker.cancelled
    worker.release.set()
    cancelled = studio.finish(job, "cancelled")
    assert len(cancelled.evidence[0].predictions) == 1
    assert not worker.closed
    studio.finish(studio.submit("retry", action="retry", previous_job=job.id))
    assert studio.roles() == ROLES
    assert len(studio.runtime.workers) == 1


def test_cancel_during_worker_startup_prevents_undispatched_model_call(studio):
    worker = studio.held_worker()
    worker.dispatch_release.clear()
    worker.release.set()
    job = studio.submit("first")
    studio.jobs.start()
    assert worker.dispatch_entered.wait(5)
    assert studio.jobs.cancel(job.id).phase == "cancelling"
    worker.dispatch_release.set()
    studio.finish(job, "cancelled")
    assert studio.roles() == []
    assert not studio.current_maps().exists()


@pytest.mark.parametrize(
    "step",
    [
        "predictions_staging",
        "predictions_validated",
        "predictions_pointer",
        "mask_publication",
        "mask_committed",
        "fitting",
        "flattening",
        "baking",
        "lighting",
        "validated",
        "generation",
        "pointer",
    ],
)
def test_restart_at_cpu_mask_and_publication_checkpoints_finishes_coherently(studio, step):
    job = studio.crash_at(step)
    studio.restart()
    studio.jobs.start()
    studio.finish(job)
    assert studio.readiness().state == "ready"
    assert studio.roles() == ROLES


@two_shirts
def test_first_mask_crash_never_exposes_partial_maps_and_preserves_new_manual_edit(studio):
    job = studio.crash_at("mask_committed")
    assert not studio.current_maps().exists()
    assert studio.mask(LEFT).exists()
    assert not studio.mask(RIGHT).exists()

    painted = studio.paint_mask(LEFT)
    studio.restart()
    studio.jobs.start()

    assert studio.jobs.status(job.id).phase == "superseded"
    for record in studio.jobs.list_jobs():
        if record.phase != "superseded":
            studio.finish(record)
    assert studio.store.mask("shirt", LEFT).checksum == painted
    assert studio.roles() == ROLES


def test_restart_revalidates_corrupted_partial_prediction_and_only_restarts_that_call(studio):
    job = studio.crash_at("normals_saved")
    prediction = studio.jobs.status(job.id).evidence[0].predictions[0]
    (studio.workspace.cache("preparation") / prediction.path).write_bytes(b"damaged archive")
    studio.restart()
    studio.jobs.start()
    studio.finish(job)
    assert studio.roles() == ["normals", *ROLES]


def test_cpu_preparation_overlaps_next_template_gpu_work_with_serial_model_calls(studio):
    marigold_template(studio.workspace.root, name="second")
    hold = studio.restart_held_at("fitting")
    first = studio.submit("first")
    studio.jobs.start()
    hold.wait_entered()
    second = studio.submit("second", template="second")
    try:
        wait_until(lambda: len(studio.roles()) >= 6, "the second template's model work")
        assert len(studio.runtime.workers) == 1
        assert studio.roles() == ROLES * 2
        assert studio.jobs.status(first.id).phase == "running"
    finally:
        hold.release()
    studio.finish(first)
    studio.finish(second)


def test_cleanup_preserves_last_complete_predictions_failed_retry_and_active_render(prepared):
    predictions = prepared.current_predictions()
    worker = prepared.runtime.workers[0]
    worker.failure = RuntimeError("Worker exited unexpectedly; retry preparation")
    refresh = prepared.submit("refresh", action="prepare_again")
    prepared.finish(refresh, "failed")
    prepared.jobs.cleanup("shirt")
    assert prepared.current_predictions() == predictions
    assert prepared.workspace.preparation_work(refresh.id).exists()
    assert prepared.mask().exists()
    assert prepared.workspace.template_mask_file("shirt", source="automatic").exists()

    worker.failure = None
    with prepared.published() as leased:
        retry = prepared.submit("retry", action="retry", previous_job=refresh.id)
        result = prepared.finish(retry)
        # The phase is recorded before the job's turn ends with a cleanup of
        # its own (`_settle`). Left running, that cleanup could land after
        # the lease below is released and remove the first generation before
        # this test's cleanup does. The gate counts the turn until it ends.
        assert prepared.jobs.gate.wait_idle()
        assert result.result.generation_id != leased.manifest.generation_id
        assert prepared.jobs.cleanup("shirt")["generations"] == []
    removed = prepared.jobs.cleanup("shirt")["generations"]
    assert removed == [prepared.first.result.generation_id]


def test_cleanup_cannot_remove_an_active_prediction_replacement(prepared):
    before = prepared.current_predictions()
    hold = prepared.restart_held_at("predictions_staging")
    job = prepared.submit("refresh", action="prepare_again")
    prepared.jobs.start()
    hold.wait_entered()
    try:
        (replacement,) = prepared.prediction_sets() - {before}
        prepared.jobs.cleanup("shirt")
        assert prepared.prediction_sets() == {before, replacement}
    finally:
        hold.release()
    prepared.finish(job)
    prepared.jobs.close()
    assert before not in prepared.prediction_sets()


def test_later_complete_replacement_retires_historical_cancelled_and_failed_predictions(prepared):
    previous = prepared.current_predictions()
    worker = prepared.runtime.workers[0]
    worker.entered.clear()
    worker.release.clear()
    cancelled = prepared.submit("cancel", action="prepare_again")
    assert worker.entered.wait(5)
    prepared.jobs.cancel(cancelled.id)
    worker.release.set()
    assert prepared.finish(cancelled, "cancelled").evidence
    worker.failure = RuntimeError("worker failed")
    failed = prepared.submit("fail", action="prepare_again")
    prepared.finish(failed, "failed")
    assert previous in prepared.prediction_sets()

    worker.failure = None
    prepared.finish(prepared.submit("replace", action="prepare_again"))
    prepared.jobs.close()

    for job in (cancelled, failed):
        assert prepared.jobs.status(job.id).evidence == ()
        assert not prepared.workspace.preparation_work(job.id).exists()
    assert previous not in prepared.prediction_sets()
    assert len(prepared.prediction_sets()) == 1


def test_edits_during_model_work_stop_remaining_calls_without_new_inference_authorization(
    studio, monkeypatch
):
    worker = studio.held_worker()
    job = studio.submit("first")
    # The lane retires a superseded job's evidence in `cleanup` right after
    # recording the phase, so hold that until the stopped job has been read;
    # otherwise the read races the cleanup and sometimes sees none.
    observed = threading.Event()
    cleanup = studio.jobs.cleanup

    def cleanup_once_observed(template_name):
        if studio.jobs.status(job.id).phase in TERMINAL:
            assert observed.wait(30)
        return cleanup(template_name)

    monkeypatch.setattr(studio.jobs, "cleanup", cleanup_once_observed)
    studio.jobs.start()
    assert worker.entered.wait(5)
    studio.move_box(1)
    worker.release.set()
    stopped = studio.finish(job, "superseded")
    observed.set()
    studio.jobs.close()
    assert studio.roles() == ["normals"]
    assert len(stopped.evidence[0].predictions) == 1
    assert len(studio.jobs.list_jobs()) == 1
    assert not studio.current_maps().exists()


def test_queued_cpu_rebuilds_coalesce_to_latest_saved_geometry(prepared):
    prepared.restart()
    prepared.move_box(1)
    obsolete = prepared.jobs.reconcile_saved("shirt")
    prepared.move_box(2)
    latest = prepared.jobs.reconcile_saved("shirt")
    assert prepared.jobs.status(obsolete.id).phase == "superseded"
    assert latest.id != obsolete.id
    prepared.jobs.start()
    prepared.finish(latest)
    assert prepared.roles() == ROLES


def test_geometry_save_during_cpu_phase_refuses_old_publication_and_rebuilds_latest(prepared):
    hold = prepared.restart_held_at("flattening")
    prepared.move_box(1)
    old = prepared.jobs.reconcile_saved("shirt")
    prepared.jobs.start()
    hold.wait_entered()
    prepared.move_box(2)
    latest = prepared.jobs.reconcile_saved("shirt")
    hold.release()
    prepared.finish(old, "superseded")
    prepared.finish(latest)
    assert prepared.roles() == ROLES


def test_cpu_cancel_stops_at_phase_boundary_and_is_persisted(prepared):
    hold = prepared.restart_held_at("flattening")
    prepared.move_box(1)
    job = prepared.jobs.reconcile_saved("shirt")
    prepared.jobs.start()
    hold.wait_entered()
    assert prepared.jobs.cancel(job.id).cancel_intent
    hold.release()
    prepared.finish(job, "cancelled")
    prepared.restart()
    prepared.jobs.recover()
    assert prepared.jobs.status(job.id).phase == "cancelled"
    assert len(prepared.jobs.list_jobs()) == 2


def test_prepare_again_refreshes_models_and_refits_beside_a_matching_cpu_rebuild(prepared):
    hold = prepared.restart_held_at("flattening")
    prepared.move_box(1)
    rebuilding = prepared.jobs.reconcile_saved("shirt")
    prepared.jobs.start()
    hold.wait_entered()
    assert prepared.submit("ordinary").id == rebuilding.id
    refresh = prepared.submit("fresh", action="prepare_again")
    assert refresh.id != rebuilding.id
    hold.release()
    prepared.finish(rebuilding)
    prepared.finish(refresh)
    assert prepared.roles() == ROLES * 2
    assert "flattening" in {event.step for event in prepared.jobs.events(refresh.id)}


def test_new_photo_refuses_old_masks_without_reinterpreting_corrections(prepared):
    before = prepared.mask().read_bytes()
    prepared.new_photo("red")
    with pytest.raises(MaskUnavailableError):
        prepared.jobs.reconcile_saved("shirt")
    assert prepared.mask().read_bytes() == before
    assert prepared.roles() == ROLES


def test_inference_setting_change_requires_prepare_and_missing_runtime_is_actionable(prepared):
    current = prepared.store.read("shirt")
    document = current.config.model_dump(mode="json")
    document["renderer"]["config"]["inference"]["ensemble_size"] = 2
    prepared.store.save(
        "shirt",
        load_template_config(document),
        expected_revision=current.revision,
        request_id="settings",
    )
    assert prepared.jobs.reconcile_saved("shirt") is None
    prepared.runtime.capability = Capability(False, "Run naturally-inked-workbench marigold setup")
    with pytest.raises(ValueError, match="marigold setup"):
        prepared.submit("changed")
    jobs = prepared.jobs.list_jobs()
    assert [job.kind for job in jobs if job.kind != "coverage"] == ["prepare"]


def test_model_lighting_component_order_preserves_estimated_shading_gradient(studio):
    class DistinctLighting(PreparationWorker):
        def infer(self, call, **options):
            result = super().infer(call, **options)
            if call.role != "lighting":
                return result
            path = self.root / call.output
            width, height = call.size
            prediction = np.zeros((3, height, width, 3), np.float32)
            prediction[0] = 0.25  # Worker channel zero is albedo.
            prediction[1] = np.linspace(0.2, 0.8, width, dtype=np.float32)[None, :, None]
            np.savez_compressed(path, prediction=prediction)
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
            return result.model_copy(update={"checksum": checksum})

    studio.runtime.factory = DistinctLighting
    job = studio.submit("distinct")
    studio.jobs.start()
    studio.finish(job)
    with studio.published() as acquired:
        maps = acquired.maps[None]
        assert maps.estimated[30, 40, 0] > maps.estimated[30, 20, 0] * 1.4
        image = render_marigold_scene(
            np.zeros((64, 64, 3), np.uint8),
            [MaterialLayer(np.full((8, 8, 4), 255, np.uint8), maps)],
            appearance=MarigoldAppearance(fabric_texture=0, print_shine=0),
        )
        assert image.getpixel((40, 30))[0] > image.getpixel((20, 30))[0] + 25


def test_queue_order_and_worker_installation_are_pinned_across_restart_update(studio):
    marigold_template(studio.workspace.root, name="second")
    selections = []
    original_worker = studio.runtime.worker

    def worker(selected, **options):
        selections.append((selected.engine_version, selected.installation_id))
        return original_worker(selected, **options)

    studio.runtime.worker = worker
    first = studio.submit("first")
    second = studio.submit("second", template="second")
    studio.runtime.capability = replace(
        studio.runtime.capability, engine_version="2.0.0", installation_id="new"
    )
    studio.restart()
    assert [job.id for job in studio.jobs.list_jobs()] == [first.id, second.id]
    studio.jobs.start()
    studio.finish(first)
    studio.finish(second)
    assert selections == [("1.0.0", "test")]
    inputs = [call[1] for call in studio.runtime.workers[0].calls]
    assert all(first.id in path for path in inputs[:3])
    assert all(second.id in path for path in inputs[3:])


def test_invalid_current_map_pointer_does_not_prevent_explicit_preparation_repair(prepared):
    pointer = json.loads(prepared.current_maps().read_bytes())
    pointer["schema_version"] = 2
    prepared.current_maps().write_text(json.dumps(pointer), encoding="utf-8")
    prepared.restart()
    job = prepared.submit("repair")
    prepared.jobs.start()
    prepared.finish(job)
    assert prepared.readiness().can_render
    assert len(prepared.runtime.workers) == 1


@pytest.mark.parametrize("cancel", [False, True])
def test_explicit_photo_reset_is_durable_and_cancellation_preserves_old_masks(prepared, cancel):
    before = prepared.mask().read_bytes()
    prepared.new_photo("red")
    prepared.restart()
    with pytest.raises(MaskPhotoMismatchError):
        prepared.submit("ordinary")
    with pytest.raises(ValueError, match="Prepare again"):
        prepared.submit("wrong", reset_masks_for_photo=True)
    job = prepared.submit("reset", action="prepare_again", reset_masks_for_photo=True)
    assert job.reset_masks_for_photo
    assert all(p.mask == "0" * 64 for p in job.snapshot.placements)
    assert not prepared.workspace.preparation_work(job.id, "mask-.png").exists()
    with pytest.raises(ValueError, match="request ID"):
        prepared.submit("reset", action="prepare_again")
    if cancel:
        prepared.jobs.cancel(job.id)
        assert prepared.mask().read_bytes() == before
        prepared.restart()
        prepared.jobs.recover()
        assert prepared.jobs.status(job.id).phase == "cancelled"
        job = prepared.submit("retry", action="retry", previous_job=job.id)
        assert job.reset_masks_for_photo
    prepared.jobs.start()
    prepared.finish(job)
    assert prepared.store.mask("shirt").edited != before
    assert prepared.readiness().state == "ready"


@two_shirts
@pytest.mark.parametrize("change", ["none", "edit", "photo"])
def test_photo_reset_partial_multiple_install_recovers_only_exact_inputs(prepared, change):
    old_pointer = prepared.current_maps().read_bytes()
    prepared.new_photo("red")
    job = prepared.crash_at(
        "mask_committed", "reset", action="prepare_again", reset_masks_for_photo=True
    )
    assert prepared.current_maps().read_bytes() == old_pointer
    if change == "edit":
        prepared.paint_mask(LEFT)
    if change == "photo":
        prepared.new_photo("green")
    preserved = prepared.mask(LEFT).read_bytes()
    prepared.restart()
    prepared.jobs.start()
    if change == "none":
        prepared.finish(job)
        assert prepared.readiness().state == "ready"
    else:
        prepared.finish(job, "superseded")
        prepared.jobs.close()
        assert prepared.mask(LEFT).read_bytes() == preserved
        assert prepared.current_maps().read_bytes() == old_pointer


def test_photo_reset_intent_preserves_same_photo_manual_mask(prepared):
    painted = prepared.paint_mask()
    job = prepared.submit("refresh", action="prepare_again", reset_masks_for_photo=True)
    assert job.snapshot.placements[0].mask == painted
    prepared.finish(job)
    assert prepared.store.mask("shirt").checksum == painted


@two_shirts
def test_budget_preflight_refuses_before_runtime_or_prediction_allocation(studio, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(policy, "MAX_ARCHIVE_BYTES", 64 * 64 * 56)
        with pytest.raises(ValueError, match="allocation budget"):
            studio.submit("too-large")
        assert studio.runtime.inspections == 0
        assert studio.jobs.list_jobs() == []
        assert studio.workspace.preparation_work_ids() == []

    job = studio.submit("saved")
    monkeypatch.setattr(policy, "MAX_ARCHIVE_BYTES", 64 * 64 * 56)
    studio.restart()
    studio.jobs.start()
    recovered = studio.jobs.status(job.id)
    studio.jobs.close()
    assert recovered.phase == "failed"
    assert "allocation budget" in recovered.error
    assert studio.runtime.workers == []
    assert studio.prediction_sets() == set()
    assert not studio.mask(LEFT).exists()


def test_saved_reconcile_preflights_before_loading_retained_maps(prepared, monkeypatch):
    prepared.move_box(1)
    monkeypatch.setattr(policy, "MAX_ARCHIVE_BYTES", 1)
    with pytest.raises(ValueError, match="allocation budget"):
        prepared.jobs.reconcile_saved("shirt")
    assert prepared.roles() == ROLES
    assert len(prepared.jobs.list_jobs()) == 1


# -------------------------------------------------------- pausing for a backup


def test_while_paused_no_job_starts_and_resume_runs_them_in_submission_order(studio):
    """Workspace-backup spec, *Backup run* steps 2 and 4."""
    marigold_template(studio.workspace.root, name="second")
    started = []

    def checkpoint(identity, _step):
        if identity not in started:
            started.append(identity)

    gate = JobGate()
    gate.pause()
    studio.restart(checkpoint=checkpoint, gate=gate)
    first, second = studio.submit("one"), studio.submit("two", template="second")
    studio.jobs.start()
    time.sleep(0.3)
    held = [studio.jobs.status(job.id) for job in (first, second)]
    assert [job.phase for job in held] == ["queued", "queued"]
    assert [studio.jobs.waiting_for_backup(job) for job in held] == [True, True]
    assert studio.runtime.workers == [], "a worker started while the gate was paused"

    gate.resume()
    assert not studio.jobs.waiting_for_backup(studio.finish(first))
    studio.finish(second)
    assert started[:2] == [first.id, second.id]


def test_a_backup_waits_for_the_prepare_job_in_flight_and_names_it(studio):
    hold = studio.restart_held_at("fitting")
    gate = studio.jobs.gate
    job = studio.submit("one")
    studio.jobs.start()
    hold.wait_entered()
    assert backup_waits_out(gate, hold) == ["Prepare job for shirt"]
    gate.resume()
    studio.finish(job)


def test_shutdown_during_a_pause_keeps_the_held_job_queued_for_the_next_start(studio):
    """As shutdown leaves queued jobs today: the record stays, resumable."""
    gate = JobGate()
    gate.pause()
    studio.restart(gate=gate)
    job = studio.submit("one")
    studio.jobs.start()

    gate.stop()
    studio.jobs.close()

    assert studio.jobs.status(job.id).phase == "queued"
    assert studio.runtime.workers == []
