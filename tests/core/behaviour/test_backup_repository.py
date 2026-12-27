"""Creating, opening and reporting on a workspace's backup repository
through its configured backup (workspace-backup plan, PR 2): the ``backup:``
block, the ``.env`` password and the restic binary together, against the
in-memory repository. Which folders the configuration refuses is
test_backup_folder_rules.py's.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from etsy_listings.core.application.backup_overview import RepositoryReading
from etsy_listings.core.application.backup_repository import (
    BackupEnvironment,
    ResticNotInstalledError,
    configured_backup,
    create_repository,
)
from etsy_listings.core.config.secrets import BACKUP_PASSWORD_VAR, MissingCredentialError
from etsy_listings.core.errors import ConflictError, RefusedError
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.backups import PASSWORD, configure_backups
from tests.support.restic import InMemoryRestic, snapshot_id

NOW = datetime(2026, 11, 23, 8, tzinfo=UTC)


def _restic() -> InMemoryRestic:
    return InMemoryRestic(lambda: NOW)


pytestmark = pytest.mark.usefixtures("no_ambient_backup")


@pytest.fixture
def repository(tmp_path: Path, workspace: Workspace) -> Path:
    """A ``backup:`` block naming a repository under ``tmp_path``, run with a
    restic named in the setting, so nothing is downloaded."""
    path = tmp_path / "backups"
    configure_backups(workspace.root, path, restic_binary=tmp_path / "restic", password=None)
    return path


def _machine(workspace: Workspace, restic: InMemoryRestic) -> BackupEnvironment:
    return BackupEnvironment(home=workspace.root.parent / "home", restic=restic)


def _reading(workspace: Workspace, restic: InMemoryRestic) -> RepositoryReading:
    settings = workspace.capture_settings().backup
    assert settings is not None
    return RepositoryReading.of(workspace, settings, _machine(workspace, restic))


def _env(workspace: Workspace) -> str:
    return (workspace.root / layout.ENV_FILE).read_text(encoding="utf-8")


def _create(workspace: Workspace, restic: InMemoryRestic, password: str = PASSWORD) -> str:
    backup = configured_backup(workspace, env=_machine(workspace, restic))
    return create_repository(backup, password)


def test_without_a_backup_block_there_is_nothing_to_create(workspace: Workspace) -> None:
    with pytest.raises(ConflictError, match="backup:"):
        configured_backup(workspace)


def test_creating_initialises_without_storing_the_password(
    workspace: Workspace, repository: Path
) -> None:
    """Storing it, and taking it back on failure, is provisioning's
    (test_backup_provisioning.py)."""
    restic = _restic()
    restic.password = PASSWORD

    created = _create(workspace, restic)

    assert created == "f00d"
    env = workspace.root / layout.ENV_FILE
    assert not env.exists() or BACKUP_PASSWORD_VAR not in _env(workspace)
    assert restic.operations == ["init"]
    assert (repository / "config").is_file()


def test_a_short_password_is_refused_before_anything_is_written(
    workspace: Workspace, repository: Path
) -> None:
    with pytest.raises(RefusedError, match="12"):
        _create(workspace, _restic(), "eleven-char")

    assert not (workspace.root / layout.ENV_FILE).exists()


def test_a_folder_holding_files_is_refused(workspace: Workspace, repository: Path) -> None:
    repository.mkdir()
    (repository / "holiday.jpg").write_bytes(b"\xff\xd8")

    with pytest.raises(ConflictError, match=str(repository).replace("\\", "\\\\")):
        _create(workspace, _restic())

    assert not (workspace.root / layout.ENV_FILE).exists()


def test_an_empty_existing_folder_is_used(workspace: Workspace, repository: Path) -> None:
    repository.mkdir()

    created = _create(workspace, _restic())

    assert created == "f00d"


def test_opening_needs_the_stored_password(workspace: Workspace, repository: Path) -> None:
    with pytest.raises(MissingCredentialError) as caught:
        configured_backup(workspace, env=_machine(workspace, _restic())).open()

    assert caught.value.variable == BACKUP_PASSWORD_VAR


def test_opening_never_downloads_restic(workspace: Workspace, tmp_path: Path) -> None:
    configure_backups(workspace.root, tmp_path / "b")

    with pytest.raises(ResticNotInstalledError, match="backup init"):
        configured_backup(workspace, env=_machine(workspace, _restic())).open()

    assert not (tmp_path / "home").exists()


def test_status_lists_the_snapshots_read_without_a_lock(
    workspace: Workspace, repository: Path
) -> None:
    configure_backups(workspace.root, repository, restic_binary=repository.parent / "restic")
    restic = _restic()
    restic.snapshots.append(NOW)

    status = _reading(workspace, restic)

    assert status.problem is None
    assert [s.id for s in status.snapshots or ()] == [snapshot_id(1)]
    assert (restic.operations, restic.reads_without_lock) == (["snapshots"], 1)


def test_status_reports_what_stops_the_repository_opening(
    workspace: Workspace, repository: Path
) -> None:
    configure_backups(
        workspace.root,
        repository,
        restic_binary=repository.parent / "restic",
        password="not-the-one-at-all",
    )
    restic = _restic()
    restic.password = PASSWORD

    status = _reading(workspace, restic)

    assert status.snapshots is None
    assert status.problem is not None
    assert "wrong password" in status.problem
    assert "not-the-one-at-all" not in status.problem


def test_status_reports_a_missing_password_without_running_restic(
    workspace: Workspace, repository: Path
) -> None:
    status = _reading(workspace, _restic())

    assert status.problem is not None
    assert BACKUP_PASSWORD_VAR in status.problem
