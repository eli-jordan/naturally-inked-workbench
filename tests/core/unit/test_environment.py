"""Every variable answers to its name and its old ``ETSY_LISTINGS_*`` one, and the new wins."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from etsy_listings.cli.app import app
from etsy_listings.cli.design import SERVER_ENV_VAR
from etsy_listings.core.application import credentials
from etsy_listings.core.application.orders.t3_project import SERVER_VAR, run_host_words
from etsy_listings.core.backup.binary import RESTIC_BINARY_ENV_VAR, ResticBinaries
from etsy_listings.core.config.secrets import BACKUP_PASSWORD_VAR, Secrets
from etsy_listings.core.environment import env_names, read_env
from etsy_listings.core.imaging.realesrgan import REALESRGAN_BINARY_ENV_VAR
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.hosting import TELEMETRY_VAR

from tests.support.environment import clear_env

SUFFIXES = {
    layout.ROOT_ENV_VAR: "ROOT",
    SERVER_VAR: "SERVER",
    BACKUP_PASSWORD_VAR: "BACKUP_PASSWORD",
    RESTIC_BINARY_ENV_VAR: "RESTIC_BINARY",
    REALESRGAN_BINARY_ENV_VAR: "REALESRGAN_BINARY",
    TELEMETRY_VAR: "TELEMETRY",
}


@pytest.mark.parametrize(("variable", "suffix"), SUFFIXES.items())
def test_a_variable_is_read_by_either_name_and_the_new_one_wins(
    variable: str, suffix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    new, old = f"NATURALLY_INKED_WORKBENCH_{suffix}", f"ETSY_LISTINGS_{suffix}"
    clear_env(monkeypatch, variable)
    assert read_env(variable) is None

    monkeypatch.setenv(old, "old")
    assert read_env(variable) == "old"
    monkeypatch.setenv(new, "")
    assert read_env(variable) == "old", "empty counts as unset"
    monkeypatch.setenv(new, "new")
    assert read_env(variable) == "new"


def test_another_program_s_variable_has_only_its_own_name() -> None:
    assert env_names("ETSY_KEYSTRING") == ["ETSY_KEYSTRING"]


def test_the_cli_and_the_server_name_one_server_variable() -> None:
    assert SERVER_ENV_VAR == SERVER_VAR


def test_the_root_option_takes_either_name_and_the_new_one_wins(
    workspace_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new, old = env_names(layout.ROOT_ENV_VAR)
    clear_env(monkeypatch, layout.ROOT_ENV_VAR)
    monkeypatch.chdir(tmp_path)

    def plan(**env: str) -> int:
        return CliRunner().invoke(app, ["plan", "take-a-hike"], env=env).exit_code

    assert plan(**{old: str(workspace_root)}) == 0
    assert plan(**{new: str(workspace_root), old: str(tmp_path / "gone")}) == 0
    assert plan(**{new: str(tmp_path / "gone"), old: str(workspace_root)}) == 1


def test_discovery_the_brief_and_restic_prefer_the_new_name(
    workspace_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    values = {
        layout.ROOT_ENV_VAR: str(workspace_root),
        SERVER_VAR: "http://127.0.0.1:8123",
        RESTIC_BINARY_ENV_VAR: str(tmp_path / "restic"),
    }
    for variable, value in values.items():
        new, old = env_names(variable)
        monkeypatch.setenv(old, str(tmp_path / "old"))
        monkeypatch.setenv(new, value)

    assert Workspace.discover(start=tmp_path).root == workspace_root.resolve()
    assert "--server http://127.0.0.1:8123" in run_host_words(tmp_path)
    assert ResticBinaries().locate(None) == tmp_path / "restic"


NEW_PASSWORD, OLD_PASSWORD = env_names(BACKUP_PASSWORD_VAR)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("", {OLD_PASSWORD: "changed"}),
        (f"{OLD_PASSWORD}=old\n", {OLD_PASSWORD: "changed"}),
        (f"{NEW_PASSWORD}=new\n", {NEW_PASSWORD: "changed"}),
        (
            f"{OLD_PASSWORD}=old\n{NEW_PASSWORD}=new\n",
            {OLD_PASSWORD: "old", NEW_PASSWORD: "changed"},
        ),
    ],
    ids=["neither", "old", "new", "both"],
)
def test_a_new_backup_password_replaces_the_one_the_workspace_file_is_read_by(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str, after: dict[str, str]
) -> None:
    clear_env(monkeypatch, BACKUP_PASSWORD_VAR)
    env_file = tmp_path / layout.ENV_FILE
    env_file.write_text(before, encoding="utf-8")
    if before:
        assert Secrets.load(env_file).backup_password == (
            "new" if NEW_PASSWORD in before else "old"
        )

    credentials.store(tmp_path, credentials.BACKUP_PASSWORD, ("changed",))

    lines = env_file.read_text(encoding="utf-8").splitlines()
    assert dict(line.split("=", 1) for line in lines) == after
    assert Secrets.load(env_file).backup_password == "changed"
