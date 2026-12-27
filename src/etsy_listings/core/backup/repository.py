from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from etsy_listings.core.config.settings import RetentionSettings
from etsy_listings.core.errors import UserFacingError


class ResticError(UserFacingError):
    def __init__(self, message: str, *, exit_code: int | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class WrongPasswordError(ResticError):
    pass


class ResticCancelledError(ResticError):
    pass


@dataclass(frozen=True)
class Snapshot:
    id: str
    short_id: str
    time: datetime
    paths: tuple[str, ...]
    hostname: str
    files: int | None = None
    """Files the backup read, from the snapshot's summary (restic 0.17+)."""
    size: int | None = None
    """Bytes the backup read, from the snapshot's summary."""
    workspace_id: str | None = None
    """Every backup the app makes is tagged with it."""


@dataclass(frozen=True)
class BackupFigures:
    files_done: int
    files_total: int | None = None


BackupListener = Callable[[BackupFigures], None]


@dataclass(frozen=True)
class BackupSummary:
    snapshot_id: str | None
    data_added: int | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class RestoreProgress:
    fraction: float = 0.0
    bytes_done: int | None = None
    bytes_total: int | None = None
    files_done: int | None = None
    files_total: int | None = None
    seconds_left: int | None = None
    """Estimated from the rate so far; None until there is one."""


class Repository(Protocol):
    def init(self) -> str: ...

    def snapshots(self, *, lock: bool = True) -> tuple[Snapshot, ...]: ...

    def back_up(
        self,
        folder: Path,
        *,
        workspace_id: str,
        excludes: Sequence[str] = (),
        progress: BackupListener | None = None,
    ) -> BackupSummary: ...

    def forget(self, retention: RetentionSettings, *, workspace_id: str) -> None: ...

    def prune(self) -> None: ...

    def check(self) -> None:
        """Raises a :class:`ResticError` naming what is wrong."""

    def restore(
        self,
        snapshot: Snapshot,
        target: Path,
        *,
        progress: Callable[[RestoreProgress], None] | None = None,
    ) -> RestoreProgress: ...

    def verify_password(self) -> None: ...


OpenRepository = Callable[[Path, Path, str, threading.Event | None], Repository]
"""``(binary, folder, password, cancel)``: the repository in ``folder``, run with the
restic at ``binary``, each command stopped once ``cancel`` is set. ``Restic`` is the real
one; tests pass an in-memory one."""
