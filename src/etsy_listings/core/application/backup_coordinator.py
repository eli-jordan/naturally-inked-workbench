from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Literal

from etsy_listings.core.application.backup_overview import (
    BackupFacts,
    BackupOverview,
    HistoryEntry,
    RepositoryReading,
    RunningBackup,
    backup_overview,
    history,
    last_success,
    next_due,
)
from etsy_listings.core.application.backup_provisioning import (
    BackupsSetUpError,
    Connected,
    DestinationCopy,
    NewRepository,
)
from etsy_listings.core.application.backup_repository import (
    THIS_MACHINE,
    BackupEnvironment,
    backup_settings,
    has_repository,
    stored_password,
)
from etsy_listings.core.application.backup_restore import (
    PreparedRestore,
    RestoreStatus,
    prepare_restore,
)
from etsy_listings.core.application.backup_run import BackupProgress, BackupRunner
from etsy_listings.core.application.backup_setup import (
    BackupSetUp,
    Replacement,
    replace_missing_repository,
    set_up_backup,
    set_up_source,
)
from etsy_listings.core.application.job_gate import JobGate
from etsy_listings.core.backup.destinations import RepairResult
from etsy_listings.core.backup.repository import ResticCancelledError, RestoreProgress, Snapshot
from etsy_listings.core.backup.state import BackupState, RunRecord
from etsy_listings.core.config.settings import BackupSettings
from etsy_listings.core.errors import ConflictError, MissingError, UserFacingError
from etsy_listings.core.workspace.workspace import Workspace

logger = logging.getLogger(__name__)

CHECK_EVERY = 300.0
"""Seconds between the scheduler's checks: each reads the snapshots, so a
backup starts at most five minutes after it falls due."""


class BackupCoordinator:
    def __init__(
        self,
        workspace: Workspace,
        *,
        gate: JobGate | None,
        environment: BackupEnvironment | None = None,
        check_every: float = CHECK_EVERY,
    ) -> None:
        self._workspace = workspace
        self._gate = gate
        self._env = environment or THIS_MACHINE
        self._check_every = check_every
        self._lock = threading.Lock()
        self._maintenance_lock = threading.Lock()
        self._running: RunningBackup | None = None
        self._reading: tuple[Path, datetime, RepositoryReading] | None = None
        """The last snapshot read, its repository and time, so a status poll
        does not start restic each time; refreshed by every check and
        operation, and once a run has finished since."""
        self._worker: threading.Thread | None = None
        self._scheduler: threading.Thread | None = None
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._cancel = threading.Event()
        self._restore: RestoreStatus | None = None
        """The latest restore since start-up, kept once it ends so the page
        can say where the files are."""
        self._restorer: threading.Thread | None = None
        self._stop_restore = threading.Event()

    def start(self) -> None:
        self._scheduler = threading.Thread(target=self._schedule, name="backup-scheduler")
        self._scheduler.daemon = True
        self._scheduler.start()

    def stop(self) -> None:
        with self._lock:
            # Under the lock, so no worker starts after this reads it.
            self._stopping.set()
            worker, restorer = self._worker, self._restorer
        self._cancel.set()
        self._stop_restore.set()
        self._wake.set()
        for thread in (self._scheduler, worker, restorer):
            if thread is not None:
                thread.join()

    def wake(self) -> None:
        self._wake.set()

    def join(self, timeout: float | None = None) -> None:
        worker = self._worker
        if worker is not None:
            worker.join(timeout)

    def _schedule(self) -> None:
        while not self._stopping.is_set():
            try:
                self.start_if_due()
            except Exception:
                # A defect in one check must not end the schedule for good.
                logger.exception("backup scheduler check failed")
            self._wake.wait(self._check_every)
            self._wake.clear()

    def start_if_due(self) -> bool:
        settings = self._settings()
        if settings is None or self._stopping.is_set() or self.running is not None:
            return False
        reading = self._refresh(settings)
        if reading.missing:
            return False
        runs = self._runs(settings)
        due = next_due(settings, _known_success(reading, runs), runs, self._env.now())
        if self._env.now() < due:
            return False
        try:
            self._start_backup()
        except ConflictError:
            return False
        return True

    def run_now(self) -> None:
        settings = backup_settings(self._workspace)
        if self._refresh(settings).missing:
            raise ConflictError(f"Backup repository not found at {settings.repository}.")
        self._start_backup()

    def set_up(self, answers: BackupSetUp) -> Connected | None:
        if self._settings() is not None:
            raise BackupsSetUpError
        source = set_up_source(self._workspace, answers)
        run = partial(set_up_backup, self._workspace, answers, source, self._env)
        if not isinstance(source, DestinationCopy):
            self._start_backup(run)
            return None
        with self._claimed("connect", source.copies[0]):
            connected = run(trying=self._connecting_from)
        self.wake()
        return connected

    def _connecting_from(self, source: Path) -> None:
        with self._lock:
            if self._running is not None:
                self._running = self._running.model_copy(update={"destination": str(source)})

    def create_repository(self, answers: Replacement) -> None:
        self._start_backup(
            lambda: replace_missing_repository(self._workspace, NewRepository(), answers, self._env)
        )

    def connect(self, source: Path, answers: Replacement) -> None:
        with self._claimed("connect", None):
            replace_missing_repository(
                self._workspace, DestinationCopy((source,)), answers, self._env
            )
        self.wake()

    def repair(self, destination: Path) -> RepairResult:
        with self._claimed("repair", destination):
            return BackupRunner(self._workspace, self._env).repair(destination)

    @property
    def running(self) -> RunningBackup | None:
        with self._lock:
            return self._running

    def _claim(
        self, operation: Literal["backup", "repair", "connect"], destination: Path | None
    ) -> None:
        with self._lock:
            self._refuse_while_stopping()
            if self._running is not None:
                raise ConflictError(
                    f"A {self._running.operation} is already running; try again when it ends."
                )
            self._running = RunningBackup(
                operation=operation,
                started_at=self._env.now(),
                step="starting" if operation == "backup" else "copying",
                destination=None if destination is None else str(destination),
            )

    def _refuse_while_stopping(self) -> None:
        if self._stopping.is_set():
            raise ConflictError("The app is shutting down.")

    @contextmanager
    def _claimed(
        self, operation: Literal["repair", "connect"], destination: Path | None
    ) -> Iterator[None]:
        self._claim(operation, destination)
        try:
            yield
        finally:
            self._release()

    def _release(self) -> None:
        try:
            if not self._stopping.is_set() and (settings := self._settings()) is not None:
                self._refresh(settings)
        finally:
            with self._lock:
                self._running = None

    def _start_backup(self, prepare: Callable[[], object] = lambda: None) -> None:
        self._claim("backup", None)
        try:
            prepare()
            with self._lock:
                self._refuse_while_stopping()
                worker = threading.Thread(target=self._back_up, name="backup-run", daemon=True)
                worker.start()
                self._worker = worker
        except BaseException:
            self._release()
            raise

    def _back_up(self) -> None:
        try:
            BackupRunner(self._workspace, self._env).run(
                gate=self._gate,
                progress=self._heard,
                cancel=self._cancel,
                maintenance=self._maintenance,
            )
        finally:
            self._release()

    def _heard(self, progress: BackupProgress) -> None:
        with self._lock:
            running = self._running
            if running is None:
                return
            waiting = progress.step == "waiting"
            since = (running.waiting_since or self._env.now()) if waiting else None
            self._running = running.model_copy(update=vars(progress) | {"waiting_since": since})

    @property
    def restoring(self) -> bool:
        with self._lock:
            return self._restore is not None and self._restore.outcome == "running"

    @contextmanager
    def _maintenance(self) -> Iterator[bool]:
        acquired = self._maintenance_lock.acquire(blocking=False)
        try:
            yield acquired and not self.restoring
        finally:
            if acquired:
                self._maintenance_lock.release()

    def start_restore(self, snapshot: str, target: Path) -> None:
        prepared = prepare_restore(self._workspace, snapshot, target, self._env)
        with self._lock:
            self._refuse_while_stopping()
            if self._restore is not None and self._restore.outcome == "running":
                raise ConflictError("A restore is already running; stop it or wait for it to end.")
            self._restore = RestoreStatus(
                snapshot_id=prepared.snapshot.id,
                snapshot_time=prepared.snapshot.time,
                target=str(prepared.target),
                started_at=self._env.now(),
            )
            self._stop_restore = stop = threading.Event()
            self._restorer = threading.Thread(
                target=self._run_restore,
                args=(prepared, stop),
                name="backup-restore",
                daemon=True,
            )
            self._restorer.start()

    def stop_restore(self) -> None:
        with self._lock:
            self._stop_restore.set()
            restorer = self._restorer
        if restorer is not None:
            restorer.join()

    def join_restore(self, timeout: float | None = None) -> None:
        restorer = self._restorer
        if restorer is not None:
            restorer.join(timeout)

    def _run_restore(self, prepared: PreparedRestore, stop: threading.Event) -> None:
        update: dict[str, object] = {"outcome": "succeeded"}
        try:
            with self._maintenance_lock:
                prepared.run(progress=self._heard_restore, cancel=stop)
        except ResticCancelledError:
            update = {"outcome": "stopped", "message": "The restore was stopped."}
        except UserFacingError as exc:
            update = {"outcome": "failed", "message": str(exc)}
        except Exception:
            logger.exception("restore failed")
            update = {"outcome": "failed", "message": "The restore failed; see the server log."}
        with self._lock:
            if self._restore is not None:
                update["finished_at"] = self._env.now()
                self._restore = self._restore.model_copy(update=update)

    def _heard_restore(self, figures: RestoreProgress) -> None:
        with self._lock:
            if self._restore is not None:
                self._restore = self._restore.model_copy(update=vars(figures))

    def overview(self) -> BackupOverview:
        settings = self._settings()
        state = BackupState(repository="")
        runs: list[RunRecord] = []
        reading = RepositoryReading(missing=False)
        if settings is not None:
            state = self._env.store.load(settings.repository)
            runs = self._runs(settings)
            reading = self._cached(settings, runs)
        facts = BackupFacts(
            settings,
            state,
            runs,
            reading,
            self.running,
            self._env.now(),
            password_stored=settings is not None and stored_password(self._workspace) is not None,
        )
        with self._lock:
            restoring = self._restore
        return backup_overview(facts).model_copy(update={"restore": restoring})

    def snapshots(self) -> tuple[Snapshot, ...]:
        """Every snapshot restic lists, read afresh, oldest first."""
        reading = self._refresh(backup_settings(self._workspace))
        if reading.snapshots is None:
            raise MissingError(reading.problem or "The backups could not be read.")
        return reading.snapshots

    def history(self) -> list[HistoryEntry]:
        settings = self._settings()
        if settings is None:
            return []
        runs = self._runs(settings)
        snapshots = self._cached(settings, runs).snapshots or ()
        return history(runs, snapshots, settings.retention, self._env.now())

    def _settings(self) -> BackupSettings | None:
        settings = self._workspace.settings_if_readable(skipping="checking the backup schedule")
        return None if settings is None else settings.backup

    def _runs(self, settings: BackupSettings) -> list[RunRecord]:
        return [run for run in self._env.store.runs() if run.repository == str(settings.repository)]

    def _cached(self, settings: BackupSettings, runs: list[RunRecord]) -> RepositoryReading:
        """Stale once a run is recorded: a run's history line lands before
        its own refresh, and its snapshot must be listed with it."""
        cached = self._reading
        newest = runs[-1].finished_at if runs else None
        fresh = cached is not None and (newest is None or newest < cached[1])
        if cached is not None and fresh and cached[0] == settings.repository:
            return cached[2]
        return self._refresh(settings)

    def _refresh(self, settings: BackupSettings) -> RepositoryReading:
        reading = self._read_repository(settings)
        self._reading = (settings.repository, self._env.now(), reading)
        return reading

    def _read_repository(self, settings: BackupSettings) -> RepositoryReading:
        if not has_repository(settings.repository):
            return RepositoryReading(missing=True)
        return RepositoryReading.of(self._workspace, settings, self._env)


def _known_success(reading: RepositoryReading, runs: list[RunRecord]) -> datetime | None:
    """The newest snapshot, or while restic cannot list them (as when the
    service stopping has killed its console), the newest recorded one, so a
    failed read is not taken for "never backed up"."""
    if reading.problem is None:
        return last_success(reading)
    made = (run.started_at for run in runs if run.snapshot_id is not None)
    return max(made, default=None)
