"""``naturally-inked-workbench backup`` (workspace-backup spec, *CLI*; plan, PR 2).

Each command is checked here for its prompts, output and exit status; what
init refuses and what a failure leaves behind are
``tests/core/behaviour/test_backup_provisioning.py``'s, and which targets a
restore refuses are ``test_backup_restore.py``'s.

Refusals run without restic. The journeys that create and read a repository
are marked ``restic`` and run the pinned binary against folders in
``tmp_path`` (plan, P3). ``Path.home`` points under ``tmp_path`` throughout,
so nothing reaches the real ``~/.etsy-listings`` (P2).
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from etsy_listings.cli.app import app
from etsy_listings.core.backup.binary import RESTIC_BINARY_ENV_VAR
from etsy_listings.core.backup.state import HISTORY_FILE, STATE_FILE
from etsy_listings.core.config.secrets import BACKUP_PASSWORD_VAR, Secrets
from etsy_listings.core.workspace import layout

from tests.support import scripted as scripted_prompts
from tests.support.backups import PASSWORD, WORKSPACE_ID, configure_backups
from tests.support.environment import clear_env

Script = Callable[[scripted_prompts.Answers], scripted_prompts.Scripted]
LIVE_WORKSPACE = "That's your live workspace. Choose a new, empty folder.\n"


@pytest.fixture(autouse=True)
def app_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where the app keeps restic and the run history, for this test."""
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    clear_env(monkeypatch, BACKUP_PASSWORD_VAR, layout.ROOT_ENV_VAR, RESTIC_BINARY_ENV_VAR)
    return home / ".etsy-listings"


@pytest.fixture
def repository(tmp_path: Path, workspace_root: Path) -> Path:
    """The storage folder a block written by hand names; no password is stored."""
    path = tmp_path / "backups"
    _configure(workspace_root, path, password=None, workspace_id=None)
    return path


def _configure(
    workspace_root: Path,
    repository: Path,
    *,
    password: str | None = PASSWORD,
    workspace_id: str | None = WORKSPACE_ID,
) -> None:
    cloud = repository.with_name("cloud")
    configure_backups(
        workspace_root,
        repository,
        destinations=[cloud],
        password=password,
        workspace_id=workspace_id,
    )


def _run(workspace_root: Path, *args: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["backup", *args, "--root", str(workspace_root)])
    return result.exit_code, result.output


def _ok(workspace_root: Path, *args: str) -> str:
    code, output = _run(workspace_root, *args)
    assert code == 0, output
    return output


# ------------------------------------------------------------- without restic


@pytest.mark.parametrize("command", ["init", "run", "check", "snapshots", "status", "restore"])
def test_without_a_backup_block_each_command_says_backups_are_off(
    workspace_root: Path, tmp_path: Path, command: str
) -> None:
    arguments = ["latest", str(tmp_path / "restored")] if command == "restore" else []

    code, output = _run(workspace_root, command, *arguments)

    assert code == (0 if command == "status" else 1)
    assert "Backups are off" in output
    assert not (workspace_root / layout.ENV_FILE).exists()


@pytest.mark.parametrize(
    ("typed", "again", "problem"),
    [
        ("too-short", None, "at least 12 characters"),
        (PASSWORD, f"{PASSWORD}!", "did not match"),
    ],
)
def test_init_refuses_a_short_or_mistyped_password_and_writes_nothing(
    *,
    workspace_root: Path,
    repository: Path,
    scripted: Script,
    typed: str,
    again: str | None,
    problem: str,
) -> None:
    scripted({"new backup password": typed} | ({"again": again} if again else {}))

    code, output = _run(workspace_root, "init")

    assert code == 1
    assert problem in output
    assert not (workspace_root / layout.ENV_FILE).exists()
    assert not repository.exists()


def test_status_without_restic_installed_says_how_to_get_it(
    workspace_root: Path, repository: Path, app_files: Path
) -> None:
    _configure(workspace_root, repository)

    code, output = _run(workspace_root, "status")

    assert code == 1
    assert str(repository) in output
    assert "backup init" in output
    assert not app_files.exists()


def test_status_names_the_restic_the_settings_name(workspace_root: Path, repository: Path) -> None:
    binary = repository.with_name("restic")
    configure_backups(workspace_root, repository, restic_binary=binary, password=None)

    _code, output = _run(workspace_root, "status")

    assert f"restic:       {binary}" in output


@pytest.mark.usefixtures("repository")
def test_run_without_a_password_fails_and_is_recorded(
    workspace_root: Path, app_files: Path
) -> None:
    code, output = _run(workspace_root, "run")

    assert code == 1
    assert BACKUP_PASSWORD_VAR in output
    assert '"outcome": "failed"' in (app_files / HISTORY_FILE).read_text()


@pytest.mark.parametrize("command", ["init", "run", "check", "snapshots", "status"])
def test_a_storage_folder_in_the_workspace_is_refused(
    workspace_root: Path, app_files: Path, command: str
) -> None:
    _configure(workspace_root, workspace_root / "backups")

    code, output = _run(workspace_root, command)

    assert code == 1
    assert "overlaps" in output
    assert app_files.exists() == (command == "run"), "only a run is recorded"


@pytest.mark.usefixtures("repository")
def test_a_refused_restore_prints_why_and_exits_1(workspace_root: Path) -> None:
    """``/cygdrive/c/...`` from a Cygwin shell names the same folder as
    ``C:/...``, so the live workspace is still refused."""
    drive, folder = workspace_root.drive, workspace_root.as_posix()
    targets = [str(workspace_root)]
    if os.name == "nt":
        targets.append(f"/cygdrive/{drive[0].lower()}{folder.removeprefix(drive)}")

    for target in targets:
        assert _run(workspace_root, "restore", "latest", target) == (1, LIVE_WORKSPACE)


# ---------------------------------------------------------------- with restic


@pytest.fixture
def with_restic(restic_binary: Path, app_files: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert not app_files.exists()
    monkeypatch.setenv(RESTIC_BINARY_ENV_VAR, str(restic_binary))


@pytest.mark.restic
@pytest.mark.usefixtures("with_restic")
def test_init_asks_for_a_password_then_snapshots_and_status_read_the_repository(
    workspace_root: Path, repository: Path, scripted: Script
) -> None:
    script = scripted({"new backup password": PASSWORD, "again": PASSWORD})

    created = _ok(workspace_root, "init")

    settings = (workspace_root / "settings.yaml").read_text(encoding="utf-8")
    assert len(script.asked) == 2
    assert Secrets.load(workspace_root / layout.ENV_FILE).require_backup_password() == PASSWORD
    assert "workspace_id: " in settings
    assert WORKSPACE_ID not in settings, "a new repository gets a new ID"
    assert "password manager" in created
    assert _run(workspace_root, "init")[0] == 1, "the repository is there now"
    assert (workspace_root / "settings.yaml").read_text(encoding="utf-8") == settings

    assert _ok(workspace_root, "snapshots").strip() == "No snapshots yet."
    assert json.loads(_ok(workspace_root, "snapshots", "--json")) == []
    status = _ok(workspace_root, "status")
    cloud = repository.with_name("cloud")
    for shown in (str(repository), str(cloud), "every 12 hours", "0 snapshots"):
        assert shown in status
    assert PASSWORD not in created + status
    report = json.loads(_ok(workspace_root, "status", "--json"))
    assert report | {"restic": None} == {
        "enabled": True,
        "repository": str(repository),
        "destinations": [str(cloud)],
        "interval_hours": 12,
        "retention": {"keep_within_days": 7, "weekly": 4, "monthly": 3},
        "restic": None,
        "snapshots": 0,
        "latest_snapshot": None,
        "problem": None,
    }

    _configure(workspace_root, repository, password="another password")
    code, output = _run(workspace_root, "status")
    assert code == 1
    assert "wrong password" in output
    assert "another password" not in output


@pytest.mark.restic
@pytest.mark.usefixtures("with_restic")
def test_run_backs_up_and_copies_then_restore_and_check_read_the_backup(
    workspace_root: Path, repository: Path, app_files: Path, scripted: Script
) -> None:
    _configure(workspace_root, repository)
    script = scripted({})
    cloud = repository.with_name("cloud")
    cloud.mkdir()
    _ok(workspace_root, "init")
    assert script.asked == [], "the stored password is used without asking"

    output = _ok(workspace_root, "run")

    (snapshot,) = json.loads(_ok(workspace_root, "snapshots", "--json"))
    for shown in ("Pruning", f"snapshot {snapshot['short_id']}", f"Copied to {cloud}."):
        assert shown in output
    assert (cloud / "config").read_bytes() == (repository / "config").read_bytes()
    assert snapshot["short_id"] in _ok(workspace_root, "snapshots")
    assert "1 snapshots, latest" in _ok(workspace_root, "status")
    assert _ok(workspace_root, "check").strip() == "The backup repository has no errors."

    target = repository.with_name("restored")
    assert f"into {target}" in _ok(workspace_root, "restore", "latest", target.as_posix())
    settings = (workspace_root / "settings.yaml").read_bytes()
    assert (target / "settings.yaml").read_bytes() == settings

    for pack in (repository / "data").glob("*/*"):
        pack.unlink()
    code, output = _run(workspace_root, "check")
    assert code == 1
    assert "has no errors" not in output
    assert "restic:" in output
    assert json.loads((app_files / STATE_FILE).read_text())["last_check"]["ok"] is False


@pytest.mark.restic
@pytest.mark.usefixtures("with_restic")
def test_init_connects_the_backup_a_destination_already_holds(
    workspace_root: Path, repository: Path, scripted: Script
) -> None:
    """A new machine: the storage folder is gone, the destination copy is
    there, and the block is written again by hand, so there is no password
    and no workspace ID."""
    _configure(workspace_root, repository)
    cloud = repository.with_name("cloud")
    cloud.mkdir()
    _ok(workspace_root, "init")
    _ok(workspace_root, "run")
    shutil.rmtree(repository)
    (workspace_root / layout.ENV_FILE).unlink()
    _configure(workspace_root, repository, password=None, workspace_id=None)

    scripted({"password of the existing backup": "not the password at all"})
    code, refused = _run(workspace_root, "init")
    assert code == 1, refused
    assert "does not open" in refused
    script = scripted({"password of the existing backup": PASSWORD})
    output = _ok(workspace_root, "init")

    assert f"Copying the backup in {cloud} to {repository}..." in output
    assert f"Connected to the backup in {cloud}: 1 snapshots, copied to {repository}." in output
    assert "password manager" in output
    assert len(script.asked) == 1
    assert Secrets.load(workspace_root / layout.ENV_FILE).require_backup_password() == PASSWORD
    assert (repository / "config").read_bytes() == (cloud / "config").read_bytes()
    settings = (workspace_root / "settings.yaml").read_text(encoding="utf-8")
    assert f"workspace_id: {WORKSPACE_ID}" in settings, "adopted, not new"
