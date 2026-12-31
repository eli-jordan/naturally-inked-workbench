"""The backup endpoints under ``/api/backup`` and the Setup save through
Admin settings (workspace-backup spec, *Set-up*, *Missing repository*; plan,
PRs 5 and 8), through the app with its lifespan running, so the scheduler is
live beside each request. restic is the in-memory fake unless a test is
marked ``restic``; every folder is under ``tmp_path`` (plan, P2).

These check status codes, the answers' shape and that each request reaches
its operation. What an operation refuses, its order and what it leaves
behind are ``tests/core/behaviour/test_backup_*.py``'s.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.application.backup_repository import (
    SEVERAL_WORKSPACES,
    BackupEnvironment,
    backup_settings,
)
from etsy_listings.core.backup.binary import RESTIC_BINARY_ENV_VAR
from etsy_listings.core.backup.state import DestinationState
from etsy_listings.core.config.secrets import BACKUP_PASSWORD_VAR
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app

from tests.support.ai_runs import wait_for
from tests.support.backups import NOW, OTHER_ID, PASSWORD, WORKSPACE_ID, Backups
from tests.support.environment import clear_env
from tests.support.repository_files import FakeRepository, files, identities

WRONG_PASSWORD = "not the password at all"


@dataclass
class _App(Backups):
    """The backups, and the running app over them: it starts at the first request."""

    running: ExitStack = field(default_factory=ExitStack)
    real_restic: bool = False

    @cached_property
    def client(self) -> TestClient:
        home_only = BackupEnvironment(home=self.tmp / "home")
        environment = home_only if self.real_restic else self.environment
        return self.running.enter_context(
            TestClient(create_app(self.workspace, backup=environment))
        )

    def get(self, path: str = "/api/backup") -> dict[str, Any]:
        response = self.client.get(path)
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    def post(self, action: str, status: int, **body: object) -> dict[str, Any]:
        """POST to ``/api/backup/<action>``, which must answer ``status``."""
        response = self.client.post(f"/api/backup/{action}", json=body)
        assert response.status_code == status, response.text
        answer: dict[str, Any] = response.json()
        return answer

    @property
    def revision(self) -> str:
        revision: str = self.get("/api/admin/settings")["revision"]
        return revision

    def set_up(
        self, *destinations: Path, status: int = 202, password: str = PASSWORD
    ) -> dict[str, Any]:
        """As the Setup form asks for a storage folder and ``destinations``."""
        return self.post(
            "setup",
            status,
            revision=self.revision,
            repository=str(self.storage),
            destinations=[str(path) for path in destinations],
            interval_hours=6,
            retention={"keep_within_days": 7, "weekly": 4, "monthly": 3},
            password=password,
        )

    def first_run(self) -> dict[str, Any]:
        """The history's one entry, once the run that set-up started has ended."""
        wait_for(lambda: len(self.get("/api/backup/history")["runs"]) == 1, timeout=120)
        # The history has the run just before the app is free for the next one.
        wait_for(lambda: self.get()["running"] is None)
        entry: dict[str, Any] = self.get("/api/backup/history")["runs"][0]
        # As text: pytest cuts a dict message short, and the message is the cause.
        assert entry["run"]["outcome"] == "succeeded", json.dumps(entry["run"], indent=2)
        return entry

    def copy(self, name: str) -> Path:
        """A destination copy with one backup, as restored onto a new machine."""
        copy = FakeRepository(self.tmp / name / "backups")
        copy.backup("first")
        return copy.root

    @property
    def env(self) -> str:
        return (self.workspace.root / layout.ENV_FILE).read_text(encoding="utf-8")


@pytest.fixture
def app(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> Iterator[_App]:
    """Backups off, and an app that has not started yet."""
    clear_env(monkeypatch, BACKUP_PASSWORD_VAR)
    with ExitStack() as running:
        app = _App(workspace, running=running)
        # Named, so set-up never downloads restic; the in-memory repository ignores it.
        monkeypatch.setenv(RESTIC_BINARY_ENV_VAR, str(app.tmp / "restic"))
        yield app


# ------------------------------------------------------------------- set-up


def test_set_up_creates_the_repository_and_starts_the_first_backup(app: _App) -> None:
    cloud = app.tmp / "cloud" / "backups"
    cloud.parent.mkdir()
    release = app.restic.hold("back_up")

    answer = app.set_up(cloud)

    assert (answer["enabled"], answer["connected"]) == (True, None)
    wait_for(lambda: app.restic.ran("back_up") == 1)
    assert app.get()["running"]["operation"] == "backup"
    app.post("run", 409)
    release.set()
    assert app.first_run()["kept_as"] == "recent"
    saved = backup_settings(app.workspace)
    assert (saved.repository, saved.destinations) == (app.storage, (cloud,))
    assert saved.interval_hours == 6
    assert saved.workspace_id
    assert PASSWORD in app.env
    assert (app.storage / "config").is_file()
    assert files(cloud).keys() == files(app.storage).keys()
    status = app.get()
    assert status["last_success"] is not None
    assert status["warnings"] == []
    assert status["destinations"][0]["path"] == str(cloud)


def test_set_up_connects_the_backup_a_destination_holds_then_backs_up_into_it(app: _App) -> None:
    cloud = app.copy("cloud")
    before = identities(cloud)
    for owner in (WORKSPACE_ID, OTHER_ID):
        app.restic.add_snapshot(NOW - timedelta(days=1), owner)
    connecting: list[dict[str, Any]] = []
    new = f"snapshots/{hashlib.sha256(b'made here').hexdigest()}"

    def started(operation: str) -> None:
        if operation == "verify_password":
            running = app.client.app.state.services.backups.running  # type: ignore[attr-defined]  # -- TestClient.app is the ASGI app create_app returned
            connecting.append(running.model_dump())
        elif operation == "back_up":
            assert files(app.storage).items() >= files(cloud).items()
            (app.storage / new).write_bytes(b"made here")

    app.restic.on_start = started

    answer = app.set_up(cloud)

    assert answer["connected"] == {
        "destination": str(cloud),
        "snapshots": 2,
        "notice": SEVERAL_WORKSPACES,
    }
    assert [(run["operation"], run["destination"]) for run in connecting] == [
        ("connect", str(cloud))
    ]
    # The copy back only adds the new snapshot: what was there is not touched.
    app.first_run()
    assert app.restic.ran("init") == 0
    after = identities(cloud)
    assert after.items() >= before.items()
    assert set(after) - set(before) == {new}


def test_a_password_that_does_not_open_the_backup_is_refused_on_the_password(app: _App) -> None:
    cloud = app.copy("cloud")
    app.restic.password = "the old machine's password"

    refused = app.set_up(cloud, status=422, password=WRONG_PASSWORD)

    assert WRONG_PASSWORD not in json.dumps(refused)
    assert f"{cloud} already holds a backup" in refused["detail"]
    assert refused["field_errors"] == {"password": refused["detail"]}
    env = app.workspace.root / layout.ENV_FILE
    written = [path for path in (app.workspace.settings_file(), env, app.storage) if path.exists()]
    assert written == [], "nothing was saved, as the message says"


@pytest.mark.restic
def test_set_up_with_restic_creates_a_repository_and_a_new_machine_connects_its_copy(
    app: _App, restic_binary: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the pinned restic itself (plan, P3)."""
    monkeypatch.setenv(RESTIC_BINARY_ENV_VAR, str(restic_binary))
    app.real_restic = True
    app.set_up()
    assert app.first_run()["kept_as"] == "recent"
    assert app.get()["repository"]["snapshots"] == 1

    cloud = app.tmp / "icloud"
    app.storage.rename(cloud)
    app.workspace.settings_file().unlink()
    (app.workspace.root / layout.ENV_FILE).unlink()
    refused = app.set_up(cloud, status=422, password=WRONG_PASSWORD)
    answer = app.set_up(cloud)

    assert "password" in refused["field_errors"]
    assert WRONG_PASSWORD not in json.dumps(refused)
    assert answer["connected"] == {"destination": str(cloud), "snapshots": 1, "notice": None}
    app.post("run", 202)
    wait_for(lambda: app.get()["repository"]["snapshots"] == 2, timeout=120)


COMMENTED = """\
# The seller's own notes stay put.
backup:
  repository: {repository}
  destinations:
    - {first}  # the iCloud copy
    - {second}  # the old NAS
  interval_hours: 12  # twice a day
"""


def test_a_setup_save_keeps_the_comments_and_creates_an_added_destination(app: _App) -> None:
    first, second, third = (app.tmp / name for name in ("icloud", "nas", "usb"))
    first.mkdir()
    second.mkdir()
    path = app.workspace.settings_file()
    path.write_text(
        COMMENTED.format(repository=app.storage, first=first, second=second), encoding="utf-8"
    )
    assert app.get("/api/admin/settings")["backup"]["interval_hours"] == 12

    saved = app.client.patch(
        "/api/admin/settings",
        json={
            "backup_destinations": [str(first), str(third)],
            "backup_interval_hours": 6,
            "backup_retention": {"keep_within_days": 7, "weekly": 8, "monthly": 3},
        },
        headers={"If-Match": app.revision},
    )

    assert saved.status_code == 200, saved.text
    assert saved.json()["backup"]["destinations"] == [str(first), str(third)]
    assert third.is_dir()
    text = path.read_text(encoding="utf-8")
    assert "# The seller's own notes stay put." in text
    assert f"{first}  # the iCloud copy" in text
    assert "the old NAS" not in text
    assert "interval_hours: 6  # twice a day" in text
    assert "weekly: 8" in text


# ------------------------------------------------------ a missing repository


@pytest.mark.parametrize("foreign", [False, True])
def test_a_missing_or_foreign_repository_stops_backups_and_warns(
    app: _App, *, foreign: bool
) -> None:
    app.configure()
    if foreign:
        app.storage.mkdir()
        (app.storage / "holiday.jpg").write_bytes(b"not restic")

    status = app.get()

    (warning,) = status["warnings"]
    assert warning["kind"] == "repository_missing"
    assert f"Backup repository not found at {app.storage}" in warning["message"]
    assert status["repository"]["missing"] is True
    assert status["repository"]["password_stored"] is True
    assert status["next_due"] is None
    app.post("run", 409)
    assert app.restic.ran("back_up") == 0


def test_create_saves_the_confirmed_folder_and_password_and_starts_backing_up(app: _App) -> None:
    cloud, chosen = app.copy("cloud"), app.tmp / "new-backups"
    app.configure(password=None, destinations=[cloud])
    assert app.get()["repository"]["password_stored"] is False
    stale = app.revision
    held = app.post("repository", 409, revision=stale, repository=str(app.storage))
    assert held["connect_from"] == str(cloud)
    app.configure(password=None)
    app.post("repository", 412, revision=stale, repository=str(app.storage))

    asked = {"revision": app.revision, "repository": str(chosen)}
    assert "password" in app.post("repository", 422, **asked)["detail"].lower()
    app.post("repository", 422, **asked, password="short")
    app.post("repository", 202, **asked, password=PASSWORD)

    assert (chosen / "config").is_file()
    assert backup_settings(app.workspace).repository == chosen
    wait_for(lambda: app.get()["last_success"] is not None)
    status = app.get()
    assert status["warnings"] == []
    assert status["repository"]["password_stored"] is True


def test_connect_copies_the_repository_to_local_disk_then_opens_it(app: _App) -> None:
    app.configure(password=None)
    cloud = app.copy("cloud")
    app.restic.password = PASSWORD
    app.restic.add_snapshot(NOW)
    chosen = app.tmp / "local-backups"
    asked = {"revision": app.revision, "source": str(cloud), "repository": str(chosen)}

    refused = app.post("connect", 422, **asked, password=WRONG_PASSWORD)
    assert WRONG_PASSWORD not in json.dumps(refused)
    status = app.post("connect", 200, **asked, password=PASSWORD)

    assert status["repository"]["path"] == str(chosen)
    assert status["repository"]["password_stored"] is True
    assert status["last_success"] is not None
    assert status["warnings"] == []


# ------------------------------------------------------- repair and restore


def test_repair_sets_aside_unexpected_files_and_clears_the_warning(app: _App) -> None:
    FakeRepository(app.storage).backup("first")
    (cloud,) = app.folders("cloud")
    (cloud / "index").mkdir()
    (cloud / "index" / "a3f9 2").write_bytes(b"conflict copy")
    found = DestinationState(last_copy=NOW, unexpected=("index/a3f9 2",))
    app.store.save(app.state.model_copy(update={"destinations": {str(cloud): found}}))
    app.restic.add_snapshot(NOW)
    # An earlier repair the same day: this one takes the next name.
    taken = cloud.with_name(f"cloud-set-aside-{NOW.astimezone().date().isoformat()}")
    taken.mkdir()

    status = app.get()
    repaired = app.post("repair", 200, destination=str(cloud))

    assert [warning["kind"] for warning in status["warnings"]] == ["changed"]
    assert status["destinations"][0]["set_aside"] == f"{taken}-2"
    assert repaired == {
        "set_aside": f"{taken}-2",
        "moved": ["index/a3f9 2"],
        "outcome": "copied",
        "message": None,
    }
    assert app.get()["warnings"] == []
    app.post("repair", 404, destination=str(app.tmp / "x"))


def test_the_restore_dialog_lists_restic_s_snapshots_then_starts_and_stops_one(app: _App) -> None:
    app.configure()
    app.has_repository()
    older, newer = [app.restic.add_snapshot(NOW - timedelta(hours=hours)) for hours in (24, 1)]
    app.restic.hold("restore")
    target = str(app.tmp / "restored")

    listed = app.get("/api/backup/snapshots")
    started = app.post("restore", 202, snapshot=older, target=target)
    wait_for(lambda: app.get()["restore"]["files_done"] == 100)
    app.post("restore", 409, snapshot="latest", target=target)
    stopped = app.post("restore/stop", 200)

    root = app.workspace.root
    assert listed["workspace"] == str(root)
    assert [snapshot["id"] for snapshot in listed["snapshots"]] == [newer, older]
    assert listed["snapshots"][0]["restore_target"] == str(
        root.with_name(f"{root.name}-restore-{newer[:8]}")
    )
    assert app.store.runs() == [], "no run recorded either snapshot"
    assert (started["restore"]["outcome"], started["restore"]["target"]) == ("running", target)
    assert stopped["restore"]["outcome"] == "stopped"
