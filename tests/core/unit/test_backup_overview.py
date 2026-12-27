"""Each warning the backup status raises (workspace-backup spec, *Status and
warnings*), and that it clears once the problem does: the status is worked
out afresh from the state, the history and restic's snapshots each time, so
there is nothing to dismiss."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest

from etsy_listings.core.application.backup_overview import (
    BackupFacts,
    RepositoryReading,
    backup_overview,
    short_problem,
)
from etsy_listings.core.backup.destinations import ChangedFile
from etsy_listings.core.backup.repository import Snapshot
from etsy_listings.core.backup.state import BackupState, CheckResult, DestinationState, RunRecord
from etsy_listings.core.config.settings import BackupSettings

NOW = datetime(2026, 11, 23, 9, 0, tzinfo=UTC)
CLOUD = Path("/cloud/backups")
CHANGED = ChangedFile("data/7c/7c41", 16_800_000, 16_100_000)


def _ago(hours: float) -> datetime:
    return NOW - timedelta(hours=hours)


def _snapshots(*hours_ago: float) -> RepositoryReading:
    taken = [Snapshot("a" * 64, "aaaaaaaa", _ago(hours), ("/w",), "pc") for hours in hours_ago]
    return RepositoryReading(missing=False, snapshots=tuple(taken))


def _run(outcome: Literal["succeeded", "failed", "stopped"], hours_ago: float) -> RunRecord:
    at = _ago(hours_ago)
    return RunRecord(
        repository="/backups", started_at=at, finished_at=at, outcome=outcome, message="No key"
    )


def _state(cloud: DestinationState, *, check_ok: bool = True) -> BackupState:
    check = CheckResult(at=NOW, ok=check_ok, message="Pack a3f9 is damaged")
    return BackupState(repository="/backups", last_check=check, destinations={str(CLOUD): cloud})


HEALTHY = BackupFacts(
    settings=BackupSettings(repository=Path("/backups"), destinations=(CLOUD,)),
    state=_state(DestinationState(last_copy=_ago(1))),
    runs=[_run("succeeded", 1)],
    reading=_snapshots(1),
    running=None,
    now=NOW,
)
FAILED = "failed: The last backup failed: No key"


@pytest.mark.parametrize(
    ("change", "warning"),
    [
        ({}, None),
        ({"settings": None}, "off: Backups are off."),
        (
            {"reading": RepositoryReading(missing=True)},
            f"repository_missing: Backup repository not found at {Path('/backups')}. "
            "Backups have stopped.",
        ),
        ({"reading": _snapshots(25)}, "stale: The last backup is more than a day old."),
        ({"reading": _snapshots(25, 1)}, None),
        ({"runs": [_run("stopped", 1)]}, None),
        ({"runs": [_run("failed", 2)]}, FAILED),
        ({"runs": [_run("failed", 2), _run("stopped", 1)]}, FAILED),
        ({"runs": [_run("failed", 2), _run("succeeded", 1)]}, None),
        (
            {"state": _state(DestinationState(last_copy=NOW), check_ok=False)},
            "failed: The last check of the backup storage folder failed: Pack a3f9 is damaged",
        ),
        (
            {"runs": [], "state": _state(DestinationState(last_copy=NOW), check_ok=False)},
            "failed: The last check of the backup storage folder failed: Pack a3f9 is damaged",
        ),
    ],
)
def test_a_warning_lasts_as_long_as_its_problem(
    change: dict[str, Any], warning: str | None
) -> None:
    warnings = backup_overview(replace(HEALTHY, **change)).warnings

    assert [f"{w.kind}: {w.message}" for w in warnings] == ([warning] if warning else [])
    # The Backup page alone says that backups are off.
    assert all(w.banner == (w.kind != "off") for w in warnings)


@pytest.mark.parametrize(
    ("cloud", "kinds"),
    [
        (DestinationState(), ["behind"]),
        (DestinationState(last_copy=_ago(40)), ["behind"]),
        # Behind by an hour's snapshot only: not yet a day.
        (DestinationState(last_copy=_ago(20)), []),
        (DestinationState(last_copy=_ago(0.5)), []),
        (DestinationState(last_copy=NOW, changed=(CHANGED,)), ["changed"]),
        (DestinationState(last_copy=NOW, unexpected=("index/a3f9 2",)), ["changed"]),
    ],
)
def test_a_destination_warns_until_it_catches_up_or_is_repaired(
    cloud: DestinationState, kinds: list[str]
) -> None:
    facts = replace(HEALTHY, reading=_snapshots(30, 1), state=_state(cloud))
    warnings = backup_overview(facts).warnings
    assert all(w.banner for w in warnings)
    assert [(w.kind, w.destination) for w in warnings] == [(kind, str(CLOUD)) for kind in kinds]


def test_the_next_backup_and_the_folder_repair_would_set_files_aside_in() -> None:
    overview = backup_overview(HEALTHY)
    assert (overview.last_success, overview.next_due) == (_ago(1), _ago(-11))
    assert overview.destinations[0].set_aside is None

    state = _state(DestinationState(changed=(CHANGED,)))
    (cloud,) = backup_overview(replace(HEALTHY, state=state)).destinations
    today = NOW.astimezone().date().isoformat()
    assert cloud.changed == (CHANGED,)
    assert cloud.set_aside == str(CLOUD.with_name(f"backups-set-aside-{today}"))


@pytest.mark.parametrize(
    ("path", "name"),
    [
        (Path("C:/Users/me/iCloudDrive/studio-backups"), "iCloud Drive"),
        (Path("E:/studio-backups"), "studio-backups"),
        (Path("/"), "Folder"),
    ],
)
def test_a_destination_is_named_for_icloud_or_its_folder(path: Path, name: str) -> None:
    settings = BackupSettings(repository=Path("/backups"), destinations=(path,))
    (shown,) = backup_overview(replace(HEALTHY, settings=settings)).destinations
    assert (shown.name, shown.icloud) == (name, name == "iCloud Drive")


@pytest.mark.parametrize(
    ("problem", "short"),
    [
        ("Folder not found: E:/b. It is caught up once it is back.", "Folder not found"),
        ("Access is denied.", "Access is denied"),
        ("The backup storage folder could not be listed: [WinError 5]", "Not copied"),
        (None, None),
    ],
)
def test_a_copy_problem_is_shortened_for_its_pill(problem: str | None, short: str | None) -> None:
    assert short_problem(problem) == short
