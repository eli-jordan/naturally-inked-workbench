"""One backup run (workspace-backup spec, *Backup run*) against the in-memory
repository, so the gate, the step order, the weekly prune and the state and
history files are observable without restic.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.backup_run import BackupProgress
from etsy_listings.core.application.job_gate import JobGate
from etsy_listings.core.backup.repository import ResticError
from etsy_listings.core.backup.state import CheckResult, CopyRecord, RunRecord
from etsy_listings.core.config.secrets import BACKUP_PASSWORD_VAR
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.ai_runs import wait_for
from tests.support.backups import NOW, Backups
from tests.support.repository_files import FakeRepository, files
from tests.support.restic import snapshot_id

WEEKLY = ["back_up", "forget", "prune", "check"]
"""A run with the weekly prune due."""


pytestmark = pytest.mark.usefixtures("no_ambient_backup")


@pytest.fixture
def backups(workspace: Workspace) -> Backups:
    backups = Backups(workspace)
    backups.configure()
    return backups


@pytest.fixture
def repository(backups: Backups) -> FakeRepository:
    """The backup storage folder's files; the repository itself is in memory."""
    local = FakeRepository(backups.storage)
    local.backup("first")
    return local


def test_a_run_snapshots_the_database_then_pauses_jobs_only_for_the_backup(
    backups: Backups,
) -> None:
    database, snapshot = backups.workspace.state_db_file(), backups.workspace.state_snapshot_file()
    save = "INSERT INTO meta (key, value) VALUES (?, 'saved')"
    with state_db(backups.workspace).write() as conn:
        conn.execute(save, ("before the reader",))
    gate = JobGate()
    at_start: list[tuple[str, bool, bool]] = []
    backups.restic.on_start = lambda name: at_start.append((name, gate.paused, snapshot.is_file()))
    backups.restic.warnings = ("C:\\workspace\\runs.db: The process cannot access the file",)
    backups.restic.data_added = 41_000_000

    # Another connection's open read keeps the second row in the write-ahead log.
    with closing(sqlite3.connect(database, isolation_level=None)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT value FROM meta").fetchall()
        with state_db(backups.workspace).write() as conn:
            conn.execute(save, ("during the read",))
        record = backups.runner.run(gate=gate)

    assert at_start == [(name, name == "back_up", True) for name in WEEKLY]
    assert not gate.paused
    assert record == RunRecord(
        repository=str(backups.storage),
        started_at=NOW,
        finished_at=NOW,
        outcome="succeeded",
        snapshot_id=snapshot_id(1),
        warnings=backups.restic.warnings,
        data_added=41_000_000,
    )
    assert [path.name for path in snapshot.parent.glob(f"*{snapshot.name}*")] == [snapshot.name]
    with closing(sqlite3.connect(snapshot)) as copied:
        saved = {key for (key,) in copied.execute("SELECT key FROM meta WHERE value = 'saved'")}
    assert saved == {"before the reader", "during the read"}


def _locked(backups: Backups) -> None:
    error = ResticError("restic: repository is already locked by PID 7")
    backups.restic.fail("back_up", error)


def _damaged(backups: Backups) -> None:
    backups.restic.fail("check", ResticError("restic: pack 5f2b: not referenced in any index"))


def _no_password(backups: Backups) -> None:
    (backups.workspace.root / layout.ENV_FILE).unlink()


def _storage_in_the_workspace(backups: Backups) -> None:
    backups.configure(backups.workspace.root / "backups")


def _corrupt_state_db(backups: Backups) -> None:
    database = backups.workspace.state_db_file()
    database.parent.mkdir(parents=True, exist_ok=True)
    database.write_bytes(b"corrupt state database")


@pytest.mark.parametrize(
    ("problem", "failed_step", "message", "ran"),
    [
        (_no_password, "starting", BACKUP_PASSWORD_VAR, []),
        (_storage_in_the_workspace, "starting", "overlaps", []),
        (_corrupt_state_db, "backing_up", "", []),
        (_locked, "backing_up", "already locked", WEEKLY[:1]),
        (_damaged, "checking", "not referenced", WEEKLY),
    ],
)
def test_a_problem_fails_the_run_resumes_jobs_and_is_recorded(
    backups: Backups,
    problem: Callable[[Backups], None],
    failed_step: str,
    message: str,
    ran: list[str],
) -> None:
    problem(backups)
    gate = JobGate()

    record = backups.runner.run(gate=gate)

    assert (record.outcome, record.failed_step) == ("failed", failed_step)
    assert message in (record.message or "")
    assert record.snapshot_id == (snapshot_id(1) if ran == WEEKLY else None)
    assert backups.restic.operations == ran
    assert not gate.paused
    assert backups.store.runs() == [record]
    failed = CheckResult(at=NOW, ok=False, message=record.message)
    assert backups.state.last_check == (failed if problem is _damaged else None)


def test_prune_and_check_run_only_once_7_days_have_passed(backups: Backups) -> None:
    ran = []
    for later in (timedelta(0), timedelta(days=6, hours=23), timedelta(days=7)):
        backups.now = NOW + later
        backups.runner.run()
        ran.append((backups.restic.ran("prune"), backups.restic.ran("check")))

    assert ran == [(1, 1), (1, 1), (2, 2)]
    assert backups.state.last_prune == backups.now
    assert backups.state.last_check == CheckResult(at=backups.now, ok=True)
    assert not backups.workspace.state_snapshot_file().exists(), "there is no state.db to copy"


def test_the_run_waits_for_work_in_flight_and_reports_each_step(backups: Backups) -> None:
    gate = JobGate()
    ticket = gate.admit("deploy plan")
    assert ticket is not None
    heard: list[BackupProgress] = []
    run = backups.runner.run
    worker = threading.Thread(target=lambda: run(gate=gate, progress=heard.append))
    worker.start()
    wait_for(lambda: bool(heard))

    assert heard == [BackupProgress("waiting", waiting_for="deploy plan")]
    assert backups.restic.operations == []
    ticket.release()
    worker.join(timeout=5)
    assert heard[1:] == [
        BackupProgress("backing_up"),
        BackupProgress("backing_up", files_done=5, files_total=10),
        BackupProgress("forgetting"),
        BackupProgress("pruning"),
        BackupProgress("checking"),
    ]


def test_shutdown_while_waiting_ends_the_run_without_backing_up(backups: Backups) -> None:
    gate = JobGate()
    gate.admit("AI run")
    gate.stop()

    record = backups.runner.run(gate=gate)

    assert (record.outcome, record.failed_step) == ("stopped", "waiting")
    assert backups.restic.operations == []
    assert backups.store.runs() == [record]


@pytest.mark.parametrize(("operation", "step"), [("back_up", "backing_up"), ("check", "checking")])
def test_cancelling_part_way_stops_restic_and_resumes_jobs(
    backups: Backups, operation: str, step: str
) -> None:
    """A check that was stopped found nothing wrong, so it is not recorded as a failed one."""
    gate = JobGate()
    cancel = threading.Event()
    backups.restic.hold(operation)

    def cancel_once_started(name: str) -> None:
        if name == operation:
            cancel.set()

    backups.restic.on_start = cancel_once_started
    record = backups.runner.run(gate=gate, cancel=cancel)

    assert (record.outcome, record.failed_step) == ("stopped", step)
    assert backups.restic.stopped(operation) == 1
    assert not gate.paused
    assert backups.state.last_check is None


# ---------------------------------------------------------- the destinations


def test_each_destination_is_copied_after_jobs_resume_and_an_unreachable_one_is_skipped(
    backups: Backups, repository: FakeRepository
) -> None:
    icloud, nas, usb = backups.folders("icloud", "nas", "usb")
    nas.rmdir()
    gate = JobGate()
    heard: list[BackupProgress] = []

    def hear(progress: BackupProgress) -> None:
        if progress.step in ("copying", "checking_copy"):
            assert not gate.paused
            heard.append(progress)

    record = backups.runner.run(gate=gate, progress=hear)

    whole = files(repository.root)
    unreachable = backups.copy_state(nas)
    assert record.outcome == "succeeded"
    assert record.copies == (
        CopyRecord(destination=str(icloud), outcome="copied"),
        CopyRecord(destination=str(nas), outcome="unreachable", message=unreachable.problem),
        CopyRecord(destination=str(usb), outcome="copied"),
    )
    assert files(icloud) == files(usb) == whole
    assert backups.copy_state(icloud).last_copy == NOW
    assert str(nas) in (unreachable.problem or "")
    assert unreachable.last_copy is None

    def copying(folder: Path) -> list[BackupProgress]:
        return [
            BackupProgress("copying", destination=str(folder)),
            *(
                BackupProgress(
                    "copying", files_done=done, files_total=len(whole), destination=str(folder)
                )
                for done in range(len(whole) + 1)
            ),
            BackupProgress("checking_copy", destination=str(folder)),
        ]

    assert heard == [
        *copying(icloud),
        BackupProgress("copying", destination=str(nas)),
        *copying(usb),
    ]


def test_the_next_run_rechecks_damage_before_copying(
    backups: Backups, repository: FakeRepository
) -> None:
    (cloud,) = backups.folders("cloud")
    _damaged(backups)
    backups.runner.run()
    backups.now += timedelta(hours=12)

    record = backups.runner.run()

    assert (backups.restic.ran("prune"), backups.restic.ran("check")) == (1, 2)
    assert (record.outcome, record.failed_step) == ("failed", "checking")
    assert files(cloud) == {}


def test_each_destination_is_checked_once_30_days_have_passed(
    backups: Backups, repository: FakeRepository
) -> None:
    (cloud,) = backups.folders("cloud")
    checks = []
    for later in (timedelta(0), timedelta(days=29, hours=23), timedelta(days=30)):
        backups.now = NOW + later
        backups.runner.run()
        checks.append(backups.copy_state(cloud).last_check)

    first = CheckResult(at=NOW, ok=True)
    assert checks == [first, first, CheckResult(at=backups.now, ok=True)]


def test_a_change_the_check_found_stops_copying_until_the_destination_is_repaired(
    backups: Backups, repository: FakeRepository
) -> None:
    (cloud,) = backups.folders("cloud")
    [pack] = [name for name in files(repository.root) if name.startswith("data/")]
    backups.runner.run()
    (cloud / pack).write_bytes((cloud / pack).read_bytes().upper())
    backups.now += timedelta(days=30)

    found, stopped = backups.runner.run(), backups.runner.run()
    changed = backups.copy_state(cloud).changed
    repair = backups.runner.repair(cloud)

    assert [run.copies[0].outcome for run in (found, stopped)] == ["copied", "changed"]
    assert [file.name for file in changed] == [pack]
    assert repair.moved == (pack,)
    repaired = backups.copy_state(cloud)
    assert (repaired.changed, repaired.unexpected, repaired.last_copy) == ((), (), backups.now)
    assert files(cloud) == files(repository.root)


def test_a_damaged_local_file_fails_the_run_as_a_failed_check(
    backups: Backups, repository: FakeRepository
) -> None:
    backups.folders("cloud")
    pack, _, _ = repository.backup("second")
    (repository.root / pack).write_bytes(b"pack:bit rot")

    record = backups.runner.run()

    assert (record.outcome, record.failed_step) == ("failed", "copying")
    assert pack in (record.message or "")
    assert backups.state.last_check == CheckResult(at=NOW, ok=False, message=record.message)


def test_stopping_while_copying_records_the_run_as_stopped(
    backups: Backups, repository: FakeRepository
) -> None:
    _, nas = backups.folders("icloud", "nas")
    cancel = threading.Event()

    def stop_when_copying(progress: BackupProgress) -> None:
        if progress.step == "copying":
            cancel.set()

    record = backups.runner.run(progress=stop_when_copying, cancel=cancel)

    assert (record.outcome, record.failed_step) == ("stopped", "copying")
    assert [copy.outcome for copy in record.copies] == ["stopped"]
    assert files(nas) == {}
