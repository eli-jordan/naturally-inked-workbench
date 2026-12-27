"""A backup, its restore and its retention against restic itself, with every
folder in ``tmp_path`` (workspace-backup plan, PRs 3 and 7, and P3). Skipped
unless ``ETSY_LISTINGS_RESTIC_BINARY`` names restic."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.backup_coordinator import BackupCoordinator
from etsy_listings.core.application.backup_repository import BackupEnvironment, configured_backup
from etsy_listings.core.application.backup_run import BackupRunner
from etsy_listings.core.backup.binary import RESTIC_BINARY_ENV_VAR
from etsy_listings.core.backup.restic import Restic
from etsy_listings.core.config.settings import RetentionSettings
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.backups import OTHER_ID, PASSWORD, WORKSPACE_ID, configure_backups, initialise
from tests.support.repository_files import files

pytestmark = pytest.mark.restic


def _marker(root: Path) -> tuple[str] | None:
    """What the workspace at ``root`` has in its database, opened as the app opens it."""
    with state_db(Workspace.discover(root_override=root)).read() as conn:
        row: tuple[str] | None = conn.execute(
            "SELECT value FROM meta WHERE key = 'roundtrip'"
        ).fetchone()
        return row


def test_a_backup_restores_byte_for_byte_with_its_database(
    restic_binary: Path, workspace_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(RESTIC_BINARY_ENV_VAR, str(restic_binary))
    home = tmp_path / "home"
    env = BackupEnvironment(home=home)
    workspace = configure_backups(workspace_root, tmp_path / "backups", password=None)
    initialise(workspace, home)
    (workspace_root / "designs").mkdir(exist_ok=True)
    (workspace_root / "designs" / "fox.png").write_bytes(bytes(range(256)) * 512)
    kept = files(workspace_root)
    with state_db(workspace).write() as conn:
        conn.execute("INSERT INTO meta (key, value) VALUES ('roundtrip', 'ok')")

    record = BackupRunner(workspace, env).run()
    assert record.outcome == "succeeded", record.message
    in_app = tmp_path / "restored-in-app"
    coordinator = BackupCoordinator(workspace, gate=None, environment=env)
    coordinator.start_restore(record.snapshot_id or "", in_app)
    coordinator.join_restore(timeout=60)
    restore = coordinator.overview().restore
    by_hand = tmp_path / "restored-by-hand"
    repository = configured_backup(workspace, env=env).open()
    repository.restore(repository.snapshots()[-1], by_hand)

    assert restore is not None
    assert restore.outcome == "succeeded", restore.message
    # The app puts the backed-up copy of the database in place; after a restore
    # by hand, opening the workspace does.
    database, snapshot = ".state/state.db", ".state/state.snapshot.db"
    assert set(files(in_app)) == {*kept, database}
    assert set(files(by_hand)) == {*kept, snapshot}
    for target in (in_app, by_hand):
        assert _marker(target) == ("ok",)
        restored = files(target)
        assert snapshot not in restored
        assert {name: restored[name] for name in kept} == kept


def _kept_by_the_spec(times: list[datetime]) -> set[datetime]:
    """Every snapshot from the last 7 days, the latest of each of the last 4
    weeks and of the last 3 months, each counted besides the current one
    (spec, *Scope and decisions*, Retention)."""
    latest = max(times)
    kept = {time for time in times if latest - time < timedelta(days=7)}
    weeks = sorted({time.isocalendar()[:2] for time in times}, reverse=True)[:5]
    months = sorted({(time.year, time.month) for time in times}, reverse=True)[:4]
    for week in weeks:
        kept.add(max(time for time in times if time.isocalendar()[:2] == week))
    for month in months:
        kept.add(max(time for time in times if (time.year, time.month) == month))
    return kept


def test_forget_keeps_what_the_retention_describes_of_this_workspace_only(
    restic_binary: Path, tmp_path: Path
) -> None:
    """The PC was renamed in October: the old host's snapshots carry the same
    workspace tag, so they age out with the new one's. Another workspace's
    snapshot and an untagged one stay, however old."""
    restic = Restic(restic_binary, tmp_path / "repository", PASSWORD)
    restic.init()
    source = tmp_path / "source"
    source.mkdir()
    (source / "shop.yaml").write_bytes(b"shop: naturally inked\n")

    def back_up(time: datetime, *tag: str) -> None:
        host = "old-pc" if time.month < 10 else "new-pc"
        # Use local calendar dates and let restic apply the host's historical UTC offset.
        local = f"{time:%Y-%m-%d %H:%M:%S}"
        restic.run("backup", str(source), "--host", host, "--time", local, *tag)

    start = datetime(2026, 7, 20, 12, tzinfo=UTC)
    times = [start + timedelta(days=6 * n) for n in range(19)]
    times += [datetime(2026, 11, day, 12, tzinfo=UTC) for day in range(13, 22)]
    times.append(datetime(2026, 11, 22, 18, tzinfo=UTC))
    for time in times:
        back_up(time, "--tag", f"workspace:{WORKSPACE_ID}")
    back_up(start, "--tag", f"workspace:{OTHER_ID}")
    back_up(start)
    before = [s.time for s in restic.snapshots() if s.workspace_id == WORKSPACE_ID]

    restic.forget(
        RetentionSettings(keep_within_days=7, weekly=4, monthly=3), workspace_id=WORKSPACE_ID
    )

    left = restic.snapshots()
    ours = {s.time for s in left if s.workspace_id == WORKSPACE_ID}
    assert len(before) == len(times)
    assert ours == _kept_by_the_spec(before)
    assert len(ours) < len(times)
    assert {s.workspace_id for s in left} == {WORKSPACE_ID, OTHER_ID, None}
