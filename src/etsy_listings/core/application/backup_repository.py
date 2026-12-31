"""A workspace's configured backup: the facts and folder rules one backup
operation works from, and the repository it opens.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from etsy_listings.core.application import credentials, workspace_settings
from etsy_listings.core.application.refusals import DocumentRevisionConflictError
from etsy_listings.core.backup.binary import ResticBinaries
from etsy_listings.core.backup.repository import OpenRepository, Repository, Snapshot
from etsy_listings.core.backup.restic import Restic
from etsy_listings.core.backup.state import BackupState, BackupStateStore
from etsy_listings.core.clock import utc_now
from etsy_listings.core.config.secrets import Secrets
from etsy_listings.core.config.settings import BackupSettings
from etsy_listings.core.errors import ConflictError, RefusedError, UserFacingError
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

MIN_PASSWORD_LENGTH = 12
"""The set-up form's minimum, applied to ``backup init`` too."""


def backup_off(settings_file: Path) -> ConflictError:
    return ConflictError(
        f"Backups are off: {settings_file} has no backup: block. Add one naming "
        "the repository folder (see docs/features/workspace-backup-20261123/spec.md)."
    )


LIVE_WORKSPACE = "That's your live workspace. Choose a new, empty folder."
"""The restore dialog's words (interactions, *Restore*)."""


class ResticNotInstalledError(UserFacingError):
    pass


def inside(path: Path, folder: Path) -> bool:
    return path.resolve().is_relative_to(folder.resolve())


def overlaps(first: Path, second: Path) -> bool:
    return inside(first, second) or inside(second, first)


def seller_today(now: datetime) -> date:
    return now.astimezone().date()


def holds_files(folder: Path) -> bool:
    return folder.exists() and (not folder.is_dir() or any(folder.iterdir()))


def has_repository(folder: Path) -> bool:
    """Runs no restic."""
    return (folder / "config").is_file()


def check_backup_paths(
    workspace: Workspace, repository: Path | None, destinations: Sequence[Path]
) -> None:
    """Keep the backup output outside the workspace and each other."""
    if repository is not None and not repository.is_absolute():
        raise RefusedError(f"{repository} is not a full backup storage folder path.")
    folders = destinations if repository is None else (repository, *destinations)
    separate = [workspace.root, *(path for path in folders if path.is_absolute())]
    for index, folder in enumerate(separate):
        for other in separate[:index]:
            if overlaps(folder, other):
                raise RefusedError(f"{folder} overlaps {other}. Choose separate folders.")


def check_new_storage(folder: Path, password: str) -> None:
    refuse_short_password(password)
    refuse_full_storage(folder)


def refuse_short_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH or not password.strip():
        raise RefusedError(
            f"The backup password must be at least {MIN_PASSWORD_LENGTH} characters."
        )


def refuse_full_storage(folder: Path) -> None:
    if holds_files(folder):
        raise ConflictError(f"{folder} already holds files. Choose an empty or new folder.")


@dataclass(frozen=True)
class BackupEnvironment:
    """The machine a backup runs on; tests give another."""

    home: Path | None = None
    restic: OpenRepository | None = None
    now: Callable[[], datetime] = utc_now

    @property
    def binaries(self) -> ResticBinaries:
        return ResticBinaries(home=self.home)

    @property
    def store(self) -> BackupStateStore:
        return BackupStateStore(self.home)


THIS_MACHINE = BackupEnvironment()


@dataclass(frozen=True)
class ConfiguredBackup:
    workspace: Path
    settings: BackupSettings
    """Its ``repository`` is the storage folder this operation uses."""
    secrets: Secrets
    env: BackupEnvironment

    @property
    def storage(self) -> Path:
        return self.settings.repository

    @property
    def destinations(self) -> tuple[Path, ...]:
        return self.settings.destinations

    @property
    def workspace_id(self) -> str:
        if self.settings.workspace_id is None:
            raise ConflictError(
                f"{self.workspace / layout.SETTINGS_FILE} has no backup.workspace_id. Run "
                "`naturally-inked-workbench backup run` or `backup init` to write one."
            )
        return self.settings.workspace_id

    @property
    def password(self) -> str | None:
        return self.secrets.backup_password

    @property
    def env_file(self) -> Path:
        return self.secrets.env_file

    @property
    def present(self) -> bool:
        return has_repository(self.storage)

    def state(self) -> BackupState:
        return self.env.store.load(self.storage)

    def check_new_storage(self, password: str) -> None:
        check_new_storage(self.storage, password)

    def check_restore_target(self, target: Path, *, now: BackupSettings | None = None) -> Path:
        if not target.is_absolute():
            raise RefusedError(f"{target} is not a full path. Name the folder from its drive.")
        target = target.resolve()
        if target == self.workspace.resolve():
            raise ConflictError(LIVE_WORKSPACE)
        if inside(target, self.workspace):
            raise ConflictError(
                f"{target} is inside your live workspace. Choose a new, empty folder outside it."
            )
        if inside(target, self.storage):
            raise ConflictError(f"{target} is in the backup storage folder. Choose another.")
        if any(inside(target, folder) for folder in self._protected(now)):
            raise ConflictError(f"{target} is in a backup destination. Choose another folder.")
        if holds_files(target):
            raise ConflictError(
                f"{target} already holds files. Choose a new, empty folder, or delete what a "
                "stopped restore left there."
            )
        return target

    def _protected(self, now: BackupSettings | None) -> tuple[Path, ...]:
        if now is None:
            return self.destinations
        return (*self.destinations, now.repository, *now.destinations)

    def open(
        self,
        *,
        folder: Path | None = None,
        password: str | None = None,
        install: bool = False,
        cancel: threading.Event | None = None,
    ) -> Repository:
        password = password or self.secrets.require_backup_password()
        find = self.env.binaries.ensure if install else self.env.binaries.locate
        binary = find(self.settings.restic_binary)
        if binary is None:
            raise ResticNotInstalledError(
                "restic is not installed yet. `naturally-inked-workbench backup init` "
                "downloads the "
                "pinned release, or name one in settings.yaml as backup.restic_binary."
            )
        return (self.env.restic or Restic)(binary, folder or self.storage, password, cancel)


def configured_backup(
    workspace: Workspace,
    settings: BackupSettings | None = None,
    env: BackupEnvironment = THIS_MACHINE,
) -> ConfiguredBackup:
    if settings is None:
        settings = backup_settings(workspace)
    check_backup_paths(workspace, settings.repository, settings.destinations)
    return ConfiguredBackup(
        workspace.root, settings, Secrets.load(workspace.root / layout.ENV_FILE), env
    )


def backup_settings(workspace: Workspace) -> BackupSettings:
    settings = workspace.capture_settings().backup
    if settings is None:
        raise backup_off(workspace.settings_file())
    return settings


def new_workspace_id() -> str:
    return str(uuid.uuid4())


SEVERAL_WORKSPACES = (
    "This backup holds snapshots from more than one workspace, so this workspace "
    "starts its own retention."
)


@dataclass(frozen=True)
class WorkspaceId:
    value: str
    notice: str | None = None
    """Set when the repository's snapshots name several workspaces, so a new
    ID was made instead of adopting one."""


def workspace_id_for(snapshots: Sequence[Snapshot]) -> WorkspaceId:
    found = {snapshot.workspace_id for snapshot in snapshots} - {None}
    if len(found) == 1:
        (only,) = found
        assert only is not None
        return WorkspaceId(only)
    return WorkspaceId(new_workspace_id(), SEVERAL_WORKSPACES if found else None)


def ensure_workspace_id(workspace: Workspace, snapshots: Sequence[Snapshot] = ()) -> WorkspaceId:
    chosen = workspace_id_for(snapshots)
    for _ in range(3):
        current = workspace_settings.read_settings(workspace)
        backup = current.model.backup
        if backup is None:
            raise backup_off(workspace.settings_file())
        if backup.workspace_id is not None:
            return WorkspaceId(backup.workspace_id)
        try:
            workspace_settings.edit_settings(
                workspace,
                expected_revision=current.revision,
                changes={workspace_settings.BACKUP_WORKSPACE_ID: chosen.value},
                editable=(workspace_settings.BACKUP_WORKSPACE_ID,),
            )
        except DocumentRevisionConflictError:
            continue
        return chosen
    raise DocumentRevisionConflictError(layout.SETTINGS_FILE)


def stored_password(workspace: Workspace) -> str | None:
    """The password this machine has, without resolving the configuration."""
    return credentials.stored(workspace.root, credentials.BACKUP_PASSWORD.variables[0])


def create_repository(backup: ConfiguredBackup, password: str) -> str:
    backup.check_new_storage(password)
    return backup.open(password=password, install=True).init()
