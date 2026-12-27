"""Fixed backup API answers, for screens that need backups set up without running restic.

Every time is a fixed offset from the given ``now``, so the page reads the same each run.
Each answer goes through the API's own model, so it carries every default the API sends.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel

from etsy_listings.core.application.backup_overview import BackupOverview
from etsy_listings.server.api.schemas import BackupHistoryResponse, BackupSnapshotsResponse

REPOSITORY = "C:/Users/seller/backup-storage"
ICLOUD = "C:/Users/seller/iCloudDrive/naturally-inked-backup"
USB = "E:/naturally-inked-backup"
WORKSPACE = "C:/Users/seller/naturally-inked-studio-workspace"

Json = dict[str, Any]


def _wire(model: type[BaseModel], body: Json) -> Json:
    return model.model_validate(body).model_dump(mode="json")


def _at(now: datetime, hours: float) -> str:
    return (now + timedelta(hours=hours)).isoformat()


def settings_block() -> Json:
    return {
        "repository": REPOSITORY,
        "destinations": [ICLOUD, USB],
        "interval_hours": 12,
        "retention": {"keep_within_days": 7, "weekly": 4, "monthly": 3},
    }


def _repository(now: datetime, *, missing: bool = False) -> Json:
    return {
        "path": REPOSITORY,
        "missing": missing,
        "password_stored": True,
        "snapshots": 0 if missing else 3,
        "last_prune": None if missing else _at(now, -26),
        "last_check": None if missing else {"at": _at(now, -26), "ok": True},
    }


def _destinations(now: datetime, *, changed: bool) -> list[Json]:
    """A healthy iCloud copy, or one to repair beside a USB drive that is not plugged in."""
    icloud: Json = {
        "path": ICLOUD,
        "name": "iCloud Drive",
        "icloud": True,
        "last_copy": _at(now, -2),
        "last_check": {"at": _at(now, -26), "ok": True},
    }
    if not changed:
        return [icloud]
    truncated = {"name": "data/3a/3a9f0c", "expected_size": 4_194_304, "actual_size": 1_048_576}
    icloud |= {
        "changed": [truncated],
        "unexpected": ["index/5c2e 2"],
        "set_aside": f"{ICLOUD}-set-aside-2026-12-01",
    }
    usb: Json = {
        "path": USB,
        "name": "naturally-inked-backup",
        "last_copy": _at(now, -30),
        "problem": "E:/ could not be reached: the drive is not plugged in.",
        "short_problem": "Not reachable",
        "behind": True,
    }
    return [icloud, usb]


RESTORED = {"fraction": 1.0, "bytes_done": 3_067_833_782, "files_done": 9_874}
HALF_RESTORED = {
    "fraction": 0.42,
    "bytes_done": 1_288_490_189,
    "files_done": 4_210,
    "seconds_left": 340,
}


def _status(
    now: datetime, restore: Json, *, missing: bool = False, changed: bool = False, **more: Any
) -> Json:
    """What every state shares, with one healthy iCloud copy and no warning unless ``more`` or the
    flags say otherwise; ``restore`` is how far the restore got and how it ended."""
    started = {
        "snapshot_id": "a" * 64,
        "snapshot_time": _at(now, -26),
        "target": f"{WORKSPACE}-restore-aaaaaaaa",
        "started_at": _at(now, -1),
        "bytes_total": 3_067_833_782,
        "files_total": 9_874,
    }
    body: Json = {
        "enabled": True,
        "interval_hours": 12,
        "last_success": None if missing else _at(now, -2),
        "next_due": _at(now, 0 if missing else 10),
        "repository": _repository(now, missing=missing),
        "destinations": _destinations(now, changed=changed),
        "warnings": [],
        "password_min_length": 12,
    }
    return _wire(BackupOverview, body | more | {"restore": started | restore})


def status_needing_attention(now: datetime) -> Json:
    """Backed up, with a copy to repair, a copy behind, and a restore that finished."""
    changed = "2 files in the iCloud Drive copy differ from the backup."
    behind = "The naturally-inked-backup copy is 30 hours behind."
    return _status(
        now,
        RESTORED | {"outcome": "succeeded", "finished_at": _at(now, -0.5)},
        changed=True,
        warnings=[
            {"kind": "changed", "message": changed, "destination": ICLOUD},
            {"kind": "behind", "message": behind, "destination": USB},
        ],
    )


def status_running(now: datetime) -> Json:
    """A backup copying to a destination while a restore runs."""
    running = {
        "operation": "backup",
        "started_at": _at(now, -0.1),
        "step": "copying",
        "files_done": 120,
        "files_total": 480,
        "destination": ICLOUD,
    }
    return _status(now, HALF_RESTORED | {"outcome": "running"}, running=running)


def status_repository_missing(now: datetime) -> Json:
    missing = f"There is no backup storage folder at {REPOSITORY}."
    refused = {"message": "The target folder is not empty.", "finished_at": _at(now, -0.5)}
    return _status(
        now,
        RESTORED | {"outcome": "failed"} | refused,
        missing=True,
        warnings=[{"kind": "repository_missing", "message": missing}],
    )


def history(now: datetime) -> Json:
    def run(hours: float, kept_as: str | None = None, **more: Any) -> Json:
        times = {"started_at": _at(now, hours), "finished_at": _at(now, hours + 0.05)}
        names = {ICLOUD: "iCloud Drive", USB: "naturally-inked-backup"} if "copies" in more else {}
        outcome = "failed" if "failed_step" in more else "succeeded"
        return {
            "run": {"repository": REPOSITORY, "outcome": outcome} | times | more,
            "kept_as": kept_as,
            "names": names,
        }

    copied = {"destination": ICLOUD, "outcome": "copied"}
    unplugged = {
        "destination": USB,
        "outcome": "unreachable",
        "message": "E:/ could not be reached.",
    }
    in_use = "designs/locked.psd: the file is in use"
    locked = "the repository is locked by another process"
    runs = [
        run(-2, "recent", snapshot_id="c" * 64, data_added=48_234_496, copies=[copied, unplugged]),
        run(
            -14,
            "recent",
            snapshot_id="b" * 64,
            data_added=1_204,
            warnings=[in_use],
            copies=[copied],
        ),
        run(-20, failed_step="backup", message=locked),
        run(-26, "weekly", snapshot_id="a" * 64, data_added=3_067_833_782),
    ]
    return _wire(BackupHistoryResponse, {"runs": runs})


def snapshots(now: datetime) -> Json:
    def snapshot(char: str, hours: float, files: int, size: int) -> Json:
        return {
            "id": char * 64,
            "short_id": char * 8,
            "time": _at(now, hours),
            "files": files,
            "size": size,
            "restore_target": f"{WORKSPACE}-restore-{char * 8}",
        }

    return _wire(
        BackupSnapshotsResponse,
        {
            "workspace": WORKSPACE,
            "snapshots": [
                snapshot("c", -2, 9_901, 3_116_068_278),
                snapshot("b", -14, 9_880, 3_067_835_000),
                snapshot("a", -26, 9_874, 3_067_833_782),
            ],
        },
    )
