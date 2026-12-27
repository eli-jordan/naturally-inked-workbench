"""The server's backup scheduler (workspace-backup spec, *Scope and decisions*,
Scheduling and Manual run), driven by a fake clock: nothing here sleeps for an
interval. The repository is in memory and shared by every open, so the scheduler's own
snapshot reads and its runs can interleave.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from etsy_listings.core.application.backup_coordinator import BackupCoordinator
from etsy_listings.core.application.backup_overview import RETRY_AFTER
from etsy_listings.core.application.backup_provisioning import BackupsSetUpError
from etsy_listings.core.application.backup_setup import BackupSetUp, Replacement
from etsy_listings.core.application.job_gate import JobGate
from etsy_listings.core.backup.repository import ResticError
from etsy_listings.core.backup.state import BackupState, RunRecord
from etsy_listings.core.config.settings import RetentionSettings
from etsy_listings.core.errors import ConflictError
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.ai_runs import wait_for
from tests.support.backups import NOW, PASSWORD, Backups

pytestmark = pytest.mark.usefixtures("no_ambient_backup")


@pytest.fixture
def backups(workspace: Workspace) -> Backups:
    backups = Backups(workspace)
    backups.configure()
    backups.has_repository()
    # The weekly prune is not due, so a run is backup then forget.
    backups.store.save(BackupState(repository=str(backups.storage), last_prune=NOW))
    return backups


@pytest.fixture
def coordinator(backups: Backups) -> BackupCoordinator:
    return BackupCoordinator(backups.workspace, gate=JobGate(), environment=backups.environment)


def _backs_up(coordinator: BackupCoordinator, backups: Backups, *, after: timedelta) -> bool:
    """Whether the scheduler's check ``after`` :data:`NOW` starts a backup, once it has ended."""
    backups.now = NOW + after
    ran = backups.restic.ran("back_up")
    started = coordinator.start_if_due()
    coordinator.join(timeout=10)
    assert started == (backups.restic.ran("back_up") > ran)
    return started


def test_a_backup_is_due_the_saved_interval_after_the_last_success(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    backups.restic.add_snapshot(NOW)

    assert not _backs_up(coordinator, backups, after=timedelta(hours=11, minutes=59))
    assert _backs_up(coordinator, backups, after=timedelta(hours=12))
    assert coordinator.overview().next_due == NOW + timedelta(hours=24)

    assert not _backs_up(coordinator, backups, after=timedelta(hours=17))
    backups.configure(interval_hours=4)
    assert _backs_up(coordinator, backups, after=timedelta(hours=17))


def test_an_overdue_backup_runs_on_start_up(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    backups.restic.add_snapshot(NOW - timedelta(days=2))

    coordinator.start()
    try:
        wait_for(lambda: backups.restic.ran("forget") == 1)
    finally:
        coordinator.stop()

    assert backups.restic.ran("back_up") == 1


def test_nothing_starts_while_a_run_is_in_progress(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    backups.restic.hold("back_up")
    assert coordinator.start_if_due()
    wait_for(lambda: backups.restic.ran("back_up") == 1)

    backups.now += timedelta(days=3)
    assert not coordinator.start_if_due()
    with pytest.raises(ConflictError, match="is already running; try again when it"):
        coordinator.run_now()
    assert coordinator.overview().running is not None

    coordinator.stop()
    assert backups.restic.ran("back_up") == 1
    assert coordinator.overview().running is None


def test_a_failed_run_is_tried_again_an_hour_later_not_at_every_check(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    locked = ResticError("restic: repository is locked", exit_code=11)
    backups.restic.fail("back_up", locked)

    assert _backs_up(coordinator, backups, after=timedelta(0)), "there is no snapshot yet"
    assert not _backs_up(coordinator, backups, after=RETRY_AFTER - timedelta(minutes=1))
    assert _backs_up(coordinator, backups, after=RETRY_AFTER)


def test_an_unreadable_snapshot_list_falls_back_to_the_last_recorded_success(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    """A restic that cannot start (a service being stopped kills its
    console: 0xC0000142) must not read as "never backed up"."""
    assert _backs_up(coordinator, backups, after=timedelta(0))
    unread = ResticError("restic: exit code 3221225794", exit_code=3221225794)
    backups.restic.fail("snapshots", unread)

    assert not _backs_up(coordinator, backups, after=timedelta(hours=1))
    assert _backs_up(coordinator, backups, after=timedelta(hours=12))


def test_back_up_now_runs_before_one_is_due_and_joins_this_repository_s_history(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    backups.restic.add_snapshot(NOW - timedelta(hours=1))
    backups.store.append_run(
        RunRecord(repository="another", started_at=NOW, finished_at=NOW, outcome="failed")
    )

    coordinator.run_now()
    coordinator.join(timeout=10)

    assert backups.restic.ran("back_up") == 1
    assert coordinator.overview().last_success == NOW
    assert [entry.run.repository for entry in coordinator.history()] == [str(backups.storage)]


def test_nothing_runs_while_backups_are_off_or_the_repository_is_missing(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    (backups.storage / "config").unlink()
    assert not coordinator.start_if_due()
    with pytest.raises(ConflictError, match="Backup repository not found"):
        coordinator.run_now()

    backups.workspace.settings_file().write_text("", encoding="utf-8")
    assert not coordinator.start_if_due()
    with pytest.raises(ConflictError, match="Backups are off"):
        coordinator.run_now()
    assert coordinator.history() == []
    assert backups.restic.operations == []


@pytest.mark.parametrize("off", [True, False])
def test_a_schedule_with_nothing_to_back_up_checks_once_each_time_it_is_woken(
    coordinator: BackupCoordinator,
    backups: Backups,
    monkeypatch: pytest.MonkeyPatch,
    *,
    off: bool,
) -> None:
    """Backups off, or the repository missing: the next check waits its full interval."""
    if off:
        backups.workspace.settings_file().write_text("", encoding="utf-8")
    else:
        (backups.storage / "config").unlink()
    checks: list[bool] = []
    check = coordinator.start_if_due
    monkeypatch.setattr(coordinator, "start_if_due", lambda: checks.append(check()))

    coordinator.start()
    try:
        wait_for(lambda: bool(checks))
        coordinator.wake()
        wait_for(lambda: len(checks) > 1)
        time.sleep(0.1)  # long enough for a loop that never waits to check many times
        assert checks == [False, False]
    finally:
        coordinator.stop()
    assert backups.restic.operations == []


def test_nothing_replaces_a_repository_that_is_set_up_and_there(
    coordinator: BackupCoordinator, backups: Backups
) -> None:
    before = backups.workspace.settings_file().read_bytes()
    elsewhere = backups.tmp / "elsewhere"
    answers = Replacement(repository=elsewhere, password=None, expected_revision="any")
    there = "already holds the backup repository"

    with pytest.raises(BackupsSetUpError, match="already set up"):
        coordinator.set_up(BackupSetUp(elsewhere, (), 12, RetentionSettings(), PASSWORD, "any"))
    with pytest.raises(ConflictError, match=there):
        coordinator.create_repository(answers)
    with pytest.raises(ConflictError, match=there):
        coordinator.connect(backups.tmp / "cloud", answers)

    assert backups.workspace.settings_file().read_bytes() == before
    assert not elsewhere.exists()
    assert backups.restic.ran("back_up") == 0
