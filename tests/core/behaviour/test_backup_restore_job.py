"""The restore job on the backup coordinator (workspace-backup spec, *Restore*),
against the in-memory repository: its status, one at a time, beside backups but not
maintenance, stop and shutdown. What a restore refuses is test_backup_restore.py's.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

import pytest

from etsy_listings.core.application.backup_coordinator import BackupCoordinator
from etsy_listings.core.application.backup_restore import RestoreStatus
from etsy_listings.core.backup.state import BackupState, CheckResult
from etsy_listings.core.errors import ConflictError, MissingError, UserFacingError
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.ai_runs import wait_for
from tests.support.backups import NOW, Backups
from tests.support.repository_files import files
from tests.support.restic import snapshot_id

SNAPSHOT = snapshot_id(1)
MADE = NOW - timedelta(days=1)


pytestmark = pytest.mark.usefixtures("no_ambient_backup")


@pytest.fixture
def backups(workspace: Workspace) -> Backups:
    backups = Backups(workspace)
    backups.configure()
    backups.has_repository()
    backups.restic.add_snapshot(MADE)
    return backups


@pytest.fixture
def coordinator(backups: Backups) -> BackupCoordinator:
    return BackupCoordinator(backups.workspace, gate=None, environment=backups.environment)


def _status(coordinator: BackupCoordinator) -> RestoreStatus:
    restore = coordinator.overview().restore
    assert restore is not None
    return restore


def test_a_restore_runs_on_its_own_thread_and_its_status_follows_it(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    release = backups.restic.hold("restore")
    target = backups.tmp / "restored"

    coordinator.start_restore(SNAPSHOT[:8], target)
    wait_for(lambda: _status(coordinator).files_done is not None)
    running = _status(coordinator)
    release.set()
    coordinator.join_restore(timeout=10)

    assert running == RestoreStatus(
        snapshot_id=SNAPSHOT,
        snapshot_time=MADE,
        target=str(target),
        started_at=NOW,
        fraction=0.25,
        bytes_done=2_000_000,
        bytes_total=8_000_000,
        files_done=100,
        files_total=400,
        seconds_left=180,
    )
    done = _status(coordinator)
    assert (done.outcome, done.files_done, done.finished_at) == ("succeeded", 400, NOW)


def test_a_refusal_just_before_restic_writes_is_the_restore_s_failure(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    target = backups.tmp / "restored"
    target.mkdir()

    def a_file_lands(operation: str) -> None:
        if operation == "snapshots":
            (target / "notes.txt").write_text("preserve me")

    backups.restic.on_start = a_file_lands
    coordinator.start_restore(SNAPSHOT, target)
    coordinator.join_restore(timeout=10)

    result = _status(coordinator)
    assert (result.outcome, backups.restic.ran("restore")) == ("failed", 0)
    assert "already holds files" in (result.message or "")


def test_a_refused_restore_starts_no_job_and_writes_nothing(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    full = backups.tmp / "full"
    full.mkdir()
    (full / "notes.txt").write_text("keep me")
    before = files(backups.tmp)

    with pytest.raises(MissingError):
        coordinator.start_restore("beef", backups.tmp / "restored")
    for target in (full, backups.storage, backups.workspace.root):
        with pytest.raises(UserFacingError):
            coordinator.start_restore(SNAPSHOT, target)

    assert coordinator.overview().restore is None
    assert backups.restic.ran("restore") == 0
    assert not (backups.tmp / "restored").exists()
    assert files(backups.tmp) == before


@pytest.mark.parametrize("stop", [BackupCoordinator.stop_restore, BackupCoordinator.stop])
def test_one_restore_runs_at_a_time_until_it_or_the_app_is_stopped(
    coordinator: BackupCoordinator, backups: Backups, stop: Callable[[BackupCoordinator], None]
) -> None:
    backups.restic.hold("restore")
    coordinator.start_restore(SNAPSHOT, backups.tmp / "first")
    wait_for(lambda: _status(coordinator).files_done == 100)
    with pytest.raises(ConflictError, match="A restore is already running"):
        coordinator.start_restore(SNAPSHOT, backups.tmp / "second")

    stop(coordinator)

    stopped = _status(coordinator)
    assert (stopped.outcome, stopped.fraction) == ("stopped", 0.25), "it says how far it got"
    assert backups.restic.stopped("restore") == 1


def test_a_scheduled_backup_runs_during_a_restore_and_the_weekly_prune_waits(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    """restore's shared lock lets a backup in, but forget, prune and check
    need restic's exclusive lock, so they wait for the next run after it."""
    restic = backups.restic
    pruned = NOW - timedelta(days=8)
    check = CheckResult(at=pruned, ok=True)
    backups.store.save(
        BackupState(repository=str(backups.storage), last_prune=pruned, last_check=check)
    )
    release = restic.hold("restore")
    coordinator.start_restore(SNAPSHOT, backups.tmp / "restored")
    wait_for(lambda: restic.ran("restore") == 1)

    assert coordinator.start_if_due()
    coordinator.join(timeout=10)
    during = [name for name in restic.operations if name not in ("snapshots", "restore")]
    release.set()
    coordinator.join_restore(timeout=10)
    coordinator.run_now()
    coordinator.join(timeout=10)

    assert during == ["back_up"]
    assert (restic.ran("back_up"), restic.ran("prune"), restic.ran("check")) == (2, 1, 1)
    assert coordinator.history()[1].run.outcome == "succeeded"


def test_a_restore_waits_for_maintenance_already_underway(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    restic = backups.restic
    release = restic.hold("forget")
    coordinator.run_now()
    try:
        wait_for(lambda: restic.ran("forget") == 1)
        coordinator.start_restore(SNAPSHOT, backups.tmp / "restored")
        assert coordinator.restoring
    finally:
        release.set()
        coordinator.join(timeout=10)
        coordinator.join_restore(timeout=10)
        coordinator.stop()

    assert restic.operations.index("restore") > restic.operations.index("check")
