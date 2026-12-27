"""The real restic adapter (workspace-backup plan, PR 2 and P6): each
repository operation's argv, and how restic's ``--json`` lines and exit
codes become the interface's figures, summaries and errors.

Driven through a scripted launcher that replays restic's real ``--json``
lines (restic 0.19.1's, trimmed to the keys read): each exit code becomes a
typed error carrying restic's message, cancel stops the process, and the
password reaches restic only through its environment. This and the tests
that run restic itself are the only ones that see argv; behaviour tests use
``tests/support/restic.py``'s in-memory repository.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.backup.repository import (
    BackupFigures,
    BackupSummary,
    ResticCancelledError,
    ResticError,
    RestoreProgress,
    Snapshot,
    WrongPasswordError,
)
from etsy_listings.core.backup.restic import Restic, launch_process
from etsy_listings.core.config.settings import RetentionSettings

from tests.support.backups import PASSWORD, WORKSPACE_ID

BINARY = Path("/opt/restic/restic")
REPOSITORY = Path("/srv/backups")
WORKSPACE = Path("/workspace")


# --------------------------------------------------- the scripted launcher


@dataclass
class Reply:
    """What one run of restic answers, and the process that answers it."""

    stdout_lines: Sequence[Any] = ()
    """Each item is one stdout line: a string as is, anything else as JSON."""
    exit_code: int = 0
    message: str = ""
    """restic's last stderr line when a command fails under ``--json``."""
    hang: bool = False
    """Keep running after the last line until stopped, like a long backup."""
    stopped: threading.Event = field(default_factory=threading.Event)

    @property
    def stdout(self) -> Iterator[str]:
        for line in self.stdout_lines:
            yield (line if isinstance(line, str) else json.dumps(line)) + "\n"
        if self.hang:
            self.stopped.wait(10)

    def wait(self) -> int:
        return 1 if self.stopped.is_set() else self.exit_code

    def stderr(self) -> str:
        error = {"message_type": "exit_error", "code": self.exit_code, "message": self.message}
        return f"noise\n{json.dumps(error)}" if self.message else "panic\ngoroutine 1"

    def stop(self) -> None:
        self.stopped.set()


class _Scripted(Restic):
    """The adapter over a launcher that answers in order with ``replies``."""

    def __init__(self, *replies: Reply, cancel: threading.Event | None = None) -> None:
        self.replies = replies
        self.launches: list[tuple[list[str], dict[str, str]]] = []
        super().__init__(BINARY, REPOSITORY, PASSWORD, cancel, launch=self._answer)

    def _answer(self, argv: Sequence[str], env: Mapping[str, str]) -> Reply:
        self.launches.append((list(argv), dict(env)))
        return self.replies[len(self.launches) - 1]

    @property
    def commands(self) -> list[list[str]]:
        """Each launch's argv after the binary and the global flags."""
        flags = [str(BINARY), "--repo", str(REPOSITORY), "--json"]
        assert all(argv[:4] == flags for argv, _ in self.launches)
        return [argv[4:] for argv, _ in self.launches]


STATUS = {"message_type": "status", "total_files": 10, "files_done": 5}
SUMMARY = {"message_type": "summary", "snapshot_id": "0d4f8513", "data_added": 41_000_000}
UNREADABLE = "Warning: at least one source file could not be read"
LOCKED = "Fatal: unable to create lock in backend: repository is already locked"


def _snapshot(*paths: str) -> Snapshot:
    return Snapshot("a" * 64, "aaaaaaaa", datetime(2026, 11, 23, tzinfo=UTC), paths, "pc")


# ---------------------------------------------------------- the processes


def test_the_password_reaches_restic_only_through_its_environment(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A password file or command inherited from the shell would make restic
    refuse to start, or open the repository with someone else's key. restic
    does not echo the password, but its messages quote whatever it was given;
    a message that did would be redacted, not repeated."""
    caplog.set_level(logging.DEBUG)
    inherited = ("PASSWORD_FILE", "PASSWORD_COMMAND", "REPOSITORY", "REPOSITORY_FILE")
    for name in inherited:
        monkeypatch.setenv(f"RESTIC_{name}", "/elsewhere")
    restic = _Scripted(Reply(exit_code=1, message=f"Fatal: bad flag {PASSWORD}"))

    with pytest.raises(ResticError, match="Fatal: bad flag") as caught:
        restic.snapshots()

    ((argv, env),) = restic.launches
    assert env["RESTIC_PASSWORD"] == PASSWORD
    assert not {f"RESTIC_{name}" for name in inherited} & set(env)
    assert "restic" in caplog.text
    for shown in (*argv, caplog.text, str(caught.value), repr(restic)):
        assert PASSWORD not in shown


@pytest.mark.parametrize(
    ("code", "message", "error"),
    [
        (12, "Fatal: wrong password or no key found", WrongPasswordError),
        (10, "Fatal: repository does not exist", ResticError),
        (11, LOCKED, ResticError),
        (1, "Fatal: create repository at /srv/backups failed", ResticError),
        (2, "", ResticError),
    ],
)
def test_each_exit_code_becomes_its_error_with_restics_message(
    code: int, message: str, error: type[ResticError]
) -> None:
    with pytest.raises(error) as caught:
        _Scripted(Reply(exit_code=code, message=message)).snapshots()

    assert type(caught.value) is error
    assert caught.value.exit_code == code
    # Without a JSON message, the end of stderr says what happened.
    assert (message or "goroutine 1") in str(caught.value)


def test_a_binary_that_cannot_start_is_reported_by_path() -> None:
    def missing(argv: object, env: object) -> Reply:
        raise FileNotFoundError(2, "No such file or directory")

    with pytest.raises(ResticError) as caught:
        Restic(BINARY, REPOSITORY, PASSWORD, launch=missing).snapshots()

    assert str(BINARY) in str(caught.value)


@pytest.mark.parametrize("cancelled", [True, False])
def test_stopping_or_abandoning_a_stream_stops_the_process(*, cancelled: bool) -> None:
    cancel = threading.Event()
    reply = Reply(["unexpected banner", STATUS], hang=True)
    lines = _Scripted(reply, cancel=cancel).stream("backup")

    assert next(lines) == STATUS, "each line arrives as restic prints it"
    if cancelled:
        cancel.set()
        with pytest.raises(ResticCancelledError):
            list(lines)
    else:
        lines.close()

    assert reply.stopped.is_set()


@pytest.mark.parametrize("command", [Restic.prune, Restic.check])
def test_a_cancelled_command_does_not_launch_restic(command: Callable[..., object]) -> None:
    cancel = threading.Event()
    cancel.set()
    restic = _Scripted(cancel=cancel)

    with pytest.raises(ResticCancelledError):
        command(restic)

    assert restic.launches == []


def test_a_cancel_after_the_command_finished_changes_nothing() -> None:
    cancel = threading.Event()
    reply = Reply([STATUS])

    assert _Scripted(reply, cancel=cancel).run("check") == [STATUS]
    cancel.set()
    for thread in threading.enumerate():
        if thread.name == "restic-cancel":
            thread.join(timeout=5)

    assert not reply.stopped.is_set()


# --------------------------------------------------------- the operations


def test_init_returns_the_new_repositorys_id() -> None:
    restic = _Scripted(Reply([{"message_type": "initialized", "id": "62d06b01"}]))

    assert restic.init() == "62d06b01"
    assert restic.commands == [["init"]]


def test_snapshots_are_parsed_oldest_first_with_or_without_a_lock() -> None:
    older = {
        "time": "2026-11-23T20:13:10.6584313+01:00",
        "paths": ["C:\\Users\\Admin\\workspace"],
        "hostname": "ELISDESKTOP",
        "summary": {"total_files_processed": 1204, "total_bytes_processed": 20480},
        "id": "e" * 64,
        "short_id": "eeeeeeee",
    }
    newer = {"time": "2026-11-24T08:00:00Z", "id": "f" * 64, "short_id": "ffffffff"}
    restic = _Scripted(
        Reply([[newer | {"tags": ["by-hand", f"workspace:{WORKSPACE_ID}"]}, older]]), Reply([[]])
    )

    assert restic.snapshots() == (
        Snapshot(
            id="e" * 64,
            short_id="eeeeeeee",
            time=datetime(2026, 11, 23, 20, 13, 10, 658431, tzinfo=timezone(timedelta(hours=1))),
            paths=("C:\\Users\\Admin\\workspace",),
            hostname="ELISDESKTOP",
            files=1204,
            size=20480,
        ),
        Snapshot(
            id="f" * 64,
            short_id="ffffffff",
            time=datetime(2026, 11, 24, 8, tzinfo=UTC),
            paths=(),
            hostname="",
            workspace_id=WORKSPACE_ID,
        ),
    )
    assert restic.snapshots(lock=False) == ()
    assert restic.commands == [["snapshots"], ["--no-lock", "--no-cache", "snapshots"]]


def test_a_backup_names_the_folder_and_each_exclude_and_reports_progress() -> None:
    restic = _Scripted(Reply([STATUS, SUMMARY]))
    heard: list[BackupFigures] = []

    summary = restic.back_up(
        WORKSPACE, workspace_id=WORKSPACE_ID, excludes=("*.tmp", ".cache/*"), progress=heard.append
    )

    assert restic.commands == [
        [
            *("backup", str(WORKSPACE), "--tag", f"workspace:{WORKSPACE_ID}"),
            *("--exclude", "*.tmp", "--exclude", ".cache/*"),
        ]
    ]
    assert heard == [BackupFigures(files_done=5, files_total=10)]
    assert summary == BackupSummary(snapshot_id="0d4f8513", data_added=41_000_000)


def test_a_backup_that_could_not_read_some_files_needs_a_snapshot_to_complete() -> None:
    """Exit code 3: the snapshot, when one was made, is without the files named."""
    item = "C:\\workspace\\runs.db"
    skipped = {"message_type": "error", "error": {"message": "Access is denied"}, "item": item}
    restic = _Scripted(
        Reply([skipped, SUMMARY], exit_code=3, message=UNREADABLE),
        Reply([skipped], exit_code=3, message=UNREADABLE),
    )

    summary = restic.back_up(WORKSPACE, workspace_id=WORKSPACE_ID)
    with pytest.raises(ResticError, match="could not be read"):
        restic.back_up(WORKSPACE, workspace_id=WORKSPACE_ID)

    assert summary == BackupSummary("0d4f8513", 41_000_000, (f"{item}: Access is denied",))


def test_forget_keeps_only_this_workspace_s_snapshots_grouped_by_its_tag() -> None:
    """One more week and month than the retention names: restic counts the
    current ones. Grouped by the workspace tag, not host and paths."""
    restic = _Scripted(Reply())
    retention = RetentionSettings(keep_within_days=7, weekly=4, monthly=3)

    restic.forget(retention, workspace_id=WORKSPACE_ID)

    assert restic.commands == [
        [
            *("forget", "--tag", f"workspace:{WORKSPACE_ID}", "--group-by", "tags"),
            *("--keep-within", "7d", "--keep-weekly", "5", "--keep-monthly", "4"),
        ]
    ]


def test_prune_check_and_the_password_check_run_one_command_each() -> None:
    restic = _Scripted(
        Reply(["loading all snapshots...", "done"]),
        Reply(),
        Reply(exit_code=11, message=LOCKED),
        Reply([{"version": 2}]),
        Reply(exit_code=12, message="Fatal: wrong password or no key found"),
    )

    restic.prune()
    restic.check()
    with pytest.raises(ResticError, match=LOCKED):
        restic.check()
    restic.verify_password()
    with pytest.raises(WrongPasswordError):
        restic.verify_password()

    config = ["--no-lock", "cat", "config"]
    assert restic.commands == [["prune"], ["check"], ["check"], config, config]


@pytest.mark.parametrize(
    ("paths", "folder"),
    [
        (("C:\\Users\\Admin\\workspace",), ":/C/Users/Admin/workspace"),
        (("/home/admin/workspace",), ":/home/admin/workspace"),
        (("/one", "/two"), ""),
    ],
)
def test_a_restore_writes_a_one_folder_snapshot_s_contents_and_never_overwrites(
    paths: tuple[str, ...], folder: str
) -> None:
    restic = _Scripted(Reply())
    snapshot, target = _snapshot(*paths), Path("/restored")

    restic.restore(snapshot, target)

    assert restic.commands == [
        [
            *("restore", f"{snapshot.id}{folder}", "--target", str(target)),
            *("--overwrite", "never", "--retry-lock", "1h"),
        ]
    ]


def test_a_restore_reports_its_figures_and_estimates_the_time_left() -> None:
    totals = {"total_files": 400, "total_bytes": 8_000_000}
    done = {"files_restored": 100, "bytes_restored": 2_000_000, "seconds_elapsed": 60}
    restic = _Scripted(
        Reply(
            [
                # ``--json`` leaves out fields that are zero.
                {"message_type": "status", "percent_done": 0.02, "total_files": 400},
                {"message_type": "status", "percent_done": 0.25} | totals | done,
                {"message_type": "verbose"},
                {"message_type": "summary", "files_restored": 400, "bytes_restored": 8_000_000},
            ]
        )
    )
    heard: list[RestoreProgress] = []

    last = restic.restore(_snapshot("/workspace"), Path("/restored"), progress=heard.append)

    assert heard == [
        RestoreProgress(fraction=0.02, files_total=400),
        # A quarter done in a minute leaves three.
        RestoreProgress(0.25, 2_000_000, 8_000_000, 100, 400, seconds_left=180),
        RestoreProgress(1.0, 8_000_000, 8_000_000, 400, 400, seconds_left=0),
    ]
    assert last == heard[-1]


# ----------------------------------------------------------- the real launcher


def test_the_real_launcher_stops_a_running_process_promptly() -> None:
    """``launch_process`` owns a real child: stopping it must not wait for the
    child to finish on its own."""
    process = launch_process(
        [sys.executable, "-c", "import time; print('{}', flush=True); time.sleep(60)"],
        dict(os.environ),
    )
    lines = iter(process.stdout)
    assert next(lines).strip() == "{}"

    started = time.monotonic()
    process.stop()
    process.wait()

    assert time.monotonic() - started < 15
    assert list(lines) == []


def test_the_real_launcher_collects_stderr_and_the_exit_code() -> None:
    process = launch_process(
        [sys.executable, "-c", "import sys; print('out'); sys.stderr.write('err'); sys.exit(3)"],
        dict(os.environ),
    )

    assert [line.strip() for line in process.stdout] == ["out"]
    assert process.wait() == 3
    assert process.stderr() == "err"
