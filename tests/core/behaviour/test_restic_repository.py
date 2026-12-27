"""restic itself, against a repository in ``tmp_path`` (workspace-backup plan,
PR 2 and P3). Skipped unless ``ETSY_LISTINGS_RESTIC_BINARY`` names restic."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from etsy_listings.core.backup.repository import ResticError, WrongPasswordError
from etsy_listings.core.backup.restic import Restic

from tests.support.backups import PASSWORD

pytestmark = pytest.mark.restic


@pytest.fixture
def restic(restic_binary: Path, tmp_path: Path) -> Restic:
    return Restic(restic_binary, tmp_path / "repository", PASSWORD)


@contextmanager
def _exclusive_lock(restic: Restic) -> Iterator[None]:
    """``restic key passwd`` takes the exclusive lock, then waits on stdin for
    the new password; an open pipe keeps it waiting with the lock held."""
    holder = subprocess.Popen(
        [str(restic.binary), "--repo", str(restic.repository), "key", "passwd"],
        env={**os.environ, "RESTIC_PASSWORD": PASSWORD},
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 30
        while not any((restic.repository / "locks").iterdir()):
            assert time.monotonic() < deadline, "restic key passwd never took its lock"
            time.sleep(0.05)
        yield
    finally:
        holder.kill()
        holder.wait()


def test_init_makes_an_empty_repository_once_and_each_refusal_is_named(restic: Restic) -> None:
    restic.repository.mkdir()
    notes = restic.repository / "notes.txt"
    notes.write_text("not restic", encoding="utf-8")
    with pytest.raises(ResticError, match="repository does not exist") as missing:
        restic.snapshots()
    assert missing.value.exit_code == 10
    notes.unlink()

    assert len(restic.init()) == 64
    assert (restic.repository / "config").is_file()
    assert restic.snapshots() == ()

    with pytest.raises(ResticError, match="already exists"):
        restic.init()
    wrong = Restic(restic.binary, restic.repository, "not the password at all")
    with pytest.raises(WrongPasswordError, match="wrong password") as refused:
        wrong.snapshots()
    assert "not the password at all" not in str(refused.value)
    with (
        _exclusive_lock(restic),
        pytest.raises(ResticError, match="locked exclusively") as locked,
    ):
        restic.snapshots()
    assert locked.value.exit_code == 11


def test_lockless_snapshot_reads_bypass_a_cache_being_created(
    restic: Restic, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "restic-cache"
    monkeypatch.setenv("RESTIC_CACHE_DIR", str(cache))
    source = tmp_path / "workspace"
    source.mkdir()
    (source / "shop.yaml").write_bytes(b"shop: naturally inked\n")
    repository_id = restic.init()

    restic.run("backup", str(source), "--host", "test")
    (cache / repository_id / "version").write_bytes(b"")
    (snapshot,) = restic.snapshots(lock=False)

    assert (snapshot.hostname, snapshot.files, snapshot.size) == ("test", 1, 22)
