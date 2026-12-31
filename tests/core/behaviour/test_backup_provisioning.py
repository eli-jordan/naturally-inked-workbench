"""Provisioning the backup storage folder (``backup_provisioning``): every refusal, the
one order its steps run in, and that a failure leaves the workspace as it was. Through
``provision`` itself, as Setup, the missing banner and ``backup init`` call it, against
the in-memory restic.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.backup_provisioning import (
    STAGING_MARK,
    BackupsSetUpError,
    Connected,
    ConnectPasswordError,
    ConnectRefusedError,
    Created,
    DestinationCopy,
    DestinationHoldsRepositoryError,
    NewBlock,
    NewRepository,
    PasswordSource,
    Provisioned,
    Provisioning,
    Source,
    provision,
    source_for,
)
from etsy_listings.core.application.backup_repository import SEVERAL_WORKSPACES, backup_settings
from etsy_listings.core.application.refusals import (
    DocumentRevisionConflictError,
    InvalidDocumentEditError,
)
from etsy_listings.core.application.workspace_settings import read_settings
from etsy_listings.core.backup.binary import RESTIC_BINARY_ENV_VAR
from etsy_listings.core.backup.repository import ResticError
from etsy_listings.core.config.secrets import BACKUP_PASSWORD_VAR
from etsy_listings.core.config.settings import RetentionSettings
from etsy_listings.core.errors import ConflictError, RefusedError
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.backups import NOW, OTHER_ID, PASSWORD, WORKSPACE_ID, Backups
from tests.support.environment import clear_env
from tests.support.repository_files import FakeRepository, files

DISK_FULL = ResticError("restic: Fatal: disk full", exit_code=1)


@dataclass
class _Provisioner(Backups):
    told: list[Path | None] = field(default_factory=list)
    """What ``trying`` heard."""
    asked: list[Source] = field(default_factory=list)
    """Each time the seller was asked for a password."""

    def set_up(
        self, source: Source, *, destinations: tuple[Path, ...] = (), interval_hours: int = 12
    ) -> Provisioned:
        """As Setup asks: a whole new block, the form's password."""
        block = NewBlock(destinations, interval_hours, RetentionSettings())
        password = PasswordSource.typed(PASSWORD)
        return self._provision(Provisioning(self.storage, source, password, new_block=block))

    def replace(
        self,
        source: Source,
        storage: Path | None = None,
        *,
        answer: str | None = PASSWORD,
        revision: str | None = None,
    ) -> Provisioned:
        """As the missing banner and ``backup init`` ask: the saved block, the
        stored password or else ``answer``."""

        def ask(source: Source) -> str | None:
            self.asked.append(source)
            return answer

        password = PasswordSource.stored_or(ask)
        return self._provision(Provisioning(storage or self.storage, source, password, revision))

    def _provision(self, asked: Provisioning) -> Provisioned:
        return provision(self.workspace, asked, self.environment, trying=self.told.append)

    def everything(self) -> dict[str, bytes | None]:
        """Every file under ``tmp``, and every folder as None."""
        folders = {path.as_posix(): None for path in self.tmp.rglob("*") if path.is_dir()}
        return folders | files(self.tmp)

    @contextmanager
    def nothing_changes(self) -> Iterator[None]:
        before = self.everything()
        yield
        assert self.everything() == before

    def copy(self, name: str, *labels: str, repository_id: str = "fake") -> Path:
        """A destination copy with one backup per label."""
        copy = FakeRepository(self.tmp / name, repository_id=repository_id)
        for label in labels:
            copy.backup(label)
        return copy.root


@pytest.fixture
def backups(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> _Provisioner:
    """Backups off, and a restic that only :data:`PASSWORD` opens."""
    clear_env(monkeypatch, BACKUP_PASSWORD_VAR)
    backups = _Provisioner(workspace)
    monkeypatch.setenv(RESTIC_BINARY_ENV_VAR, str(backups.tmp / "restic"))
    backups.restic.password = PASSWORD
    return backups


@pytest.fixture
def saved(backups: _Provisioner) -> _Provisioner:
    """A saved block whose repository is missing, without a stored password."""
    backups.configure(password=None)
    return backups


# ------------------------------------------------------------------ refusals


@contextmanager
def _refused[E: Exception](
    backups: _Provisioner, error: type[E], words: str
) -> Iterator[pytest.ExceptionInfo[E]]:
    """Refused before anything is written or restic runs."""
    with backups.nothing_changes(), pytest.raises(error, match=words) as caught:
        yield caught
    assert backups.restic.operations == []


def test_a_storage_folder_that_cannot_be_new_is_refused_before_anything_is_asked(
    saved: _Provisioner,
) -> None:
    offline = saved.tmp / "offline-drive" / "backups"
    cloud = saved.copy("cloud", "first")
    saved.storage.mkdir()
    (saved.storage / "holiday.jpg").write_bytes(b"mine")
    holds = "already holds files. Choose an empty or new folder."

    for source in (NewRepository(), DestinationCopy((cloud,))):
        with _refused(saved, ConflictError, holds) as full:
            saved.replace(source)
        assert str(full.value) == f"{saved.storage} {holds}"
        with _refused(saved, RefusedError, "does not exist"):
            saved.replace(source, offline)
    with _refused(saved, ConnectRefusedError, "separate from the source"):
        saved.replace(DestinationCopy((cloud,)), cloud / "inside")
    assert saved.asked == []


@pytest.mark.parametrize("holds", ["config", "keys", "data", "snapshots", "index"])
def test_a_new_repository_is_refused_while_a_destination_holds_a_copy(
    backups: _Provisioner, holds: str
) -> None:
    """A new repository would leave the old copy looking changed, and a
    repair would then let the copy delete it: Connect is the way back."""
    (cloud,) = backups.folders("cloud")
    if holds == "config":
        (cloud / holds).write_bytes(b"{}")
    else:
        (cloud / holds).mkdir()

    with _refused(backups, DestinationHoldsRepositoryError, "Use Connect") as refused:
        backups.replace(NewRepository())

    assert refused.value.destination == cloud


def test_a_folder_without_a_repository_is_not_connected(saved: _Provisioner) -> None:
    pictures = saved.tmp / "pictures"
    pictures.mkdir()

    with _refused(saved, ConnectRefusedError, "not a restic repository"):
        saved.replace(DestinationCopy((pictures,)))


def test_backups_off_or_already_set_up_are_refused(backups: _Provisioner) -> None:
    with _refused(backups, ConflictError, "has no backup: block\\. Add one naming"):
        backups.replace(NewRepository())
    backups.configure(password=None)
    with _refused(backups, BackupsSetUpError, "already set up"):
        backups.set_up(NewRepository())


def test_a_stale_revision_is_refused_before_restic_runs(saved: _Provisioner) -> None:
    """The save is the last step, so it is checked first: a copy that may
    take many minutes is never spent on a stale page."""
    old = read_settings(saved.workspace).revision
    saved.configure(password=None, interval_hours=6)

    with _refused(saved, DocumentRevisionConflictError, "changed on disk"):
        saved.replace(NewRepository(), revision=old)


def test_an_invalid_block_is_refused_by_field_before_restic_runs(backups: _Provisioner) -> None:
    with _refused(backups, InvalidDocumentEditError, "4, 6, 12, 24 or 48") as invalid:
        backups.set_up(NewRepository(), interval_hours=5)

    assert "backup.interval_hours" in invalid.value.field_errors


def test_a_missing_short_or_overridden_password_is_refused(
    backups: _Provisioner, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = backups.copy("cloud", "first")
    with monkeypatch.context() as patch:
        patch.setenv(BACKUP_PASSWORD_VAR, "another password entirely")
        with _refused(backups, RefusedError, "overrides the saved password"):
            backups.set_up(NewRepository())

    backups.configure(password=None)
    with _refused(backups, RefusedError, "Enter a password"):
        backups.replace(NewRepository(), answer=None)
    with _refused(backups, RefusedError, "12 characters"):
        backups.replace(NewRepository(), answer="short")
    with _refused(backups, ConnectPasswordError, "Enter the password"):
        backups.replace(DestinationCopy((cloud,)), answer=None)


# ------------------------------------------------------------------ the order


def test_the_password_is_stored_first_the_repository_built_beside_and_the_block_saved_last(
    backups: _Provisioner,
) -> None:
    storage, settings = backups.storage, backups.workspace.settings_file()
    env = backups.workspace.root / layout.ENV_FILE

    def staged() -> int:
        return sum(STAGING_MARK in path.name for path in backups.tmp.iterdir())

    def started(operation: str) -> None:
        assert operation == "init"
        assert PASSWORD in env.read_text(encoding="utf-8")
        assert not settings.exists(), "the block is saved only once the repository is there"
        assert not storage.exists(), "the repository takes the folder's name whole"
        assert staged() == 1

    backups.restic.on_start = started

    done = backups.set_up(NewRepository())

    assert backups.restic.operations == ["init"]
    assert (done.brought, done.stored_password, done.workspace_id.notice) == (
        Created("f00d"),
        True,
        None,
    )
    assert (storage / "config").is_file()
    assert staged() == 0
    saved = backup_settings(backups.workspace)
    assert (saved.repository, saved.workspace_id) == (storage, done.workspace_id.value)


def test_a_stored_password_is_used_without_asking_or_storing_it_again(
    backups: _Provisioner,
) -> None:
    backups.configure()
    env = (backups.workspace.root / layout.ENV_FILE).read_bytes()

    done = backups.replace(NewRepository())

    assert (backups.asked, done.stored_password) == ([], False)
    assert (backups.workspace.root / layout.ENV_FILE).read_bytes() == env


# --------------------------------------------- failure leaves nothing behind


@pytest.mark.parametrize("existed", [False, True])
@pytest.mark.parametrize("entry", ["set-up", "missing"])
def test_a_failed_init_leaves_the_workspace_as_it_was(
    backups: _Provisioner, entry: str, *, existed: bool
) -> None:
    if existed:
        backups.storage.mkdir()
    if entry == "missing":
        backups.configure(password=None)
    else:
        older = f"# mine\n{BACKUP_PASSWORD_VAR}=an older password\n"
        (backups.workspace.root / layout.ENV_FILE).write_bytes(older.encode())
    backups.restic.fail("init", DISK_FULL)
    attempt = backups.set_up if entry == "set-up" else backups.replace

    with backups.nothing_changes(), pytest.raises(ResticError, match="disk full"):
        attempt(NewRepository())


@pytest.mark.parametrize("stored", [False, True])
def test_a_wrong_password_stops_at_the_first_copy_and_says_where_it_came_from(
    backups: _Provisioner, *, stored: bool
) -> None:
    """Every copy of one repository has the same keys."""
    backups.configure(password=PASSWORD if stored else None)
    copies = backups.copy("icloud", "first"), backups.copy("nas", "first")
    backups.restic.password = "the old machine's password"

    with backups.nothing_changes(), pytest.raises(ConnectPasswordError) as refused:
        backups.replace(DestinationCopy(copies))

    assert refused.value.source == copies[0]
    assert (f"Set {BACKUP_PASSWORD_VAR} there" in str(refused.value)) is stored
    assert backups.restic.operations == ["verify_password"]


def test_a_copy_that_fails_its_check_leaves_nothing_behind(saved: _Provisioner) -> None:
    cloud = saved.copy("cloud", "first")
    saved.restic.fail("check", ResticError("restic: pack is missing", exit_code=1))

    with saved.nothing_changes(), pytest.raises(ConnectRefusedError, match="pack is missing"):
        saved.replace(DestinationCopy((cloud,)))


@pytest.mark.parametrize("existed", [False, True])
def test_a_save_refused_after_the_copy_takes_the_copy_and_the_password_back(
    saved: _Provisioner, *, existed: bool
) -> None:
    """Another edit lands while the copy runs: the save refuses it as stale,
    and the folder the seller named is left as it was, empty or absent."""
    if existed:
        saved.storage.mkdir()
    cloud = saved.copy("cloud", "first")
    settings = saved.workspace.settings_file().relative_to(saved.tmp).as_posix()
    before = saved.everything()

    def edited_meanwhile(operation: str) -> None:
        if operation == "check":
            saved.configure(password=None, interval_hours=6)

    saved.restic.on_start = edited_meanwhile

    with pytest.raises(DocumentRevisionConflictError):
        saved.replace(DestinationCopy((cloud,)))

    edited = saved.workspace.settings_file().read_bytes()
    assert saved.everything() == before | {settings: edited}


# -------------------------------------------------------------------- copies


def test_the_copy_is_one_way_into_the_folder_the_seller_confirmed(saved: _Provisioner) -> None:
    cloud = saved.copy("cloud", "first")
    chosen = saved.tmp / "chosen"
    before = saved.everything()

    done = saved.replace(DestinationCopy((cloud,)), chosen)

    after = saved.everything()
    assert files(chosen) == files(cloud)
    assert {path for path in before if before[path] != after.get(path)} == {
        saved.workspace.settings_file().relative_to(saved.tmp).as_posix()
    }
    assert {path.name for path in saved.tmp.iterdir()} == {"workspace", "cloud", "chosen"}
    assert backup_settings(saved.workspace).repository == chosen
    assert done.stored_password is True
    assert PASSWORD in (saved.workspace.root / layout.ENV_FILE).read_text(encoding="utf-8")


def test_of_several_copies_it_connects_the_complete_one_that_passes_a_check(
    backups: _Provisioner,
) -> None:
    """One copy still syncing (every file it has, the others have too) is
    never the source; of the complete ones, one failing a check is passed
    over."""
    syncing = backups.copy("icloud", "first")
    failing = backups.copy("nas", "first", "second")
    passing = backups.copy("usb", "first", "second")

    def first_check_fails(operation: str) -> None:
        if operation == "check" and backups.restic.ran("check") == 1:
            raise ResticError("restic: pack is missing", exit_code=1)

    backups.restic.on_start = first_check_fails
    copies = syncing, failing, passing

    done = backups.set_up(source_for(copies), destinations=copies)

    assert backups.told == [failing, passing]
    assert isinstance(done.brought, Connected)
    assert done.brought.source == passing


def test_with_no_copy_in_the_destinations_the_source_is_a_new_repository(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()

    assert source_for((tmp_path / "new", tmp_path / "empty")) == NewRepository()


def test_destinations_set_up_must_not_choose_between_are_refused(backups: _Provisioner) -> None:
    partial = backups.copy("partial", "first")
    (partial / "config").unlink()
    icloud, nas = backups.copy("icloud", "one"), backups.copy("nas", "two")
    another = backups.copy("another", "one", repository_id="another")

    with pytest.raises(RefusedError, match="no config file"):
        source_for((partial,))
    with pytest.raises(RefusedError, match="two different backup repositories"):
        source_for((icloud, another))
    with pytest.raises(RefusedError, match="each has files the other lacks"):
        source_for((icloud, nas))


# --------------------------------------------------------------- workspace ID


@pytest.mark.parametrize(
    ("saved_id", "tags", "chosen", "notice"),
    [
        ("no block", [None, WORKSPACE_ID], WORKSPACE_ID, None),
        ("no block", [WORKSPACE_ID, OTHER_ID], None, SEVERAL_WORKSPACES),
        (None, [OTHER_ID], OTHER_ID, None),
        (WORKSPACE_ID, [OTHER_ID], WORKSPACE_ID, None),
    ],
)
def test_a_saved_workspace_id_is_kept_or_else_the_one_a_copy_carries_is_adopted(
    backups: _Provisioner,
    saved_id: str | None,
    tags: list[str | None],
    chosen: str | None,
    notice: str | None,
) -> None:
    """ADR-0061: untagged snapshots are not counted, and several IDs are not
    guessed between: a ``chosen`` of None is a new ID."""
    source = DestinationCopy((backups.copy("cloud", "first"),))
    for tag in tags:
        backups.restic.add_snapshot(NOW - timedelta(days=1), tag)
    attempt: Callable[[Source], Provisioned] = backups.set_up
    if saved_id != "no block":
        backups.configure(password=None, workspace_id=saved_id)
        attempt = backups.replace

    done = attempt(source)

    settled = backup_settings(backups.workspace).workspace_id
    assert settled == chosen or (chosen is None and settled not in (None, *tags))
    assert isinstance(done.brought, Connected)
    assert done.brought.notice == notice
