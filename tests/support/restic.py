"""An in-memory restic repository for behaviour tests: the second adapter at
``core/backup/repository.py``'s seam.

Pass an :class:`InMemoryRestic` wherever the application takes ``restic=``. Every
repository it opens shares its snapshots, so a scheduler, a restore and a status read see
one repository, as they would on disk. How the real restic spells any of this is
``tests/core/unit/test_restic_runner.py``'s, and what its ``forget`` keeps is
``tests/core/behaviour/test_backup_run_restic.py``'s.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from etsy_listings.core.backup.repository import (
    BackupFigures,
    BackupSummary,
    Repository,
    ResticCancelledError,
    ResticError,
    RestoreProgress,
    Snapshot,
    WrongPasswordError,
)
from etsy_listings.core.config.settings import RetentionSettings

HOLD_LIMIT_SECONDS = 30.0
"""A held operation that nobody releases or stops goes on after this, so a
broken test fails instead of hanging."""

QUARTER_RESTORED = RestoreProgress(0.25, 2_000_000, 8_000_000, 100, 400, seconds_left=180)
WHOLE_RESTORE = RestoreProgress(1.0, 8_000_000, 8_000_000, 400, 400, seconds_left=0)


def snapshot_id(number: int) -> str:
    """The id of the ``number``-th snapshot, counting from 1."""
    return f"{number:064x}"


class InMemoryRestic:
    """Opens repositories that live in memory; ``now`` dates each backup.

    Operations are named as the interface names them: ``init``, ``snapshots``, ``back_up``,
    ``forget``, ``prune``, ``check``, ``restore`` and ``verify_password``.
    """

    def __init__(self, now: Callable[[], datetime]) -> None:
        self.now = now
        self.snapshots: list[Snapshot] = []
        self.password: str | None = None
        """When set, opening with any other password fails as restic does."""
        self.warnings: tuple[str, ...] = ()
        """Files the next backups could not read; they still complete."""
        self.data_added: int | None = None
        self.on_start: Callable[[str], None] | None = None
        """Told each operation's name as it starts."""
        self.on_restore: Callable[[Path], None] | None = None
        """Fills the target of a restore."""
        self.operations: list[str] = []
        self.forgotten: list[tuple[RetentionSettings, str]] = []
        """What each ``forget`` was asked to keep, and of which workspace. It removes nothing."""
        self.reads_without_lock = 0
        self._failing: dict[str, ResticError] = {}
        self._holds: dict[str, threading.Event] = {}
        self._stopped: list[str] = []
        self._lock = threading.Lock()

    def __call__(
        self, binary: Path, folder: Path, password: str, cancel: threading.Event | None = None
    ) -> Repository:
        return _Repository(self, folder, password, cancel)

    def add_snapshot(self, at: datetime, workspace_id: str | None = None) -> str:
        """A snapshot made at ``at``: by hand, so untagged, without a ``workspace_id``."""
        with self._lock:
            identity = snapshot_id(len(self.snapshots) + 1)
            paths = ("/workspace",)
            self.snapshots.append(
                Snapshot(identity, identity[:8], at, paths, "pc", workspace_id=workspace_id)
            )
            return identity

    def fail(self, operation: str, error: ResticError) -> None:
        """Make ``operation`` fail with ``error``."""
        self._failing[operation] = error

    def hold(self, operation: str) -> threading.Event:
        """Keep ``operation`` running once it has reported its first
        figures, until the returned event is set or it is stopped."""
        release = threading.Event()
        self._holds[operation] = release
        return release

    def ran(self, operation: str) -> int:
        with self._lock:
            return self.operations.count(operation)

    def stopped(self, operation: str) -> int:
        """How many of ``operation``'s runs were stopped part way."""
        with self._lock:
            return self._stopped.count(operation)

    # --------------------------------------------------- for _Repository

    def start(self, operation: str, password: str, cancel: threading.Event | None) -> None:
        if cancel is not None and cancel.is_set():
            raise ResticCancelledError(f"{operation} was stopped before it started")
        with self._lock:
            self.operations.append(operation)
        if self.on_start is not None:
            self.on_start(operation)
        if self.password is not None and password != self.password:
            raise WrongPasswordError("restic: Fatal: wrong password or no key found", exit_code=12)
        if operation in self._failing:
            raise self._failing[operation]

    def wait_if_held(self, operation: str, cancel: threading.Event | None) -> None:
        release = self._holds.get(operation)
        if release is None:
            return
        deadline = time.monotonic() + HOLD_LIMIT_SECONDS
        while not release.wait(0.01) and time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                with self._lock:
                    self._stopped.append(operation)
                raise ResticCancelledError(f"{operation} was stopped")


@dataclass(frozen=True)
class _Repository:
    restic: InMemoryRestic
    path: Path
    password: str
    cancel: threading.Event | None

    def _run(self, operation: str) -> None:
        self._start(operation)
        self._hold(operation)

    def _start(self, operation: str) -> None:
        self.restic.start(operation, self.password, self.cancel)

    def _hold(self, operation: str) -> None:
        self.restic.wait_if_held(operation, self.cancel)

    def init(self) -> str:
        """Writes restic's ``config`` into the folder opened, which may not
        be the configured one."""
        self._run("init")
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / "config").write_bytes(b"{}")
        return "f00d"

    def snapshots(self, *, lock: bool = True) -> tuple[Snapshot, ...]:
        self._run("snapshots")
        self.restic.reads_without_lock += not lock
        return tuple(self.restic.snapshots)

    def back_up(
        self,
        folder: Path,
        *,
        workspace_id: str,
        excludes: Sequence[str] = (),
        progress: Callable[[BackupFigures], None] | None = None,
    ) -> BackupSummary:
        self._start("back_up")
        if progress is not None:
            progress(BackupFigures(5, 10))
        self._hold("back_up")
        made = self.restic.add_snapshot(self.restic.now(), workspace_id)
        return BackupSummary(made, self.restic.data_added, self.restic.warnings)

    def forget(self, retention: RetentionSettings, *, workspace_id: str) -> None:
        self._run("forget")
        self.restic.forgotten.append((retention, workspace_id))

    def prune(self) -> None:
        self._run("prune")

    def check(self) -> None:
        self._run("check")

    def restore(
        self,
        snapshot: Snapshot,
        target: Path,
        *,
        progress: Callable[[RestoreProgress], None] | None = None,
    ) -> RestoreProgress:
        """A held restore reports a quarter of its figures before it waits."""
        told = progress or (lambda _: None)
        self._start("restore")
        told(QUARTER_RESTORED)
        self._hold("restore")
        if self.restic.on_restore is not None:
            self.restic.on_restore(target)
        told(WHOLE_RESTORE)
        return WHOLE_RESTORE

    def verify_password(self) -> None:
        self._run("verify_password")
