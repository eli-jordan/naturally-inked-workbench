"""A workspace with backups configured, for the backup operation tests.

:func:`configure_backups` writes the two files every backup test needs: a ``backup:``
block in ``settings.yaml`` naming folders under ``tmp_path``, and the password in the
workspace ``.env``. :class:`Backups` adds the rest one operation works from: the restic
in memory, the user's home and the clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from etsy_listings.core.application import credentials
from etsy_listings.core.application.backup_repository import (
    BackupEnvironment,
    configured_backup,
    create_repository,
)
from etsy_listings.core.application.backup_run import BackupRunner
from etsy_listings.core.backup.state import BackupState, BackupStateStore, DestinationState
from etsy_listings.core.config.secrets import BACKUP_PASSWORD_VAR
from etsy_listings.core.config.settings import BackupSettings
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.restic import InMemoryRestic

PASSWORD = "correct horse battery staple"
"""Long enough for the set-up form's minimum."""
WORKSPACE_ID = "3d6f1a2b-8c4e-4f7a-9b0c-1e2d3f4a5b6c"
"""The workspace ID a block has unless a test asks for none."""
OTHER_ID = "b2c4d6e8-1a3b-4c5d-9e7f-a0b1c2d3e4f5"
NOW = datetime(2026, 11, 23, 9, 0, tzinfo=UTC)


def configure_backups(
    root: Path,
    storage: Path,
    *,
    destinations: Sequence[Path] = (),
    password: str | None = PASSWORD,
    workspace_id: str | None = WORKSPACE_ID,
    **block: object,
) -> Workspace:
    """Replace ``root``'s ``settings.yaml`` with a ``backup:`` block naming
    ``storage``, and its ``.env`` with ``password`` unless that is None; the
    workspace at ``root``. Naming a ``restic_binary`` keeps restic from being
    downloaded; tests that never run restic pass any path. With
    ``workspace_id=None`` the first run writes one, as for a block written by
    hand."""
    settings = BackupSettings.model_validate(
        {"repository": storage, "destinations": destinations, "workspace_id": workspace_id} | block
    )
    saved = {"backup": settings.model_dump(mode="json", exclude_defaults=True)}
    (root / "settings.yaml").write_text(yaml.safe_dump(saved, sort_keys=False), encoding="utf-8")
    if password is not None:
        (root / layout.ENV_FILE).write_text(f"{BACKUP_PASSWORD_VAR}={password}\n", encoding="utf-8")
    return Workspace.discover(root_override=root)


def initialise(workspace: Workspace, home: Path) -> str:
    """Create the configured repository as ``backup init`` does, storing
    :data:`PASSWORD` unless one is stored; its restic id."""
    backup = configured_backup(workspace, env=BackupEnvironment(home=home))
    if backup.password is None:
        credentials.store(workspace.root, credentials.BACKUP_PASSWORD, (PASSWORD,))
    return create_repository(backup, backup.password or PASSWORD)


@dataclass
class Backups:
    """The workspace under ``tmp`` and everything its backups touch, all under ``tmp`` too."""

    workspace: Workspace
    now: datetime = NOW
    restic: InMemoryRestic = field(init=False)

    def __post_init__(self) -> None:
        self.restic = InMemoryRestic(lambda: self.now)

    @property
    def tmp(self) -> Path:
        return self.workspace.root.parent

    @property
    def storage(self) -> Path:
        return self.tmp / "backups"

    @property
    def store(self) -> BackupStateStore:
        return self.environment.store

    @property
    def environment(self) -> BackupEnvironment:
        return BackupEnvironment(self.tmp / "home", self.restic, lambda: self.now)

    def configure(self, storage: Path | None = None, **options: object) -> None:
        """Rewrite the ``backup:`` block; by default :attr:`storage` is the storage folder."""
        named = {"restic_binary": self.tmp / "restic"} | options
        configure_backups(self.workspace.root, storage or self.storage, **named)  # type: ignore[arg-type]  # -- the options configure_backups declares

    def folders(self, *names: str) -> list[Path]:
        """New folders under ``tmp``, made the configured destinations."""
        made = [self.tmp / name for name in names]
        for folder in made:
            folder.mkdir()
        self.configure(destinations=made)
        return made

    def has_repository(self) -> None:
        """The least restic leaves in a storage folder that holds a repository."""
        self.storage.mkdir()
        (self.storage / "config").write_bytes(b"{}")

    @property
    def runner(self) -> BackupRunner:
        """Its monthly check of a destination reads every file, so it always finds a change."""
        return BackupRunner(self.workspace, self.environment, sample=1.0)

    @property
    def state(self) -> BackupState:
        return self.store.load(self.storage)

    def copy_state(self, destination: Path) -> DestinationState:
        return self.state.destinations[str(destination)]


def named_path(template: str, workspace: Workspace) -> Path:
    """``template`` with ``{tmp}`` the test's folder, ``{ws}`` the workspace inside it, and
    ``{WS}`` the workspace in upper case, which Windows treats as the same folder."""
    root = workspace.root
    return Path(
        template.format(tmp=root.parent.as_posix(), ws=root.as_posix(), WS=str(root).upper())
    )


def link_folder(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("this machine does not let tests make symbolic links")
