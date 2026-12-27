"""A restore, prepared and run (workspace-backup spec, *Restore*), against the
in-memory repository: the one place a restore target's refusals are tested, both before
the repository opens and just before restic writes. The coordinator's job around it is
test_backup_restore_job.py's. Paths are templates for ``tests/support/backups.py``'s
``named_path``.
"""

from __future__ import annotations

import os
import shutil
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.backup_repository import LIVE_WORKSPACE
from etsy_listings.core.application.backup_restore import PreparedRestore, prepare_restore
from etsy_listings.core.backup.repository import ResticCancelledError, RestoreProgress
from etsy_listings.core.errors import MissingError, UserFacingError
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.sqlite import backup_sqlite, state_db, state_db_at
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.backups import NOW, Backups, link_folder, named_path
from tests.support.restic import QUARTER_RESTORED, WHOLE_RESTORE, snapshot_id

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows folds the case of paths")

STORAGE_FOLDER = "is in the backup storage folder"
DESTINATION = "is in a backup destination"
INSIDE = "is inside your live workspace"
HOLDS_FILES = "already holds files"


pytestmark = pytest.mark.usefixtures("no_ambient_backup")


@pytest.fixture
def backups(workspace: Workspace) -> Backups:
    backups = Backups(workspace)
    backups.folders("cloud")
    backups.restic.add_snapshot(NOW - timedelta(days=1))
    backups.restic.add_snapshot(NOW - timedelta(hours=2))
    return backups


def _prepare(
    backups: Backups, target: str = "{tmp}/restored", snapshot: str = snapshot_id(1)
) -> PreparedRestore:
    folder = named_path(target, backups.workspace)
    return prepare_restore(backups.workspace, snapshot, folder, backups.environment)


def test_a_prepared_restore_writes_the_snapshot_and_reports_its_figures(backups: Backups) -> None:
    heard: list[RestoreProgress] = []
    prepared = _prepare(backups)

    last = prepared.run(progress=heard.append)

    assert prepared.snapshot.id == snapshot_id(1)
    assert prepared.target == (backups.tmp / "restored").resolve()
    assert heard == [QUARTER_RESTORED, WHOLE_RESTORE]
    assert last == WHOLE_RESTORE
    assert backups.restic.reads_without_lock == 1, "a backup underway does not hold it up"


def test_latest_is_the_newest_snapshot(backups: Backups) -> None:
    assert _prepare(backups, snapshot="latest").snapshot.id == snapshot_id(2)


@pytest.mark.parametrize(
    ("ref", "missing"),
    [("deadbeef", "No backup has the id deadbeef."), ("0000", "0000 is ambiguous.")],
)
def test_a_snapshot_no_id_or_several_start_with_is_missing(
    backups: Backups, ref: str, missing: str
) -> None:
    with pytest.raises(MissingError, match=missing):
        _prepare(backups, snapshot=ref)


def test_a_restore_stopped_before_it_starts_writes_nothing(backups: Backups) -> None:
    stop = threading.Event()
    stop.set()

    with pytest.raises(ResticCancelledError):
        _prepare(backups).run(cancel=stop)
    assert backups.restic.ran("restore") == 0


# ---------------------------------------------------- the target, prepared


@pytest.mark.parametrize("target", ["{tmp}/restored", "{tmp}/empty"])
def test_a_new_or_empty_folder_can_be_restored_into(backups: Backups, target: str) -> None:
    (backups.tmp / "empty").mkdir()

    _prepare(backups, target).run()

    assert backups.restic.ran("restore") == 1


@pytest.mark.parametrize(
    ("target", "refused"),
    [
        ("restored", "is not a full path"),
        ("{ws}", LIVE_WORKSPACE),
        pytest.param("{WS}", LIVE_WORKSPACE, marks=WINDOWS),
        ("{ws}/old", INSIDE),
        pytest.param("{WS}/old", INSIDE, marks=WINDOWS),
        ("{tmp}/shortcut/old", INSIDE),
        ("{tmp}/backups", STORAGE_FOLDER),
        ("{tmp}/backups/old", STORAGE_FOLDER),
        # The Kelvin sign: Python lower-cases it to "k", os.path.normcase does not.
        pytest.param("{tmp}/bac\u212aups/old", STORAGE_FOLDER, marks=WINDOWS),
        ("{tmp}/cloud", DESTINATION),
        ("{tmp}/cloud/old", DESTINATION),
        ("{tmp}/full", HOLDS_FILES),
        ("{tmp}/full/notes.txt", HOLDS_FILES),
        ("{tmp}", HOLDS_FILES),
    ],
)
def test_a_target_inside_a_folder_backups_use_or_holding_files_is_refused(
    backups: Backups, target: str, refused: str
) -> None:
    (backups.tmp / "full").mkdir()
    (backups.tmp / "full" / "notes.txt").write_text("keep me")
    if "shortcut" in target:
        link_folder(backups.tmp / "shortcut", backups.workspace.root)

    with pytest.raises(UserFacingError, match=refused):
        _prepare(backups, target)
    assert backups.restic.operations == [], "refused before the repository opens"


# ------------------------------------------- the target, just before restic


def test_files_that_land_in_the_target_after_preparing_stop_the_restore(backups: Backups) -> None:
    prepared = _prepare(backups)
    notes = backups.tmp / "restored" / "notes.txt"
    notes.parent.mkdir()
    notes.write_text("preserve me")

    with pytest.raises(UserFacingError, match=HOLDS_FILES):
        prepared.run()
    assert backups.restic.ran("restore") == 0
    assert notes.read_text() == "preserve me"


@pytest.mark.parametrize(
    ("storage", "destinations", "target"),
    [("backups", ["cloud", "added"], "added"), ("added", ["cloud"], "added/old")],
    ids=["a destination added", "the storage folder moved"],
)
def test_a_target_the_settings_made_a_backup_folder_since_preparing_is_refused(
    backups: Backups, storage: str, destinations: list[str], target: str
) -> None:
    """A Setup save between preparing and running: the re-check reads
    ``settings.yaml`` afresh and refuses its folders as destinations."""
    prepared = _prepare(backups, f"{{tmp}}/{target}")
    backups.configure(
        backups.tmp / storage, destinations=[backups.tmp / name for name in destinations]
    )

    with pytest.raises(UserFacingError, match=DESTINATION):
        prepared.run()
    assert backups.restic.ran("restore") == 0


def test_a_restore_puts_the_database_s_snapshot_in_its_place(backups: Backups) -> None:
    with state_db(backups.workspace).write() as conn:
        conn.execute("INSERT INTO meta (key, value) VALUES ('restored_key', 'from-snapshot')")
    captured = backups.tmp / "captured.snapshot.db"
    backup_sqlite(backups.workspace.state_db_file(), captured)
    state = backups.tmp / "restored" / layout.STATE_DIR

    def write_restored_files(target: Path) -> None:
        state.mkdir(parents=True)
        shutil.copy2(captured, state / layout.STATE_SNAPSHOT_FILE)

    backups.restic.on_restore = write_restored_files
    _prepare(backups).run()

    assert [path.name for path in state.iterdir()] == [layout.STATE_DB_FILE]
    with state_db_at(state / layout.STATE_DB_FILE).read() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = 'restored_key'").fetchone()
    assert row == ("from-snapshot",)
