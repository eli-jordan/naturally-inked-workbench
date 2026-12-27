"""Copies the live workspace into the simulator's own, caches included so renders and
Marigold preparations aren't made again, leaving out what could reach the real shop or
belongs to real buyers: the server's state, which holds the orders (every receipt's one record
since ADR-0070) and the conversations, Etsy's sign-in and backups. Of the server's
state it copies only the confirmed batches and the AI proposals, which hold no buyer's data
(ADR-0071)."""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Final

import yaml
from pydantic import BaseModel

from etsy_listings.core.errors import RefusedError
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.atomic import read_bytes_retrying, write_json_atomic
from etsy_listings.core.workspace.sqlite import backup_sqlite, close_workspace_dbs, state_db_at
from etsy_listings.core.workspace.trees import remove_tree

_LEFT_OUT: Final = (layout.STATE_DIR, layout.AUTH_DIR, layout.SIMULATOR_DIR, ".git")
"""Top-level entries never copied. Without ``.auth`` the copy cannot sign in to Etsy, so
nothing in it can rotate the live shop's refresh token."""

_LIVE_CACHE_DB: Final = tuple(layout.CACHE_DB_FILE + suffix for suffix in ("", "-wal", "-shm"))
_DROPPED_SECRET: Final = "ETSY_LISTINGS_BACKUP_PASSWORD"
_KEPT_STATE_TABLES: Final = ("batches", "batch_rows", "proposals")


class CopyRecord(BaseModel):
    copied_from: str
    copied_at: datetime


def default_copy(live: Path) -> Path:
    return live.with_name(f"{live.name}-sim")


def _marker(root: Path) -> Path:
    return root / layout.SIMULATOR_DIR / layout.SIMULATOR_MARKER_FILE


def read_record(root: Path) -> CopyRecord | None:
    try:
        return CopyRecord.model_validate_json(read_bytes_retrying(_marker(root)))
    except (OSError, ValueError):
        return None


def prepare(live: Path, copy: Path, *, reset: bool, now: datetime) -> CopyRecord:
    """The simulator's workspace at ``copy``: made from ``live`` when missing or when
    ``reset``, otherwise the one already there. A folder that exists but was not made here
    is never deleted or written to."""
    live, copy = live.resolve(), copy.resolve()
    if copy == live or copy.is_relative_to(live) or live.is_relative_to(copy):
        raise RefusedError(
            f"the simulator's workspace {copy} must be outside the live workspace {live}"
        )
    if copy.exists():
        record = read_record(copy)
        if record is None:
            raise RefusedError(
                f"{copy} exists but is not a simulator workspace; choose another --workspace"
            )
        if not reset:
            return record
        close_workspace_dbs(copy)
        remove_tree(copy)
    if not (live / layout.SHOP_FILE).is_file():
        raise RefusedError(f"{live} is not a workspace: it has no {layout.SHOP_FILE}")
    left_out = {live: _LEFT_OUT, live / layout.CACHE_DIR: _LIVE_CACHE_DB}
    shutil.copytree(live, copy, ignore=lambda folder, _names: left_out.get(Path(folder), ()))
    _copy_kept_records(live, copy)
    _drop_backups(copy / layout.SETTINGS_FILE)
    _drop_secret(copy / layout.ENV_FILE)
    record = CopyRecord(copied_from=str(live), copied_at=now)
    write_json_atomic(_marker(copy), record.model_dump(mode="json"))
    return record


def _only_reads_live(
    action: int, _arg: str | None, _arg2: str | None, db: str | None, _trigger: str | None
) -> int:
    writes = db == "live" and action != sqlite3.SQLITE_READ
    return sqlite3.SQLITE_DENY if writes else sqlite3.SQLITE_OK


def _copy_table(conn: sqlite3.Connection, table: str) -> None:
    """By column name, since the live file may be from an older version."""
    found = conn.execute(f"SELECT * FROM live.{table} LIMIT 0").description
    names = ", ".join(column[0] for column in found)
    conn.execute(f"INSERT INTO main.{table} ({names}) SELECT {names} FROM live.{table}")


def _copy_kept_records(live: Path, copy: Path) -> None:
    """The cache, the batches' asset folders and the tables that hold no buyer's data, without
    legacy JSON (ADR-0078)."""
    cache = Path(layout.CACHE_DIR, layout.CACHE_DB_FILE)
    if (live / cache).is_file():
        backup_sqlite(live / cache, copy / cache)
    batches = Path(layout.STATE_DIR, layout.BATCHES_DIR)
    for folder in (live / batches).glob("*/"):
        shutil.copytree(folder, copy / batches / folder.name)
    state = Path(layout.STATE_DIR, layout.STATE_DB_FILE)
    if (live / state).is_file():
        try:
            with state_db_at(copy / state).read() as conn:
                conn.execute("ATTACH ? AS live", (str(live / state),))
                conn.set_authorizer(_only_reads_live)
                present = {name for (name,) in conn.execute("SELECT name FROM live.sqlite_master")}
                for table in [kept for kept in _KEPT_STATE_TABLES if kept in present]:
                    _copy_table(conn, table)
                conn.execute("INSERT INTO meta (key, value) VALUES ('legacy_imported', '1')")
        finally:
            close_workspace_dbs(copy)


def _drop_backups(settings: Path) -> None:
    """A copy that kept ``backup:`` would back itself up into the live repository."""
    if not settings.is_file():
        return
    document = yaml.safe_load(settings.read_text(encoding="utf-8")) or {}
    if isinstance(document, dict) and document.pop("backup", None) is not None:
        settings.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def _drop_secret(env: Path) -> None:
    if env.is_file():
        lines = env.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [line for line in lines if line.split("=", 1)[0].strip() != _DROPPED_SECRET]
        env.write_text("".join(kept), encoding="utf-8")
