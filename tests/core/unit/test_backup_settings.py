"""The ``backup:`` block of ``settings.yaml`` (workspace-backup spec, *Configuration*).

An absent block means backups are off, so unlike every other section an empty ``backup:`` is not
filled in with defaults: there is no default repository to back up to.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from etsy_listings.core.config.errors import ConfigLoadError
from etsy_listings.core.config.settings import BackupSettings, RetentionSettings, Settings

REPOSITORY = "backup:\n  repository: backups\n"


def _backup(tmp_path: Path, text: str) -> BackupSettings | None:
    path = tmp_path / "settings.yaml"
    path.write_text(text, encoding="utf-8")
    return Settings.load(path).backup


@pytest.mark.parametrize("text", ["", "batch_ai:\n  concurrency: 2\n", "backup:\n"])
def test_without_a_backup_block_backups_are_off(tmp_path: Path, text: str) -> None:
    assert _backup(tmp_path, text) is None


def test_a_full_block_loads_every_key(tmp_path: Path) -> None:
    text = r"""
backup:
  repository: C:\Users\Admin\backups
  destinations: [C:\Users\Admin\iCloudDrive\backups, D:\nas\backups]
  interval_hours: 24
  retention: {keep_within_days: 10, weekly: 6, monthly: 12}
  restic_binary: D:\tools\restic.exe
  workspace_id: '{6F9619FF-8B86-D011-B42D-00C04FC964FF}'
"""
    assert _backup(tmp_path, text) == BackupSettings(
        repository=Path(r"C:\Users\Admin\backups"),
        destinations=(Path(r"C:\Users\Admin\iCloudDrive\backups"), Path(r"D:\nas\backups")),
        interval_hours=24,
        retention=RetentionSettings(keep_within_days=10, weekly=6, monthly=12),
        restic_binary=Path(r"D:\tools\restic.exe"),
        workspace_id="6f9619ff-8b86-d011-b42d-00c04fc964ff",
    )


def test_a_block_naming_only_the_repository_takes_the_spec_defaults(tmp_path: Path) -> None:
    assert _backup(tmp_path, REPOSITORY) == BackupSettings(
        repository=Path("backups"),
        destinations=(),
        interval_hours=12,
        retention=RetentionSettings(keep_within_days=7, weekly=4, monthly=3),
    )


OFFERED = "4, 6, 12, 24 or 48"
AT_LEAST_ONE = "greater than or equal to 1"


@pytest.mark.parametrize(
    ("text", "key", "reason"),
    [
        *(
            (f"{REPOSITORY}  interval_hours: {h}\n", "interval_hours", OFFERED)
            for h in (0, 3, 5, 72)
        ),
        (f"{REPOSITORY}  interval_hours: twelve\n", "interval_hours", OFFERED),
        *(
            (f"{REPOSITORY}  retention: {{{key}: 0}}\n", f"retention.{key}", AT_LEAST_ONE)
            for key in ("keep_within_days", "weekly", "monthly")
        ),
        ("backup:\n  interval_hours: 12\n", "repository", ""),
        (f"{REPOSITORY}  intervall_hours: 12\n", "intervall_hours", ""),
    ],
)
def test_a_value_the_page_could_not_show_is_refused_by_name(
    tmp_path: Path, text: str, key: str, reason: str
) -> None:
    with pytest.raises(ConfigLoadError) as caught:
        _backup(tmp_path, text)

    assert f"backup.{key}" in str(caught.value)
    assert reason in str(caught.value)


@pytest.mark.skipif(os.name != "nt", reason="translation is a Windows-only concern")
def test_cygwin_style_paths_are_translated_like_root(tmp_path: Path) -> None:
    r"""A hand edit made from a Cygwin shell names ``/cygdrive/c/...``, which
    a Windows ``Path`` would read as ``\cygdrive\c\...`` on the current drive."""
    text = r"""
backup:
  repository: /cygdrive/c/Users/Admin/backups
  destinations: [/cygdrive/d/cloud/backups, C:\native\stays]
  restic_binary: /cygdrive/c/tools/restic.exe
"""
    assert _backup(tmp_path, text) == BackupSettings(
        repository=Path(r"C:\Users\Admin\backups"),
        destinations=(Path(r"D:\cloud\backups"), Path(r"C:\native\stays")),
        restic_binary=Path(r"C:\tools\restic.exe"),
    )


def test_paths_are_left_alone_on_posix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("etsy_listings.core.workspace.userpath.os.name", "posix")

    backup = _backup(tmp_path, "backup:\n  repository: /cygdrive/c/backups\n")

    assert backup is not None
    assert backup.repository.as_posix() == "/cygdrive/c/backups"
