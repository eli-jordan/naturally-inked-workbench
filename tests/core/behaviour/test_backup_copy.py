"""Copying the backup storage folder to destinations, checking and repairing
them (workspace-backup spec, *Copy to destinations*, *Changed and unexpected
files*, *Checking a destination*). Repositories are fake restic-shaped folders
under ``tmp_path``.
"""

from __future__ import annotations

import errno
import os
import random
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from etsy_listings.core.backup import destinations
from etsy_listings.core.backup.destinations import (
    ChangedFile,
    CopyHooks,
    CopyResult,
    CopyStep,
    DestinationNotFoundError,
    RepairResult,
    check_destination,
    copy_repository,
    create_destination,
    planned_set_aside,
    repair_destination,
)
from etsy_listings.core.errors import ConflictError

from tests.support.repository_files import (
    FakeRepository,
    files,
    identities,
    identity,
    missing_packs,
)

TODAY = date(2026, 11, 23)


@dataclass
class _Mirror:
    """A local repository with one backup, and the folder it is copied to."""

    local: FakeRepository
    folder: Path
    steps: list[CopyStep] = field(default_factory=list)
    """What the latest copy did, in order."""

    def copy(
        self,
        *,
        suspect: str | None = None,
        cancel: threading.Event | None = None,
        after_listing: Callable[[], None] = lambda: None,
        after_step: Callable[[], None] = lambda: None,
    ) -> CopyResult:
        self.steps.clear()

        def observe(step: CopyStep) -> None:
            self.steps.append(step)
            after_step()

        return copy_repository(
            self.local.root,
            self.folder,
            suspect=frozenset(filter(None, [suspect])),
            hooks=CopyHooks(after_listing=after_listing, observe=observe),
            cancel=cancel,
        )

    def copied(self, *labels: str) -> tuple[str, str, str]:
        """Back up and copy each label; the last one's pack, index and snapshot."""
        *_, last = [self.local.backup(label) for label in labels]
        assert self.copy().outcome == "copied"
        return last

    def repair(self, *, suspect: str | None = None) -> RepairResult:
        suspects = frozenset(filter(None, [suspect]))
        return repair_destination(self.local.root, self.folder, today=TODAY, suspect=suspects)

    @contextmanager
    def untouched(self) -> Iterator[None]:
        before = identities(self.folder)
        yield
        assert identities(self.folder) == before


@pytest.fixture
def mirror(tmp_path: Path) -> _Mirror:
    folder = tmp_path / "icloud" / "backups"
    folder.mkdir(parents=True)
    local = FakeRepository(tmp_path / "backups")
    local.backup("first")
    return _Mirror(local, folder)


def _write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


# ------------------------------------------------------- what a copy writes


def test_a_copy_writes_config_and_keys_then_data_then_index_then_snapshots(
    mirror: _Mirror,
) -> None:
    mirror.local.backup("second")
    whole = files(mirror.local.root)
    # Neither a lock nor a file restic is still writing is copied.
    _write(mirror.local.root / "locks" / ("5" * 64), b"a backup running")
    _write(mirror.local.root / "data" / "55" / f"{'5' * 64}-tmp-123456", b"half a pack")

    result = mirror.copy()

    assert result.outcome == "copied"
    assert files(mirror.folder) == whole
    assert [step.name.split("/")[0] for step in mirror.steps] == [
        *("config", "keys", "data", "data", "index", "index", "snapshots", "snapshots")
    ]
    assert mirror.steps == [CopyStep("copied", name) for name in result.copied]


def test_files_the_local_repository_dropped_are_deleted_after_copying_newest_first(
    mirror: _Mirror,
) -> None:
    pack, index, snapshot = mirror.copied("forgotten")
    before = identities(mirror.folder)
    # As a prune that repacks: a new pack and index, then the old ones removed.
    new_pack = mirror.local.pack(b"repacked")
    new_index = mirror.local.index(new_pack)
    mirror.local.remove(snapshot, index, pack)

    result = mirror.copy()

    assert result.outcome == "copied"
    assert files(mirror.folder) == files(mirror.local.root)
    assert mirror.steps == [
        CopyStep("copied", new_pack),
        CopyStep("copied", new_index),
        CopyStep("deleted", snapshot),
        CopyStep("deleted", index),
        CopyStep("deleted", pack),
    ]
    assert result.deleted == (snapshot, index, pack)
    kept = identities(mirror.folder)
    assert all(kept[name] == before[name] for name in before if name not in result.deleted)


def test_a_copy_reports_and_keeps_what_restic_never_wrote_and_clears_its_own_leftovers(
    mirror: _Mirror,
) -> None:
    pack, _, _ = mirror.copied("second")
    new = mirror.local.backup("third")
    unexpected = ("data/a/" + "a" * 64, f"{pack} 2", "desktop.ini", "readme.copying-0a1b2c3d")
    lock = "locks/" + "5" * 64
    leftover = f"{new[0]}.copying-0a1b2c3d"
    for name in (*unexpected, lock, leftover):
        _write(mirror.folder / name, name.encode())

    result = mirror.copy()

    assert result.outcome == "copied"
    assert set(result.copied) == set(new)
    assert set(result.unexpected) == set(unexpected), "a restore from this copy holds the lock"
    kept = {name: name.encode() for name in (*unexpected, lock)}
    assert files(mirror.folder) == files(mirror.local.root) | kept


# ------------------------------------------------------ what stops a copy


def test_a_damaged_local_file_stops_the_copy_before_it_reaches_the_destination(
    mirror: _Mirror,
) -> None:
    pack, _, _ = mirror.local.backup("second")
    (mirror.local.root / pack).write_bytes(b"pack:flipped bits")

    result = mirror.copy()

    assert result.outcome == "damaged"
    assert f"{pack} in the backup storage folder is damaged" in (result.message or "")
    written = files(mirror.folder)
    assert set(written) == set(result.copied)
    assert not [name for name in written if name.startswith(("index", "snapshots"))]


@pytest.mark.parametrize("problem", ["resized", "config of the same size", "found by the check"])
def test_a_file_something_else_changed_stops_the_copy_and_is_reported(
    mirror: _Mirror, problem: str
) -> None:
    pack, _, _ = mirror.copied("second")
    mirror.local.backup("third")
    name = "config" if "config" in problem else pack
    file = mirror.folder / name
    size = file.stat().st_size
    if problem == "resized":
        file.write_bytes(b"truncated")
    elif name == "config":
        file.write_bytes(file.read_bytes().replace(b"2", b"3"))

    with mirror.untouched():
        result = mirror.copy(suspect=pack if "check" in problem else None)

    assert result.outcome == "changed"
    assert result.changed == (ChangedFile(name, size, file.stat().st_size),)
    assert name in (result.message or "")


def test_a_copy_without_config_keeps_old_backups(mirror: _Mirror, tmp_path: Path) -> None:
    old = FakeRepository(tmp_path / "old")
    old.backup("the only copy of the old backup")
    old.remove("config")
    mirror.folder = old.root

    with mirror.untouched():
        result = mirror.copy()
        with pytest.raises(ConflictError, match="config"):
            mirror.repair()

    assert result.outcome == "changed"
    assert "config" in (result.message or "")


def test_an_empty_backup_storage_folder_deletes_nothing_from_the_copy(
    mirror: _Mirror, tmp_path: Path
) -> None:
    mirror.copy()
    mirror.local.root = tmp_path / "emptied"
    mirror.local.root.mkdir()

    with mirror.untouched():
        assert mirror.copy().outcome == "failed"


def test_a_copy_keeps_an_expired_file_replaced_after_listing(
    mirror: _Mirror, tmp_path: Path
) -> None:
    _, _, snapshot = mirror.copied("expired")
    mirror.local.remove(snapshot)
    theirs = tmp_path / "replacement"
    theirs.write_bytes(b"this is someone's new file")

    def swap() -> None:
        theirs.replace(mirror.folder / snapshot)

    result = mirror.copy(after_listing=swap)

    assert result.outcome == "changed"
    assert (mirror.folder / snapshot).read_bytes() == b"this is someone's new file"


def test_a_file_that_appears_at_the_destination_mid_copy_is_never_replaced(
    mirror: _Mirror,
) -> None:
    _, _, snapshot = mirror.local.backup("second")
    target = mirror.folder / snapshot

    result = mirror.copy(after_listing=lambda: _write(target, b"not restic"))

    assert result.outcome == "failed"
    assert snapshot in (result.message or "")
    assert target.read_bytes() == b"not restic"
    assert set(files(mirror.folder)) == {*result.copied, snapshot}


def test_a_copy_fails_safely_if_atomic_publication_is_unavailable(
    mirror: _Mirror, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_links(*_: object) -> None:
        raise OSError(errno.ENOTSUP, "hard links are unavailable")

    posix = SimpleNamespace(name="posix", link=no_links, fsync=os.fsync)
    monkeypatch.setattr(destinations, "os", posix)

    assert mirror.copy().outcome == "failed"
    assert files(mirror.folder) == {}


def test_a_prune_after_listing_never_leaves_an_index_naming_a_missing_pack(
    mirror: _Mirror,
) -> None:
    pack, index, _ = mirror.local.backup("second")

    def prune() -> None:
        mirror.local.index(mirror.local.pack(b"repacked"))
        mirror.local.remove(index, pack)

    def no_dangling_index() -> None:
        assert missing_packs(mirror.folder) == set()

    result = mirror.copy(after_listing=prune, after_step=no_dangling_index)

    assert result.outcome == "failed"
    assert pack in (result.message or "")
    assert "the next run catches the copy up" in (result.message or "")
    no_dangling_index()
    assert not (mirror.folder / index).exists()


def test_a_prune_during_listing_keeps_the_previous_copy(
    mirror: _Mirror, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack, index, snapshot = mirror.copied("expires during listing")
    iterdir = Path.iterdir

    def list_after_prune(path: Path) -> Iterator[Path]:
        if path == mirror.local.root / "data":
            mirror.local.remove(snapshot, index, pack)
        return iterdir(path)

    with mirror.untouched(), monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", list_after_prune)
        assert mirror.copy().outcome == "failed"


def test_stopping_part_way_ends_the_copy_after_the_current_file(mirror: _Mirror) -> None:
    cancel = threading.Event()

    result = mirror.copy(cancel=cancel, after_step=cancel.set)

    assert result.outcome == "stopped"
    assert result.copied == ("config",)


# ------------------------------------------------------- the folder itself


@pytest.mark.parametrize("parent", [False, True])
def test_a_missing_destination_is_reported_never_created(
    mirror: _Mirror, tmp_path: Path, *, parent: bool
) -> None:
    # iCloud signed out leaves iCloudDrive behind: creating the folder there
    # would copy everything into a folder nothing syncs.
    mirror.folder = tmp_path / "iCloudDrive" / "backups"
    if parent:
        mirror.folder.parent.mkdir()

    result = mirror.copy()
    check = check_destination(mirror.local.root, mirror.folder)

    assert (result.outcome, check.outcome) == ("unreachable", "unreachable")
    assert f"Folder not found: {mirror.folder}" in (result.message or "")
    assert not mirror.folder.exists()
    assert mirror.folder.parent.exists() is parent


def test_set_up_creates_a_destination_folder_only_inside_an_existing_one(
    mirror: _Mirror, tmp_path: Path
) -> None:
    new = tmp_path / "iCloudDrive" / "backups"
    with pytest.raises(DestinationNotFoundError, match="iCloudDrive was not found"):
        create_destination(new)
    assert not new.parent.exists()

    new.parent.mkdir()
    create_destination(new)
    assert list(new.iterdir()) == []

    mirror.copy()
    with mirror.untouched():
        create_destination(mirror.folder)


# -------------------------------------------------------- the sample check


def test_the_sample_check_finds_a_change_that_kept_the_size(mirror: _Mirror) -> None:
    pack, _, _ = mirror.copied("second")
    original = (mirror.folder / pack).read_bytes()
    (mirror.folder / pack).write_bytes(original[:-1] + b"!")

    with mirror.untouched():
        check = check_destination(mirror.local.root, mirror.folder, fraction=1.0)

    assert check.outcome == "changed"
    assert check.changed == (ChangedFile(pack, len(original), len(original)),)
    assert pack in (check.message or "")


def test_the_sample_check_reads_one_file_in_twenty_and_all_of_config(mirror: _Mirror) -> None:
    mirror.copied(*(f"backup {n}" for n in range(12)))
    names = set(files(mirror.folder)) - {"config"}
    config = mirror.folder / "config"

    with mirror.untouched():
        check = check_destination(mirror.local.root, mirror.folder, rng=random.Random(7))
    config.write_bytes(config.read_bytes().upper())
    changed = check_destination(mirror.local.root, mirror.folder, rng=random.Random(7))

    assert (check.outcome, len(names), len(check.checked)) == ("ok", 40, 2)
    assert set(check.checked) <= names
    assert (changed.outcome, [file.name for file in changed.changed]) == ("changed", ["config"])


# ------------------------------------------------------------------ repair


def test_repair_sets_changed_and_unexpected_files_aside_and_completes_the_copy(
    mirror: _Mirror,
) -> None:
    resized, _, _ = mirror.copied("resized")
    edited, _, expired = mirror.copied("edited")
    conflict = f"{resized} 2"
    (mirror.folder / resized).write_bytes(b"short")
    (mirror.folder / edited).write_bytes((mirror.folder / edited).read_bytes()[:-1] + b"!")
    (mirror.folder / conflict).write_bytes(b"pack:conflict")
    mirror.local.remove(expired)
    (mirror.folder / expired).write_bytes(b"unexpected contents")
    mirror.local.backup("after the damage")
    before = identities(mirror.folder)

    repair = mirror.repair(suspect=edited)

    aside = mirror.folder.with_name("backups-set-aside-2026-11-23")
    assert repair.set_aside == aside
    assert repair.copy.outcome == "copied"
    assert set(repair.moved) == {resized, edited, conflict, expired}
    assert files(mirror.folder) == files(mirror.local.root)
    for name, file in before.items():
        assert identity((aside if name in repair.moved else mirror.folder) / name) == file


def test_an_expired_name_with_other_contents_is_reported_not_deleted(mirror: _Mirror) -> None:
    _, _, snapshot = mirror.copied("expired")
    mirror.local.remove(snapshot)
    (mirror.folder / snapshot).write_bytes(b"unexpected contents")

    with mirror.untouched():
        assert mirror.copy().unexpected == (snapshot,)


def test_a_second_repair_the_same_day_plans_and_takes_the_next_set_aside_folder(
    mirror: _Mirror,
) -> None:
    mirror.copy()
    kept: list[Path] = []
    for content, name in (
        (b"first", "backups-set-aside-2026-11-23"),
        (b"second", "backups-set-aside-2026-11-23-2"),
    ):
        (mirror.folder / "notes.txt").write_bytes(content)
        planned = planned_set_aside(mirror.folder, TODAY)
        repair = mirror.repair()

        assert planned == repair.set_aside == mirror.folder.with_name(name)
        kept.append(planned / "notes.txt")
    assert [notes.read_bytes() for notes in kept] == [b"first", b"second"]


def test_repairing_a_whole_copy_moves_nothing(mirror: _Mirror) -> None:
    mirror.copy()

    with mirror.untouched():
        repair = mirror.repair()

    assert (repair.set_aside, repair.moved, repair.copy.outcome) == (None, (), "copied")


def test_repair_refuses_a_copy_whose_config_differs_and_moves_nothing(mirror: _Mirror) -> None:
    """Another repository's copy, say one left from before Create a new
    repository: setting its config aside would let the copy then delete
    every pack as expired. A damaged config cannot be told apart without
    the password, so any changed config is refused."""
    mirror.copy()
    (mirror.folder / "config").write_bytes(b'{"version": 2, "id": "another repository"}')

    with (
        mirror.untouched(),
        pytest.raises(ConflictError, match="another repository") as refused,
    ):
        mirror.repair()

    assert str(mirror.folder) in str(refused.value)
    assert not mirror.folder.with_name("backups-set-aside-2026-11-23").exists()
