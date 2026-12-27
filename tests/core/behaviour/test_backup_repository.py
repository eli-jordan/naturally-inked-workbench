"""A workspace's configured backup (workspace-backup spec, *Configuration*): the
folders it accepts, and creating, opening and reporting on its repository from the
``backup:`` block, the ``.env`` password and the restic binary together, against the
in-memory repository. A restore target's refusals are test_backup_restore.py's, through
the restore that makes them. Paths are templates for ``tests/support/backups.py``'s
``named_path``.
"""

from __future__ import annotations

import os

import pytest

from etsy_listings.core.application.backup_overview import RepositoryReading
from etsy_listings.core.application.backup_repository import (
    ResticNotInstalledError,
    backup_settings,
    configured_backup,
    create_repository,
    has_repository,
)
from etsy_listings.core.config.secrets import BACKUP_PASSWORD_VAR, MissingCredentialError
from etsy_listings.core.config.settings import BackupSettings
from etsy_listings.core.errors import ConflictError, RefusedError
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.backups import NOW, PASSWORD, Backups, link_folder, named_path

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows folds the case of paths")
OVERLAPS = "overlaps"


pytestmark = pytest.mark.usefixtures("no_ambient_backup")


@pytest.fixture
def backups(workspace: Workspace) -> Backups:
    backups = Backups(workspace)
    backups.configure(password=None)
    return backups


# ------------------------------------------------------------- the folders


@pytest.mark.parametrize(
    ("storage", "destinations", "refused"),
    [
        ("{tmp}/backups", ["{tmp}/cloud"], None),
        ("{tmp}/backups", ["left to the copy"], None),
        ("backups", [], "not a full backup storage folder"),
        ("{ws}/backups", [], OVERLAPS),
        ("{tmp}/shortcut/backups", [], OVERLAPS),
        ("{tmp}", [], OVERLAPS),
        ("{ws}", [], OVERLAPS),
        ("{tmp}/backups", ["{tmp}/backups/copy"], OVERLAPS),
        ("{tmp}/backups", ["{ws}/copy"], OVERLAPS),
        ("{tmp}/backups", ["{tmp}/c", "{tmp}/c/nas"], OVERLAPS),
        ("{tmp}/backups", ["{tmp}/c", "{tmp}/c"], OVERLAPS),
        pytest.param("{WS}/backups", [], OVERLAPS, marks=WINDOWS),
        pytest.param("{tmp}/backups", ["{WS}"], OVERLAPS, marks=WINDOWS),
    ],
)
def test_the_configuration_keeps_its_folders_apart(
    backups: Backups, storage: str, destinations: list[str], refused: str | None
) -> None:
    if "shortcut" in storage:
        link_folder(backups.tmp / "shortcut", backups.workspace.root)
    settings = BackupSettings(
        repository=named_path(storage, backups.workspace),
        destinations=tuple(named_path(path, backups.workspace) for path in destinations),
    )

    if refused is None:
        configured_backup(backups.workspace, settings)
        return
    with pytest.raises(RefusedError, match=refused):
        configured_backup(backups.workspace, settings)


def test_a_repository_is_present_only_with_its_config_file(backups: Backups) -> None:
    config = backups.storage / "config"
    config.mkdir(parents=True)
    (backups.storage / "data").mkdir()
    assert not has_repository(backups.storage)

    config.rmdir()
    assert not has_repository(backups.storage)

    config.write_bytes(b"{}")
    assert has_repository(backups.storage)


# ------------------------------------------------------ creating and opening


def _create(backups: Backups, password: str = PASSWORD) -> str:
    backup = configured_backup(backups.workspace, env=backups.environment)
    return create_repository(backup, password)


def test_creating_in_an_empty_folder_initialises_without_storing_the_password(
    backups: Backups,
) -> None:
    """Storing it, and taking it back on failure, is provisioning's
    (test_backup_provisioning.py)."""
    backups.restic.password = PASSWORD
    backups.storage.mkdir()

    assert _create(backups) == "f00d"

    assert backups.restic.operations == ["init"]
    assert has_repository(backups.storage)
    assert not (backups.workspace.root / layout.ENV_FILE).exists()


def test_creating_refuses_a_short_password_or_a_folder_holding_files(backups: Backups) -> None:
    with pytest.raises(RefusedError, match="at least 12"):
        _create(backups, "eleven-char")
    with pytest.raises(RefusedError, match="at least 12"):
        _create(backups, " " * 12)
    backups.storage.mkdir()
    (backups.storage / "holiday.jpg").write_bytes(b"\xff\xd8")
    with pytest.raises(ConflictError) as refused:
        _create(backups)

    assert str(backups.storage) in str(refused.value)
    assert backups.restic.operations == []


def test_opening_needs_the_stored_password(backups: Backups) -> None:
    with pytest.raises(MissingCredentialError) as caught:
        configured_backup(backups.workspace, env=backups.environment).open()

    assert caught.value.variable == BACKUP_PASSWORD_VAR


def test_opening_never_downloads_restic(backups: Backups) -> None:
    backups.configure(restic_binary=None)

    with pytest.raises(ResticNotInstalledError, match="backup init"):
        configured_backup(backups.workspace, env=backups.environment).open()

    assert not (backups.tmp / "home").exists()


# --------------------------------------------------------------- the status


def _reading(backups: Backups) -> RepositoryReading:
    settings = backup_settings(backups.workspace)
    return RepositoryReading.of(backups.workspace, settings, backups.environment)


def test_status_lists_the_snapshots_read_without_a_lock(backups: Backups) -> None:
    backups.configure()
    backups.restic.add_snapshot(NOW)

    assert _reading(backups) == RepositoryReading(False, tuple(backups.restic.snapshots))
    assert (backups.restic.operations, backups.restic.reads_without_lock) == (["snapshots"], 1)


def test_status_reports_what_stops_the_repository_opening(backups: Backups) -> None:
    unread = _reading(backups)
    assert BACKUP_PASSWORD_VAR in (unread.problem or "")
    assert backups.restic.operations == []

    backups.configure(password="not-the-one-at-all")
    backups.restic.password = PASSWORD
    wrong = _reading(backups)
    assert "wrong password" in (wrong.problem or "")
    assert "not-the-one-at-all" not in (wrong.problem or "")
    assert wrong.snapshots is None
