"""Shared SQLite connection, migration, backup and handle-teardown layer (ADR-0078).

Connections are thread-local and tracked under a module lock so Windows teardown can close
every open handle before ``remove_tree`` or pytest ``tmp_path`` cleanup unlinks the files."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from etsy_listings.core.workspace import layout

if TYPE_CHECKING:
    from etsy_listings.core.workspace.workspace import Workspace

BUSY_TIMEOUT_SECONDS = 5.0
_SIDECAR_SUFFIXES = ("-wal", "-shm")
_CORRUPT_CODES = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})


@dataclass(frozen=True)
class _Handle:
    conn: sqlite3.Connection
    file: tuple[int, int] | None
    # Serializes queries on this thread's connection against cross-thread close_*_dbs teardown:
    # CPython's sqlite3.Connection segfaults if close() races an active execute() on another thread.
    lock: threading.RLock = field(default_factory=threading.RLock)


_REGISTRY_LOCK = threading.RLock()
_HANDLES: dict[tuple[int, WorkspaceDb], _Handle] = {}


def _file_identity(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_dev, stat.st_ino)


def _is_corrupt_error(exc: sqlite3.Error) -> bool:
    return getattr(exc, "sqlite_errorcode", 0) & 0xFF in _CORRUPT_CODES


def _unlink(path: Path, *suffixes: str) -> None:
    for suffix in suffixes:
        with suppress(OSError):
            path.with_name(path.name + suffix).unlink()


def _close_where(chosen: Callable[[Path], bool]) -> None:
    with _REGISTRY_LOCK:
        keys = [key for key in _HANDLES if chosen(key[1].path.resolve())]
        handles = [_HANDLES.pop(key) for key in keys]
    for handle in handles:
        with handle.lock:
            handle.conn.close()


def close_workspace_dbs(root: Path) -> None:
    """Close every open SQLite handle under ``root`` so Windows can unlink the tree (P3)."""
    resolved = root.resolve()
    _close_where(lambda path: path.is_relative_to(resolved))


def close_all_dbs() -> None:
    """Close every tracked SQLite handle in this process (server shutdown and test teardown)."""
    _close_where(lambda _path: True)


def promote_state_snapshot(db_path: Path, snapshot_path: Path) -> None:
    """Atomically promote a restored ``state.snapshot.db`` into ``state.db`` when ``state.db`` is
    absent, clearing any stale WAL/SHM sidecars first (ADR-0078)."""
    with _REGISTRY_LOCK:
        if db_path.exists() or not snapshot_path.is_file():
            return
        for path in (db_path, snapshot_path):
            _unlink(path, *_SIDECAR_SUFFIXES)
        try:
            snapshot_path.replace(db_path)
        except FileNotFoundError:
            if not db_path.is_file():
                raise


def backup_sqlite(source: Path, dest: Path) -> None:
    """Snapshot ``source`` into ``dest`` via SQLite's online backup API, leaving no WAL sidecars.
    Only the owner can read the snapshot (``mkstemp``'s mode): it holds buyers' data."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    os.close(descriptor)
    copy = Path(name)
    try:
        with (
            closing(sqlite3.connect(source, timeout=BUSY_TIMEOUT_SECONDS)) as src,
            closing(sqlite3.connect(copy)) as dst,
        ):
            src.backup(dst)
        copy.replace(dest)
    finally:
        _unlink(copy, "", *_SIDECAR_SUFFIXES)
    _unlink(dest, *_SIDECAR_SUFFIXES)


@contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[None]:
    # The connection's own context manager commits, or rolls back and re-raises.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        yield


def _again[T](attempt: Callable[[], T]) -> T:
    """``attempt``, once more if it found a corrupt disposable file, which is gone by then."""
    try:
        return attempt()
    except sqlite3.DatabaseError as exc:
        if not _is_corrupt_error(exc):
            raise
        return attempt()


def _switch_to_wal(conn: sqlite3.Connection) -> None:
    """SQLite's own timeout doesn't cover this switch: it fails at once while another process
    that has just made the same file is writing to it."""
    deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
    while True:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode & 0xFF != sqlite3.SQLITE_BUSY or time.monotonic() > deadline:
                raise
            time.sleep(0.01)
        else:
            return


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


@dataclass(frozen=True)
class WorkspaceDb:
    """Thread-local SQLite access for one workspace database file."""

    path: Path
    migrations: tuple[str, ...] = ()
    """The statements that take the file from each ``user_version`` to the next."""
    disposable: bool = False
    """Deleted and made again when corrupt, and not synced to disk on each commit."""
    snapshot: Path | None = None
    """A restored backup, which becomes the file at ``path`` when there is none."""

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        key = (threading.get_ident(), self)
        try:
            while True:
                handle = _again(lambda: self._handle(key))
                with handle.lock:
                    # A teardown on another thread may have closed it since.
                    if _HANDLES.get(key) is handle:
                        yield handle.conn
                        return
        except sqlite3.DatabaseError as exc:
            self._clear_corrupt(exc)
            raise

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self.read() as conn, _transaction(conn):
            yield conn

    def rows(self, sql: str, params: Sequence[Any] = ()) -> list[Any]:
        def query() -> list[Any]:
            with self.read() as conn:
                return conn.execute(sql, params).fetchall()

        return _again(query)

    def records[M: BaseModel](self, model: type[M], sql: str, *params: object) -> list[M]:
        """Every row's one column, a JSON record, as ``model``."""
        return [model.model_validate_json(payload) for (payload,) in self.rows(sql, params)]

    def record[M: BaseModel](self, model: type[M], sql: str, *params: object) -> M | None:
        return next(iter(self.records(model, sql, *params)), None)

    def change[T](self, action: Callable[[sqlite3.Connection], T]) -> T:
        """``action`` in a write transaction of its own."""

        def attempt() -> T:
            with self.write() as conn:
                return action(conn)

        return _again(attempt)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """One statement in a write transaction of its own; how many rows it changed."""
        return self.change(lambda conn: conn.execute(sql, params).rowcount)

    def _clear_corrupt(self, exc: sqlite3.DatabaseError) -> None:
        if not _is_corrupt_error(exc):
            return
        if not self.disposable:
            raise sqlite3.DatabaseError(
                f"Database {self.path} is corrupt; "
                "restore from backup with 'naturally-inked-workbench backup restore'."
            ) from exc
        path = self.path.resolve()
        _close_where(lambda other: other == path)
        _unlink(self.path, "", *_SIDECAR_SUFFIXES)

    def _handle(self, key: tuple[int, WorkspaceDb]) -> _Handle:
        try:
            with _REGISTRY_LOCK:
                handle = _HANDLES.get(key)
                if handle is not None and handle.file != _file_identity(self.path):
                    _HANDLES.pop(key).conn.close()
                    handle = None
                if handle is None:
                    handle = _HANDLES[key] = self._open()
                return handle
        except sqlite3.DatabaseError as exc:
            self._clear_corrupt(exc)
            raise

    def _open(self) -> _Handle:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.snapshot is not None:
            promote_state_snapshot(self.path, self.snapshot)
        # check_same_thread=False lets teardown close idle handles from the main thread.
        conn = sqlite3.connect(
            self.path,
            timeout=BUSY_TIMEOUT_SECONDS,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            _switch_to_wal(conn)
            conn.execute(f"PRAGMA synchronous = {'OFF' if self.disposable else 'FULL'}")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA temp_store = MEMORY")
            self._migrate(conn)
        except BaseException:
            conn.close()
            raise
        return _Handle(conn, _file_identity(self.path))

    def _migrate(self, conn: sqlite3.Connection) -> None:
        target = len(self.migrations)
        if _user_version(conn) >= target:
            return
        with _transaction(conn):
            # Another process may have migrated the file while this one waited for the lock.
            for script in self.migrations[_user_version(conn) :]:
                for statement in script.split(";"):
                    conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {max(target, _user_version(conn))}")


CACHE_MIGRATIONS: tuple[str, ...] = (
    "",
    """
    CREATE TABLE IF NOT EXISTS market_snapshots (
        listing_name TEXT PRIMARY KEY,
        updated_at TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    """,
    "",
    """
    CREATE TABLE IF NOT EXISTS etsy_states (
        listing_id INTEGER PRIMARY KEY,
        state TEXT,
        fetched_at REAL NOT NULL
    );
    """,
    # The shop's active listings' Etsy signals for the Pinterest shortlist: a listing missing
    # from the table is not active.
    """
    CREATE TABLE IF NOT EXISTS pinterest_signals (
        listing_id INTEGER PRIMARY KEY,
        created_at INTEGER,
        views INTEGER,
        favourites INTEGER,
        fetched_at INTEGER
    );
    """,
    # One table for every answer computed from files or fetched from a service. The seller's
    # market research moves with it, since nothing fetches that again until they ask. The older
    # tables stay: a build from before this version may still be running on the file.
    """
    CREATE TABLE derived (
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        stamp TEXT NOT NULL,
        value TEXT NOT NULL,
        PRIMARY KEY (kind, key)
    );
    INSERT INTO derived SELECT 'market', listing_name, '', payload_json FROM market_snapshots;
    INSERT INTO derived SELECT 'etsy-state', listing_id, '', json_quote(state) FROM etsy_states;
    """,
)
"""Each version's statements; an empty one made only tables nothing reads any more."""

STATE_MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS kv_state (
        key TEXT PRIMARY KEY,
        updated_at TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS push_keys (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        payload_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS push_devices (
        id TEXT PRIMARY KEY,
        endpoint TEXT NOT NULL UNIQUE,
        payload_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS push_notified (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        payload_json TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS batches (
        id TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        label TEXT NOT NULL,
        status TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS batch_rows (
        batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
        row_id TEXT NOT NULL,
        position INTEGER NOT NULL,
        listing_name TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (batch_id, row_id)
    );
    CREATE INDEX IF NOT EXISTS idx_batch_rows_listing ON batch_rows(listing_name);
    CREATE TABLE IF NOT EXISTS proposals (
        listing_name TEXT PRIMARY KEY,
        updated_at TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS orders (
        receipt INTEGER PRIMARY KEY,
        has_custom INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_orders_custom ON orders(has_custom) WHERE has_custom = 1;
    CREATE TABLE IF NOT EXISTS order_events (
        receipt INTEGER NOT NULL REFERENCES orders(receipt) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        at TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (receipt, seq)
    );
    CREATE TABLE IF NOT EXISTS conversations (
        receipt INTEGER NOT NULL,
        seq INTEGER NOT NULL,
        entry_kind TEXT NOT NULL,
        message_id TEXT,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (receipt, seq)
    );
    CREATE INDEX IF NOT EXISTS idx_conversations_msg
        ON conversations(receipt, message_id) WHERE message_id IS NOT NULL;
    """,
    # "Pin week", never "batch": the listing batches own ``batches`` and ``batch_rows``.
    """
    CREATE TABLE IF NOT EXISTS pinterest_weeks (
        id TEXT PRIMARY KEY,
        status TEXT NOT NULL,
        thread_id TEXT,
        created_at TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS pinterest_pins (
        id TEXT PRIMARY KEY,
        week_id TEXT NOT NULL REFERENCES pinterest_weeks(id) ON DELETE CASCADE,
        slot_at TEXT,
        listing_name TEXT NOT NULL,
        status TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_pinterest_pins_week ON pinterest_pins(week_id);
    CREATE INDEX IF NOT EXISTS idx_pinterest_pins_listing_status
        ON pinterest_pins(listing_name, status);
    CREATE TABLE IF NOT EXISTS pinterest_boards (
        name TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS pinterest_seo (
        listing_name TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL
    );
    """,
    # Pinterest's numbers live a day at most, outside this file (ADR-0082).
    "UPDATE pinterest_pins SET payload_json = json_remove(payload_json, '$.stats')",
    # The pins made in Pinterest's sandbox, apart from the real ones (ADR-0082); then the ids of
    # pins that so far have only their address, by which their stats are read.
    """
    CREATE TABLE IF NOT EXISTS pinterest_sandbox (
        id TEXT PRIMARY KEY,
        pin_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        created_at TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS pinterest_sandbox_pin ON pinterest_sandbox(pin_id);
    CREATE TABLE IF NOT EXISTS pinterest_sandbox_boards (
        name TEXT PRIMARY KEY,
        board_id TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    WITH addressed AS (
        SELECT id, rtrim(substr(url, instr(url, '/pin/') + 5), '/') AS found FROM (
            SELECT id, json_extract(payload_json, '$.url') AS url FROM pinterest_pins
            WHERE json_extract(payload_json, '$.pinterest_id') IS NULL
        ) WHERE url LIKE 'https://%.pinterest.com/pin/%'
    )
    UPDATE pinterest_pins
    SET payload_json = json_set(payload_json, '$.pinterest_id', addressed.found)
    FROM addressed
    WHERE pinterest_pins.id = addressed.id
        AND addressed.found != '' AND addressed.found NOT GLOB '*[^0-9]*';
    """,
    # Every pin and board the sandbox has ever listed, which the account's own lists show too.
    # The board new sandbox pins go on stays in pinterest_sandbox_boards. Then who is posting each
    # pin, the copies shadow posting owes, and the boards known to be the account's own (ADR-0082).
    # The pins of an upload already with the agent are claimed for it, as they are now: what its
    # CSV had wasn't kept. Boards held by name alone are vouched for where the API was never used:
    # the agent read them in the seller's own account.
    """
    CREATE TABLE IF NOT EXISTS pinterest_excluded (
        kind TEXT NOT NULL,
        id TEXT NOT NULL,
        name TEXT,
        seen_at TEXT NOT NULL,
        PRIMARY KEY (kind, id)
    );
    INSERT OR IGNORE INTO pinterest_excluded (kind, id, seen_at)
    SELECT 'pin', json_extract(payload_json, '$.sandbox_pin_id'), created_at
    FROM pinterest_sandbox WHERE json_extract(payload_json, '$.sandbox_pin_id') IS NOT NULL;
    INSERT OR IGNORE INTO pinterest_excluded (kind, id, name, seen_at)
    SELECT 'board', board_id, name, created_at FROM pinterest_sandbox_boards;
    CREATE TABLE IF NOT EXISTS pinterest_claims (
        environment TEXT NOT NULL,
        pin_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (environment, pin_id)
    );
    CREATE TABLE IF NOT EXISTS pinterest_shadow (
        pin_id TEXT PRIMARY KEY,
        slot_at TEXT NOT NULL,
        state TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS pinterest_own_boards (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        seen_at TEXT NOT NULL
    );
    INSERT OR IGNORE INTO pinterest_claims (environment, pin_id, payload_json)
    SELECT 'production', pins.id, json_object(
        'environment', 'production',
        'kind', 'csv',
        'pin', json(pins.payload_json),
        'claimed_at', json_extract(upload.value, '$.sent_at'),
        'sent_at', json_extract(upload.value, '$.sent_at')
    )
    FROM pinterest_weeks AS weeks,
        json_each(weeks.payload_json, '$.uploads') AS upload,
        json_each(upload.value, '$.pin_ids') AS sent
        JOIN pinterest_pins AS pins ON pins.id = sent.value
    WHERE json_extract(upload.value, '$.uploaded_at') IS NULL AND pins.status = 'approved';
    UPDATE pinterest_boards SET payload_json = json_set(payload_json, '$.vouched', json('true'))
    WHERE json_extract(payload_json, '$.id') IS NULL
        AND NOT EXISTS (SELECT 1 FROM kv_state WHERE key = 'pinterest_calls')
        AND NOT EXISTS (SELECT 1 FROM pinterest_sandbox);
    DELETE FROM kv_state WHERE key = 'pinterest_shadow';
    """,
    # It held one refusal for both environments; the next call finds any again.
    "DELETE FROM kv_state WHERE key = 'pinterest_auth';",
    # Pinterest's numbers live a day at most (ADR-0082): the clicks auto-adjust kept with its
    # answer and in its wording, and each board's count of pins.
    """
    UPDATE kv_state
    SET payload_json = json_remove(payload_json, '$.clicks', '$.balance_reason', '$.mix_reason')
    WHERE key = 'pinterest_auto';
    UPDATE pinterest_boards SET payload_json = json_remove(payload_json, '$.pin_count');
    """,
    # The boards in the account's list that may be the sandbox's (ADR-0082): empty until the next
    # read of it.
    """
    CREATE TABLE IF NOT EXISTS pinterest_unresolved_boards (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        seen_at TEXT NOT NULL
    );
    """,
    # Only the attempt itself ends it (ADR-0083).
    """
    UPDATE pinterest_claims
    SET payload_json = json_set(payload_json, '$.id', lower(hex(randomblob(16))))
    WHERE json_extract(payload_json, '$.id') IS NULL;
    """,
    # Each week's CSV uploads, out of its payload and each with an id: the agent of one sent before
    # they had any was told none. The post turn under way names its own.
    """
    CREATE TABLE IF NOT EXISTS pinterest_uploads (
        id TEXT PRIMARY KEY,
        week_id TEXT NOT NULL REFERENCES pinterest_weeks(id) ON DELETE CASCADE,
        sent_at TEXT NOT NULL,
        state TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    WITH saved AS (
        SELECT weeks.id AS week_id, sent.key AS place, sent.value AS upload,
            coalesce(
                json_extract(sent.value, '$.id'), 'legacy-' || weeks.id || '-' || (sent.key + 1)
            ) AS id,
            CASE
                WHEN json_extract(sent.value, '$.uploaded_at') IS NOT NULL THEN 'uploaded'
                WHEN json_extract(sent.value, '$.unanswered_at') IS NOT NULL THEN 'unanswered'
                ELSE 'sending'
            END AS state
        FROM pinterest_weeks AS weeks, json_each(weeks.payload_json, '$.uploads') AS sent
    )
    INSERT INTO pinterest_uploads (id, week_id, sent_at, state, payload_json)
    SELECT id, week_id, json_extract(upload, '$.sent_at'), state, json_object(
        'id', id,
        'week_id', week_id,
        'csv', json_extract(upload, '$.csv'),
        'sent_at', json_extract(upload, '$.sent_at'),
        'pin_ids', json(json_extract(upload, '$.pin_ids')),
        'state', state,
        'ended_at', coalesce(
            json_extract(upload, '$.uploaded_at'), json_extract(upload, '$.unanswered_at')
        )
    )
    FROM saved ORDER BY week_id, place;
    UPDATE pinterest_claims
    SET payload_json = json_set(
        json_remove(payload_json, '$.unanswered'),
        '$.upload',
        coalesce(json_extract(payload_json, '$.upload'), (
            SELECT uploads.id
            FROM pinterest_uploads AS uploads,
                json_each(uploads.payload_json, '$.pin_ids') AS sent
            WHERE uploads.state != 'uploaded' AND sent.value = pinterest_claims.pin_id
            ORDER BY uploads.rowid DESC LIMIT 1
        ))
    )
    WHERE json_extract(payload_json, '$.kind') = 'csv';
    UPDATE pinterest_weeks
    SET payload_json = json_set(payload_json, '$.turn.upload', (
        SELECT CASE state WHEN 'sending' THEN id END FROM pinterest_uploads
        WHERE week_id = pinterest_weeks.id ORDER BY rowid DESC LIMIT 1
    ))
    WHERE json_extract(payload_json, '$.turn.kind') = 'post';
    UPDATE pinterest_weeks SET payload_json = json_remove(payload_json, '$.uploads');
    """,
    # One record of the last look for a pin, on the pin. Sign-in 0 is none there has been, so each
    # pin with a time to look again is looked for once more. The day was only in the words.
    """
    UPDATE pinterest_pins
    SET payload_json = json_set(payload_json, '$.look_again', json_object(
        'reason', json_extract(payload_json, '$.unsure.reason'),
        'looks', coalesce(json_extract(payload_json, '$.unsure.looks'), 1),
        'retry_at', json_extract(payload_json, '$.unsure.retry_at'),
        'sandbox_signed_in',
        json(iif(json_extract(payload_json, '$.unsure.sandbox_signed_in'), 'true', 'false')),
        'sign_in', 0,
        'went_up_on', iif(
            json_extract(payload_json, '$.unsure.reason') = 'went_up_late',
            substr(
                json_extract(payload_json, '$.unsure.text'),
                instr(json_extract(payload_json, '$.unsure.text'), ' went up on ') + 12,
                instr(json_extract(payload_json, '$.unsure.text'), ', more than a day')
                    - instr(json_extract(payload_json, '$.unsure.text'), ' went up on ') - 12
            ),
            NULL
        )
    ))
    WHERE json_type(payload_json, '$.unsure') = 'object';
    UPDATE pinterest_pins SET payload_json = json_remove(payload_json, '$.unsure');
    UPDATE pinterest_claims SET payload_json = json_remove(payload_json, '$.pin.unsure');
    UPDATE pinterest_shadow SET payload_json = json_remove(payload_json, '$.pin.unsure');
    UPDATE kv_state SET payload_json = json_remove(payload_json, '$.looks')
    WHERE key = 'pinterest_inventory';
    """,
)


def cache_db_at(path: Path) -> WorkspaceDb:
    """Open a disposable cache database at ``path``."""
    return WorkspaceDb(path, CACHE_MIGRATIONS, disposable=True)


def cache_db(workspace: Workspace) -> WorkspaceDb:
    """The workspace's disposable metadata and index cache database (`.cache/cache.db`)."""
    return cache_db_at(workspace.cache_db_file())


def state_db_at(path: Path) -> WorkspaceDb:
    """Open a durable operational state database at ``path``."""
    return WorkspaceDb(path, STATE_MIGRATIONS, snapshot=path.with_name(layout.STATE_SNAPSHOT_FILE))


def state_db(workspace: Workspace) -> WorkspaceDb:
    """The workspace's durable operational state database (`.state/state.db`, ADR-0078)."""
    return state_db_at(workspace.state_db_file())


KV_SCHEDULE = "schedule"
KV_RECEIPTS_SYNC = "receipts_sync"
KV_INTAKE_HEALTH = "intake_health"
KV_FOLLOW_UPS_SYNC = "follow_ups_sync"
KV_EXTENSION_HEALTH = "extension_health"
KV_SEND_WATCH = "send_watch"
KV_OUTBOX = "outbox"
KV_EXTENSION_SEEN = "extension_seen"
KV_PINTEREST_SCENES = "pinterest_scenes"
"""This month's Kittl AI scenes used, ``{month, used}`` (technical design, *The scene budget*)."""
KV_PINTEREST_AUTO = "pinterest_auto"
"""Auto-adjust's balance and mix, without the numbers they came from (technical design,
*Auto-adjust*)."""
KV_PINTEREST_AUTH = "pinterest_auth"
"""Each Pinterest sign-in beside its tokens: which one it is, a refusal, a pause (technical design,
*Credentials*)."""
KV_PINTEREST_CALLS = "pinterest_calls"
"""Calls to Pinterest's API this UTC day, both environments together, and when the next of each kind
may leave: ``{day, count, next_at}``."""
KV_PINTEREST_INVENTORY = "pinterest_inventory"
"""When the sandbox was last listed, and what must be listed again before the account's own list
is trusted (technical design, *Sandbox pins in production lists*)."""


def kv_get(conn: sqlite3.Connection, key: str) -> str | None:
    """Return ``key``'s JSON payload from ``kv_state``, or ``None`` when absent."""
    row = conn.execute("SELECT payload_json FROM kv_state WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row[0])


def kv_set(
    conn: sqlite3.Connection,
    key: str,
    payload_json: str,
    *,
    updated_at: str | None = None,
) -> None:
    """Insert or replace ``key``'s JSON payload in ``kv_state``."""
    conn.execute(
        "INSERT OR REPLACE INTO kv_state (key, updated_at, payload_json) VALUES (?, ?, ?)",
        (key, updated_at or datetime.now(UTC).isoformat(), payload_json),
    )


def kv_delete(conn: sqlite3.Connection, key: str) -> None:
    """Remove ``key`` from ``kv_state`` if present."""
    conn.execute("DELETE FROM kv_state WHERE key = ?", (key,))
