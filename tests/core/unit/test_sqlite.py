"""Shared SQLite layer: WAL pragmas, user_version migrations, transactions, concurrency,
corrupt-cache recovery, online backup, and Windows handle teardown (ADR-0078, P3, P6)."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from etsy_listings.core.workspace import Workspace, layout, sqlite
from etsy_listings.core.workspace.derived import Derived
from etsy_listings.core.workspace.sqlite import (
    CACHE_MIGRATIONS,
    KV_PINTEREST_AUTO,
    KV_SCHEDULE,
    STATE_MIGRATIONS,
    WorkspaceDb,
    backup_sqlite,
    cache_db,
    cache_db_at,
    close_all_dbs,
    close_workspace_dbs,
    kv_get,
    kv_set,
    promote_state_snapshot,
    state_db,
    state_db_at,
)
from etsy_listings.core.workspace.state_kv import KvStore
from etsy_listings.core.workspace.trees import remove_tree
from etsy_listings.server.api.etsystate import CachedStates

CREATE_ITEMS = "CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT NOT NULL);"
ADD_NOTE = "ALTER TABLE items ADD COLUMN note TEXT NOT NULL DEFAULT '';"
ADD_ITEM = "INSERT INTO items (id, label) VALUES (?, ?)"
COUNT_ITEMS = "SELECT COUNT(*) FROM items"
ADD_META = "INSERT INTO meta (key, value) VALUES (?, ?)"
GET_META = "SELECT value FROM meta WHERE key = ?"


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    return Workspace.discover(root_override=workspace_root)


@pytest.fixture
def items(tmp_path: Path) -> WorkspaceDb:
    return WorkspaceDb(tmp_path / "ws" / "items.db", (CREATE_ITEMS,))


def _schema(db: WorkspaceDb) -> set[tuple[str, str]]:
    return set(db.rows("SELECT type, name FROM sqlite_master"))


def _contents(db: WorkspaceDb) -> dict[str, list[Any]]:
    """Every table's rows, the oldest table first."""
    tables = db.rows("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY rowid")
    return {table: db.rows(f"SELECT * FROM {table}") for (table,) in tables}


def _side_by_side(work: Callable[[int], Any], workers: int = 6) -> None:
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(work, range(workers)))


def _corruption() -> sqlite3.DatabaseError:
    """What SQLite raises for a page it can't make sense of."""
    error = sqlite3.DatabaseError("database disk image is malformed")
    error.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
    return error


def test_layout_places_the_databases(workspace: Workspace) -> None:
    assert workspace.cache_db_file() == workspace.root / ".cache" / "cache.db"
    assert workspace.state_db_file() == workspace.root / ".state" / "state.db"
    assert workspace.state_snapshot_file() == workspace.root / ".state" / "state.snapshot.db"
    assert layout.LEGACY_BACKUP_DIR == "legacy-backup"


@pytest.mark.parametrize(
    ("open_db", "synchronous", "version", "names"),
    [
        (cache_db, 0, 6, "derived pinterest_signals"),
        (
            state_db,
            2,
            14,
            "meta kv_state push_keys push_devices push_notified batches batch_rows proposals "
            "orders order_events conversations "
            "pinterest_weeks pinterest_pins pinterest_boards pinterest_seo "
            "pinterest_sandbox pinterest_sandbox_boards pinterest_sandbox_pin "
            "pinterest_excluded pinterest_claims pinterest_shadow "
            "pinterest_own_boards pinterest_unresolved_boards pinterest_uploads "
            "idx_batch_rows_listing idx_orders_custom idx_conversations_msg "
            "idx_pinterest_pins_week idx_pinterest_pins_listing_status",
        ),
    ],
    ids=["cache", "state"],
)
def test_a_new_database_has_its_pragmas_tables_and_indexes(
    workspace: Workspace,
    open_db: Callable[[Workspace], WorkspaceDb],
    synchronous: int,
    version: int,
    names: str,
) -> None:
    db = open_db(workspace)

    pragmas = {
        "journal_mode": "wal",
        "busy_timeout": 5000,
        "synchronous": synchronous,
        "foreign_keys": 1,
        "temp_store": 2,
        "user_version": version,
    }
    assert {name: db.rows(f"PRAGMA {name}")[0][0] for name in pragmas} == pragmas
    assert set(names.split()) <= {name for _type, name in _schema(db)}


def test_migrations_run_once_in_order_and_upgrade_existing_databases(tmp_path: Path) -> None:
    path = tmp_path / "app.db"
    WorkspaceDb(path, (CREATE_ITEMS,)).execute(ADD_ITEM, (1, "first"))

    # Running either statement a second time is an error.
    for _restart in range(2):
        upgraded = WorkspaceDb(path, (CREATE_ITEMS, ADD_NOTE))
        assert upgraded.rows("PRAGMA user_version") == [(2,)]
        assert upgraded.rows("SELECT id, label, note FROM items") == [(1, "first", "")]
        close_all_dbs()


@pytest.mark.parametrize("migrations", [CACHE_MIGRATIONS, STATE_MIGRATIONS], ids=["cache", "state"])
def test_every_older_version_upgrades_to_a_new_file_s_schema_and_keeps_its_rows(
    tmp_path: Path, migrations: tuple[str, ...]
) -> None:
    fresh = _schema(WorkspaceDb(tmp_path / "fresh.db", migrations))
    for version in range(1, len(migrations)):
        path = tmp_path / f"{version}.db"
        old = WorkspaceDb(path, migrations[:version])
        for table in _contents(old):
            columns = old.rows(f"PRAGMA table_info({table})")
            # A 1 in every column meets each CHECK, and each row belongs to the 1 before it.
            old.execute(f"INSERT INTO {table} VALUES ({', '.join('1' * len(columns))})")
        kept = _contents(old)
        close_all_dbs()

        upgraded = WorkspaceDb(path, migrations)

        assert _schema(upgraded) == fresh
        assert kept.items() <= _contents(upgraded).items()


def test_the_cache_upgrade_keeps_what_it_can_and_an_older_build_s_tables(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    old_index = """
    CREATE TABLE listing_index (listing_name TEXT PRIMARY KEY);
    CREATE TABLE listing_index_deps (name TEXT REFERENCES listing_index(listing_name));
    INSERT INTO listing_index VALUES ('trail-tee');
    INSERT INTO listing_index_deps VALUES ('trail-tee')
    """
    old = WorkspaceDb(path, (*CACHE_MIGRATIONS[:4], old_index))
    old.execute("INSERT INTO market_snapshots VALUES ('trail-tee', '2026-12-17', '{}')")
    old.execute("INSERT INTO etsy_states VALUES (7, 'active', 1.5), (8, NULL, 1.5)")
    old.execute("PRAGMA user_version = 4")

    upgraded = cache_db_at(path)

    assert upgraded.rows("SELECT name FROM listing_index_deps") == [("trail-tee",)]
    assert upgraded.rows("SELECT listing_name FROM market_snapshots") == [("trail-tee",)]
    assert Derived(upgraded, "market").all() == {"trail-tee": "{}"}
    assert CachedStates(path).load([7, 8, 9]) == {7: "active", 8: None}


def test_a_row_that_breaks_the_schema_is_refused(tmp_path: Path) -> None:
    db = state_db_at(tmp_path / "state.db")
    device = "INSERT INTO push_devices VALUES (?, 'https://web.push.apple.com/one', '{}')"
    db.execute(device, ("d1",))

    for sql, params in [
        ("INSERT INTO push_keys VALUES (2, '{}')", ()),
        ("INSERT INTO push_notified VALUES (2, '{}')", ()),
        (device, ("d2",)),
        ("INSERT INTO batch_rows VALUES ('missing-batch', 'r1', 0, 'cedar', '{}')", ()),
        ("INSERT INTO order_events VALUES (999, 1, '2026-12-17', '{}')", ()),
        ("INSERT INTO pinterest_pins VALUES ('p', '2026-12-28', NULL, 'moss', 'new', '{}')", ()),
    ]:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql, params)


def test_deleting_a_record_deletes_what_belongs_to_it(tmp_path: Path) -> None:
    state = state_db_at(tmp_path / "state.db")
    state.execute("INSERT INTO batches VALUES ('b1', '2026-12-17', 'Batch 1', 'open', '{}')")
    state.execute("INSERT INTO batch_rows VALUES ('b1', 'r1', 0, 'cedar', '{}')")
    state.execute("INSERT INTO orders VALUES (42, 1, '2026-12-17', '{}')")
    state.execute("INSERT INTO order_events VALUES (42, 1, '2026-12-17', '{}')")
    state.execute("INSERT INTO conversations VALUES (42, 1, 'message', 'm1', '{}')")
    state.execute("INSERT INTO pinterest_weeks VALUES ('w', 'ready', NULL, '2026-12-17', '{}')")
    state.execute("INSERT INTO pinterest_pins VALUES ('p', 'w', NULL, 'moss', 'new', '{}')")
    state.execute("INSERT INTO pinterest_uploads VALUES ('u', 'w', '2026-12-17', 'sending', '{}')")

    for table in ("batches", "orders", "pinterest_weeks"):
        assert state.execute(f"DELETE FROM {table}") == 1

    for table in ("batch_rows", "order_events", "pinterest_pins", "pinterest_uploads"):
        assert state.rows(f"SELECT * FROM {table}") == []
    assert state.rows("SELECT message_id FROM conversations") == [("m1",)]


def test_write_transaction_rolls_back_on_exception(items: WorkspaceDb) -> None:
    def fail(conn: sqlite3.Connection) -> None:
        conn.execute(ADD_ITEM, (1, "rolled-back"))
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        items.change(fail)

    assert items.rows(COUNT_ITEMS) == [(0,)]


def test_concurrent_multithread_reads_and_writes_succeed(items: WorkspaceDb) -> None:
    def work(worker: int) -> None:
        for offset in range(15):
            items.execute(ADD_ITEM, (worker * 100 + offset, f"w{worker}"))
            assert items.rows(COUNT_ITEMS)[0][0] >= 1

    _side_by_side(work)

    assert items.rows(COUNT_ITEMS) == [(90,)]


def test_corrupt_cache_db_is_automatically_recreated(workspace: Workspace) -> None:
    path = workspace.cache_db_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not a valid sqlite database header")
    path.with_name("cache.db-wal").write_bytes(b"stale wal")
    path.with_name("cache.db-shm").write_bytes(b"stale shm")

    kept = Derived.of(workspace, "backdrop")
    kept.put("a.png", "dark")

    assert kept.get("a.png") == "dark"


def test_a_corrupt_state_db_says_to_restore_a_backup_and_is_kept(workspace: Workspace) -> None:
    path = workspace.state_db_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"corrupt state database")

    with pytest.raises(sqlite3.DatabaseError, match="naturally-inked-workbench backup restore"):
        state_db(workspace).rows(GET_META, ("k",))

    assert path.read_bytes() == b"corrupt state database"


def test_corruption_found_mid_query_never_deletes_the_state_db(workspace: Workspace) -> None:
    def fail(conn: sqlite3.Connection) -> None:
        raise _corruption()

    state_db(workspace).execute(ADD_META, ("k", "v"))
    with pytest.raises(sqlite3.DatabaseError, match="naturally-inked-workbench backup restore"):
        state_db(workspace).change(fail)

    assert state_db(workspace).rows(GET_META, ("k",)) == [("v",)]


def test_corruption_found_mid_query_recreates_the_cache_and_tries_again(
    workspace: Workspace,
) -> None:
    kept = Derived.of(workspace, "backdrop")
    kept.put("a.png", "light")
    found = [_corruption()]

    def corrupt_once(conn: sqlite3.Connection) -> int:
        if found:
            raise found.pop()
        return conn.execute("INSERT INTO derived VALUES ('backdrop', 'b.png', '', '')").rowcount

    assert kept.db.change(corrupt_once) == 1
    assert kept.all() == {"b.png": ""}


def test_a_garbled_cache_page_is_recovered_from_by_a_read(workspace: Workspace) -> None:
    kept = Derived.of(workspace, "backdrop")
    kept.put_many([(f"{i}.png", "v1", "x" * 200) for i in range(200)])
    close_all_dbs()
    raw = workspace.cache_db_file().read_bytes()
    page = 4096
    workspace.cache_db_file().write_bytes(raw[:page] + b"\xff" * (len(raw) - page))

    assert cache_db(workspace).rows("SELECT * FROM derived") == []
    kept.put("a.png", "dark")
    assert kept.get("a.png") == "dark"


def test_integrity_error_is_not_treated_as_corruption(workspace: Workspace) -> None:
    db = cache_db(workspace)
    insert = "INSERT INTO derived VALUES ('backdrop', 'a.png', '', ?)"
    db.execute(insert, ("light",))

    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("dark",))

    assert Derived(db, "backdrop").get("a.png") == "light"


def test_recreates_schema_after_external_file_replacement(workspace: Workspace) -> None:
    db = cache_db(workspace)
    Derived(db, "backdrop").put("a.png", "light")

    close_workspace_dbs(workspace.root)
    workspace.cache_db_file().unlink()

    assert db.rows("SELECT * FROM derived") == []


def test_backup_sqlite_produces_valid_snapshot_without_wal_or_shm(
    items: WorkspaceDb, tmp_path: Path
) -> None:
    dest = tmp_path / "copy" / "cache.db"
    items.execute(ADD_ITEM, (7, "kept"))

    # Keep a live read handle open while snapshotting, as the server does.
    with items.read():
        backup_sqlite(items.path, dest)

    assert [path.name for path in dest.parent.iterdir()] == ["cache.db"]
    assert WorkspaceDb(dest).rows("SELECT id, label FROM items") == [(7, "kept")]


@pytest.mark.skipif(os.name == "nt", reason="Windows has no owner-only mode bits")
def test_only_the_owner_can_read_a_snapshot(items: WorkspaceDb, tmp_path: Path) -> None:
    dest = tmp_path / "state.snapshot.db"
    items.execute(ADD_ITEM, (7, "a buyer's message"))
    items.path.chmod(0o644)

    backup_sqlite(items.path, dest)

    assert dest.stat().st_mode & 0o777 == 0o600


def test_a_failed_backup_keeps_the_last_one(tmp_path: Path) -> None:
    source, dest = tmp_path / "live.db", tmp_path / "copy" / "cache.db"
    source.write_bytes(b"not a database at all")
    dest.parent.mkdir()
    dest.write_bytes(b"the last good one")

    with pytest.raises(sqlite3.DatabaseError):
        backup_sqlite(source, dest)

    assert [path.name for path in dest.parent.iterdir()] == ["cache.db"]
    assert dest.read_bytes() == b"the last good one"


def _close_and_remove(root: Path) -> None:
    close_workspace_dbs(root)
    shutil.rmtree(root)


@pytest.mark.parametrize("remove", [remove_tree, _close_and_remove])
def test_a_tree_is_removed_from_under_open_handles_on_any_thread(
    items: WorkspaceDb, remove: Callable[[Path], None]
) -> None:
    _side_by_side(lambda _: items.execute(ADD_ITEM, (1, "from-worker")), workers=1)
    assert items.rows(COUNT_ITEMS) == [(1,)]

    remove(items.path.parent)

    assert not items.path.parent.exists()
    assert items.rows(COUNT_ITEMS) == [(0,)]


def test_concurrent_first_open_on_new_database_never_locks(tmp_path: Path) -> None:
    """Multiple threads opening a brand-new WAL database simultaneously must not race on
    ``PRAGMA journal_mode = WAL``."""
    insert = "INSERT INTO derived VALUES ('backdrop', ?, 'v1', 'dark')"
    for iteration in range(10):
        db = cache_db_at(tmp_path / f"fresh-{iteration}.db")
        _side_by_side(lambda worker, db=db: db.execute(insert, (f"art-{worker}.png",)))

        assert db.rows("SELECT COUNT(*) FROM derived") == [(6,)]
        close_all_dbs()


def test_a_first_open_waits_for_another_process_making_the_same_file(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    finishing = threading.Timer(0.2, lambda: other.execute("COMMIT"))
    finishing.start()

    assert state_db_at(path).rows("PRAGMA journal_mode") == [("wal",)]

    finishing.join()
    other.close()


def test_close_all_dbs_serializes_against_active_worker_queries(tmp_path: Path) -> None:
    db = state_db_at(tmp_path / "state.db")
    db.execute(ADD_META, ("ok", "yes"))

    def reader() -> None:
        for _ in range(40):
            assert db.rows(GET_META, ("ok",)) == [("yes",)]

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(reader) for _ in range(4)]
        for _ in range(25):
            close_all_dbs()
        for future in futures:
            future.result()


def test_closing_waits_for_the_query_another_thread_has_in_hand(items: WorkspaceDb) -> None:
    closing = threading.Thread(target=close_all_dbs)
    with items.read() as conn:
        closing.start()
        closing.join(0.2)
        assert closing.is_alive()
        assert conn.execute(COUNT_ITEMS).fetchone() == (0,)
    closing.join()


def test_state_db_promotes_snapshot_on_open_for_manual_restore(
    workspace: Workspace, tmp_path: Path
) -> None:
    state_db(workspace).execute(ADD_META, ("restored", "yes"))
    restored = tmp_path / "manual-restore" / ".state" / "state.db"
    snapshot = restored.with_name("state.snapshot.db")
    backup_sqlite(workspace.state_db_file(), snapshot)
    # Stale WAL/SHM sidecars beside an absent state.db must be cleared before promotion.
    restored.with_name("state.db-wal").write_bytes(b"stale wal")
    restored.with_name("state.db-shm").write_bytes(b"stale shm")

    assert state_db_at(restored).rows(GET_META, ("restored",)) == [("yes",)]
    assert restored.is_file()
    assert not snapshot.exists()


def test_state_db_keeps_existing_database_when_snapshot_also_exists(workspace: Workspace) -> None:
    db = state_db(workspace)
    db.execute(ADD_META, ("k", "before-backup"))
    backup_sqlite(workspace.state_db_file(), workspace.state_snapshot_file())
    db.execute("UPDATE meta SET value = 'after-backup' WHERE key = 'k'")
    close_workspace_dbs(workspace.root)

    promote_state_snapshot(workspace.state_db_file(), workspace.state_snapshot_file())

    assert db.rows(GET_META, ("k",)) == [("after-backup",)]
    assert workspace.state_snapshot_file().is_file()


def test_saved_state_keeps_the_name_it_has_in_a_seller_s_database() -> None:
    names = {name: key for name, key in vars(sqlite).items() if name.startswith("KV_")}

    assert names == {name: name.removeprefix("KV_").lower() for name in names}


class _CounterState(BaseModel):
    seen: list[str] = []


def test_kv_store_reads_writes_updates_and_logs_on_unreadable_json(
    workspace: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    store = KvStore(KV_SCHEDULE, _CounterState, warn="starting empty")
    stamp = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    saved = "SELECT key, updated_at FROM kv_state"

    assert store.read_or_none(workspace) is None
    assert store.read(workspace, _CounterState()) == _CounterState()

    store.write(workspace, _CounterState(seen=["a"]), updated_at=stamp)
    assert store.read_or_none(workspace) == _CounterState(seen=["a"])
    assert state_db(workspace).rows(saved) == [("schedule", stamp.isoformat())]

    updated = store.update(
        workspace,
        _CounterState,
        lambda current: _CounterState(seen=[*current.seen, "b"]),
    )
    assert updated == store.read_or_none(workspace) == _CounterState(seen=["a", "b"])
    assert state_db(workspace).rows(saved)[0][1] != stamp.isoformat()

    with state_db(workspace).write() as conn:
        kv_set(conn, KV_SCHEDULE, "{not json")
        assert kv_get(conn, KV_SCHEDULE) == "{not json"

    with caplog.at_level(logging.WARNING):
        fallback = store.read(workspace, _CounterState())

    assert fallback == _CounterState()
    assert "schedule" in caplog.text
    assert "is unreadable" in caplog.text
    assert "starting empty" in caplog.text


def test_concurrent_kv_state_writes_commit_cleanly_under_begin_immediate(
    workspace: Workspace,
) -> None:
    store = KvStore(KV_SCHEDULE, _CounterState)

    def work(worker: int) -> None:
        for step in range(10):
            store.update(
                workspace,
                _CounterState,
                lambda current, tag=f"{worker}-{step}": _CounterState(seen=[*current.seen, tag]),
            )

    _side_by_side(work)

    seen = store.read(workspace, _CounterState()).seen
    assert len(seen) == len(set(seen)) == 60


def test_the_upgrade_drops_each_pin_s_stats_snapshots_and_nothing_else(tmp_path: Path) -> None:
    before = next(n for n, script in enumerate(STATE_MIGRATIONS) if "$.stats" in script)
    path = tmp_path / "state.db"
    old = WorkspaceDb(path, STATE_MIGRATIONS[:before])
    old.execute("INSERT INTO pinterest_weeks VALUES ('2026-12-21', 'done', NULL, 'now', '{}')")
    kept = {"id": "2026-12-21-1", "board": "Hiking Shirts", "url": "https://p/1", "slides": [1, 2]}
    snapshots = [{"range_end": "2026-12-27", "impressions": 120}]
    for pin_id, payload in (("one", {**kept, "stats": snapshots}), ("two", kept)):
        old.execute(
            "INSERT INTO pinterest_pins VALUES (?, '2026-12-21', NULL, 'tee', 'posted', ?)",
            (pin_id, json.dumps(payload)),
        )
    close_all_dbs()

    rows = state_db_at(path).rows("SELECT * FROM pinterest_pins ORDER BY id")

    assert [row[:5] for row in rows] == [
        (pin_id, "2026-12-21", None, "tee", "posted") for pin_id in ("one", "two")
    ]
    assert [json.loads(row[5]) for row in rows] == [kept, kept]


def test_the_upgrade_takes_a_pin_s_missing_id_from_its_pinterest_address(tmp_path: Path) -> None:
    before = next(n for n, script in enumerate(STATE_MIGRATIONS) if "pinterest_sandbox" in script)
    path = tmp_path / "state.db"
    old = WorkspaceDb(path, STATE_MIGRATIONS[:before])
    old.execute("INSERT INTO pinterest_weeks VALUES ('2026-12-21', 'done', NULL, 'now', '{}')")
    www = "https://www.pinterest.com/pin"
    pins = {
        "country": ({"url": "https://no.pinterest.com/pin/103", "pinterest_id": None}, "103"),
        "elsewhere": ({"url": "https://www.pinterest.com/studio/"}, None),
        "has-one": ({"url": f"{www}/101/", "pinterest_id": "7"}, "7"),
        "no-address": ({"url": None}, None),
        "sent": ({"url": f"{www}/104/sent/"}, None),
        "slash": ({"url": f"{www}/102/"}, "102"),
    }
    for pin_id, (payload, _) in pins.items():
        old.execute(
            "INSERT INTO pinterest_pins VALUES (?, '2026-12-21', NULL, 'tee', 'posted', ?)",
            (pin_id, json.dumps(payload)),
        )
    close_all_dbs()

    rows = state_db_at(path).rows("SELECT id, payload_json FROM pinterest_pins")

    found = {pin_id: json.loads(payload) for pin_id, payload in rows}
    assert {pin_id: payload.get("pinterest_id") for pin_id, payload in found.items()} == {
        pin_id: expected for pin_id, (_, expected) in pins.items()
    }
    assert found["slash"]["url"] == f"{www}/102/"


def test_the_upgrade_drops_the_pinterest_numbers_kept_beyond_a_day(tmp_path: Path) -> None:
    before = next(n for n, script in enumerate(STATE_MIGRATIONS) if "$.balance_reason" in script)
    path = tmp_path / "state.db"
    old = WorkspaceDb(path, STATE_MIGRATIONS[:before])
    kept = {"at": "2026-12-28T14:00:00Z", "shares": {"seasonal": 55, "new": 25, "best": 20}}
    numbers = {"clicks": 11, "balance_reason": "11 outbound clicks", "mix_reason": "2x"}
    with old.write() as conn:
        kv_set(conn, KV_PINTEREST_AUTO, json.dumps(kept | numbers))
        kv_set(conn, "schedule", json.dumps({"clicks": 1}))
    board = {"name": "Hiking Shirts", "id": "b-1"}
    old.execute(
        "INSERT INTO pinterest_boards VALUES ('Hiking Shirts', ?)",
        (json.dumps({**board, "pin_count": 4}),),
    )
    close_all_dbs()

    new = state_db_at(path)

    values = {
        row[0]: json.loads(row[1]) for row in new.rows("SELECT key, payload_json FROM kv_state")
    }
    assert values == {KV_PINTEREST_AUTO: kept, "schedule": {"clicks": 1}}
    [(payload,)] = new.rows("SELECT payload_json FROM pinterest_boards")
    assert json.loads(payload) == board


def test_the_upgrade_from_the_csv_days_knows_of_no_unresolved_board(tmp_path: Path) -> None:
    before = next(n for n, script in enumerate(STATE_MIGRATIONS) if "$.stats" in script)
    path = tmp_path / "state.db"
    old = WorkspaceDb(path, STATE_MIGRATIONS[:before])
    old.execute(
        "INSERT INTO pinterest_boards VALUES ('Hiking Shirts', ?)",
        (json.dumps({"name": "Hiking Shirts"}),),
    )
    close_all_dbs()

    new = state_db_at(path)

    assert new.rows("SELECT * FROM pinterest_unresolved_boards") == []
    [(name,)] = new.rows("SELECT name FROM pinterest_boards")
    assert name == "Hiking Shirts"


def test_the_upgrade_claims_the_pins_of_an_upload_already_with_the_agent(tmp_path: Path) -> None:
    before = next(n for n, script in enumerate(STATE_MIGRATIONS) if "pinterest_claims" in script)
    path = tmp_path / "state.db"
    old = WorkspaceDb(path, STATE_MIGRATIONS[:before])
    sent = "2026-12-28T09:00:00Z"
    uploads = [
        {"csv": "1.csv", "sent_at": sent, "pin_ids": ["done"], "uploaded_at": sent},
        {"csv": "2.csv", "sent_at": sent, "pin_ids": ["open", "withdrawn"], "uploaded_at": None},
    ]
    weeks = (("2026-12-28", {"uploads": uploads}), ("2026-12-21", {}))
    for week, payload in weeks:
        old.execute(
            "INSERT INTO pinterest_weeks VALUES (?, 'running', NULL, 'now', ?)",
            (week, json.dumps(payload)),
        )
    for pin_id, status in (("done", "scheduled"), ("open", "approved"), ("withdrawn", "pending")):
        old.execute(
            "INSERT INTO pinterest_pins VALUES (?, '2026-12-28', NULL, 'tee', ?, ?)",
            (pin_id, status, json.dumps({"id": pin_id, "slides": [1, 2]})),
        )
    for key in ("pinterest_shadow", "kept"):
        old.execute("INSERT INTO kv_state VALUES (?, 'now', '{}')", (key,))
    close_all_dbs()

    db = state_db_at(path)

    [(environment, pin_id, payload)] = db.rows("SELECT * FROM pinterest_claims")
    assert (environment, pin_id) == ("production", "open")
    claim = json.loads(payload)
    assert claim.pop("id")
    assert claim == {
        "environment": "production",
        "upload": "legacy-2026-12-28-2",
        "kind": "csv",
        "pin": {"id": "open", "slides": [1, 2]},
        "claimed_at": sent,
        "sent_at": sent,
    }
    # The old record of a failed copy, which had the pin's details in it.
    assert db.rows("SELECT key FROM kv_state") == [("kept",)]


def test_the_upgrade_gives_each_claim_an_id_of_its_own(tmp_path: Path) -> None:
    before = next(n for n, script in enumerate(STATE_MIGRATIONS) if "randomblob" in script)
    path = tmp_path / "state.db"
    old = WorkspaceDb(path, STATE_MIGRATIONS[:before])
    saved = [
        ("production", "p1", {"kind": "csv", "pin": {"id": "p1"}, "upload": "u1"}),
        ("sandbox", "p1", {"kind": "shadow", "pin": {"id": "p1"}, "before": []}),
    ]
    for environment, pin_id, claim in saved:
        old.execute(
            "INSERT INTO pinterest_claims VALUES (?, ?, ?)",
            (environment, pin_id, json.dumps(claim)),
        )
    close_all_dbs()

    rows = state_db_at(path).rows("SELECT * FROM pinterest_claims ORDER BY rowid")

    claims = [(environment, pin_id, json.loads(payload)) for environment, pin_id, payload in rows]
    ids = {claim.pop("id") for *_key, claim in claims}
    assert (len(ids), claims) == (2, saved)


@pytest.mark.parametrize("used_the_api", [False, True])
def test_the_upgrade_vouches_for_boards_the_agent_read_before_the_api(
    tmp_path: Path, *, used_the_api: bool
) -> None:
    """Once the API was used, a board held by name alone may be the sandbox's."""
    before = next(n for n, script in enumerate(STATE_MIGRATIONS) if "pinterest_claims" in script)
    path = tmp_path / "state.db"
    old = WorkspaceDb(path, STATE_MIGRATIONS[:before])
    for name, board_id in (("Hiking Shirts", None), ("Trail Shirts", "b-2")):
        payload = json.dumps({"name": name, "id": board_id})
        old.execute("INSERT INTO pinterest_boards VALUES (?, ?)", (name, payload))
    if used_the_api:
        old.execute("INSERT INTO kv_state VALUES ('pinterest_calls', 'now', '{}')")
    close_all_dbs()

    rows = state_db_at(path).rows("SELECT name, payload_json FROM pinterest_boards")

    vouched = {name for name, payload in rows if json.loads(payload).get("vouched")}
    assert vouched == (set() if used_the_api else {"Hiking Shirts"})


SENT, LATER = "2026-12-28T09:00:00Z", "2026-12-28T10:00:00Z"


def _saved_with_uploads(
    path: Path, version: int, uploads: list[dict[str, Any]], turn: dict[str, Any] | None
) -> WorkspaceDb:
    """The database at ``version`` with one week, whose uploads are in its payload, and pins p1
    to p4, all approved."""
    old = WorkspaceDb(path, STATE_MIGRATIONS[:version])
    week = {"id": "2026-12-28", "turn": turn, "uploads": uploads}
    old.execute(
        "INSERT INTO pinterest_weeks VALUES ('2026-12-28', 'running', NULL, 'now', ?)",
        (json.dumps(week),),
    )
    for pin_id in ("p1", "p2", "p3", "p4"):
        old.execute(
            "INSERT INTO pinterest_pins VALUES (?, '2026-12-28', NULL, 'tee', 'approved', ?)",
            (pin_id, json.dumps({"id": pin_id})),
        )
    return old


def _uploads(db: WorkspaceDb) -> list[Any]:
    rows = db.rows("SELECT * FROM pinterest_uploads ORDER BY rowid")
    return [(*key, json.loads(payload)) for *key, payload in rows]


def _of_claims(db: WorkspaceDb) -> dict[str, Any]:
    rows = db.rows("SELECT pin_id, payload_json FROM pinterest_claims")
    return {pin_id: json.loads(payload)["upload"] for pin_id, payload in rows}


def _week_payload(db: WorkspaceDb) -> Any:
    [(payload,)] = db.rows("SELECT payload_json FROM pinterest_weeks")
    return json.loads(payload)


def test_the_upgrade_from_the_csv_days_gives_each_upload_a_row_and_an_id(tmp_path: Path) -> None:
    csv_days = next(n for n, script in enumerate(STATE_MIGRATIONS) if "$.stats" in script)
    path = tmp_path / "state.db"
    checked = {"verify_due": SENT, "checks": 2, "verified_at": None}
    uploads = [
        {"csv": "1.csv", "sent_at": SENT, "pin_ids": ["p1"], "uploaded_at": LATER, **checked},
        {"csv": "2.csv", "sent_at": SENT, "pin_ids": ["p2", "p3"], "unanswered_at": LATER},
        {"csv": "3.csv", "sent_at": LATER, "pin_ids": ["p3", "p4"], "uploaded_at": None},
    ]
    turn = {"kind": "post", "sent_at": LATER, "deadline": None}
    _saved_with_uploads(path, csv_days, uploads, turn)
    close_all_dbs()

    db = state_db_at(path)

    week = "2026-12-28"
    states = (("uploaded", LATER), ("unanswered", LATER), ("sending", None))
    assert _uploads(db) == [
        (
            f"legacy-{week}-{n}",
            week,
            upload["sent_at"],
            state,
            {
                "id": f"legacy-{week}-{n}",
                "week_id": week,
                **{key: upload[key] for key in ("csv", "sent_at", "pin_ids")},
                "state": state,
                "ended_at": ended_at,
            },
        )
        for n, (upload, (state, ended_at)) in enumerate(zip(uploads, states, strict=True), start=1)
    ]
    # p3 is in two: the later has it.
    assert _of_claims(db) == {
        "p2": f"legacy-{week}-2",
        "p3": f"legacy-{week}-3",
        "p4": f"legacy-{week}-3",
    }
    assert _week_payload(db) == {"id": week, "turn": {**turn, "upload": f"legacy-{week}-3"}}


def test_the_upgrade_keeps_the_ids_that_uploads_and_their_claims_have(tmp_path: Path) -> None:
    before = next(n for n, script in enumerate(STATE_MIGRATIONS) if "pinterest_uploads" in script)
    path = tmp_path / "state.db"
    uploads = [
        {"id": "a", "csv": "a.csv", "sent_at": SENT, "pin_ids": ["p1"], "unanswered_at": LATER},
        {"id": "b", "csv": "b.csv", "sent_at": LATER, "pin_ids": ["p2"], "uploaded_at": LATER},
    ]
    old = _saved_with_uploads(path, before, uploads, {"kind": "post", "sent_at": LATER})
    claims = {
        "p1": {"id": "1", "kind": "csv", "upload": "a", "unanswered": "It didn't say"},
        "p3": {"id": "3", "kind": "csv", "upload": None, "unanswered": None},
        "p4": {"id": "4", "kind": "post_now", "upload": None, "unanswered": "timed out"},
    }
    for pin_id, claim in claims.items():
        old.execute(
            "INSERT INTO pinterest_claims VALUES ('production', ?, ?)", (pin_id, json.dumps(claim))
        )
    close_all_dbs()

    db = state_db_at(path)

    found = [(upload_id, state) for upload_id, _week, _sent, state, _payload in _uploads(db)]
    assert found == [("a", "unanswered"), ("b", "uploaded")]
    rows = db.rows("SELECT pin_id, payload_json FROM pinterest_claims")
    # Only the upload says whether it was answered for.
    assert {pin_id: json.loads(payload) for pin_id, payload in rows} == {
        "p1": {"id": "1", "kind": "csv", "upload": "a"},
        "p3": {"id": "3", "kind": "csv", "upload": None},
        "p4": claims["p4"],
    }
    # The last upload has ended, so the turn has none to end.
    assert _week_payload(db)["turn"] == {"kind": "post", "sent_at": LATER, "upload": None}


def test_the_upgrade_moves_what_nobody_could_tell_of_a_pin_into_one_record(tmp_path: Path) -> None:
    before = next(n for n, script in enumerate(STATE_MIGRATIONS) if "$.look_again" in script)
    path = tmp_path / "state.db"
    old = WorkspaceDb(path, STATE_MIGRATIONS[:before])
    old.execute("INSERT INTO pinterest_weeks VALUES ('2026-12-28', 'running', NULL, 'now', '{}')")
    late = (
        "whether it posted: a similar pin went up on Feb 5, more than a day after its time. Check"
    )
    unsure = {
        "p1": {"reason": "board_unknown", "text": "The app can't tell", "looks": 3}
        | {"retry_at": LATER, "sandbox_signed_in": True},
        "p2": {"reason": "went_up_late", "text": late, "looks": 1}
        | {"retry_at": None, "sandbox_signed_in": False},
        "p3": None,
    }
    for pin_id, record in unsure.items():
        payload = json.dumps({"id": pin_id, "unsure": record})
        old.execute(
            "INSERT INTO pinterest_pins VALUES (?, '2026-12-28', NULL, 'tee', 'scheduled', ?)",
            (pin_id, payload),
        )
        copy = json.dumps({"pin": json.loads(payload)})
        old.execute("INSERT INTO pinterest_claims VALUES ('sandbox', ?, ?)", (pin_id, copy))
        old.execute(
            "INSERT INTO pinterest_shadow VALUES (?, ?, 'waiting', ?)", (pin_id, SENT, copy)
        )
    look = {"pin_id": "p4", "pinterest_id": "101", "reason": "absent"}
    state = json.dumps({"writes": 2, "linked": 4, "looks": [look]})
    old.execute("INSERT INTO kv_state VALUES ('pinterest_inventory', 'now', ?)", (state,))
    close_all_dbs()

    db = state_db_at(path)

    rows = db.rows("SELECT id, payload_json FROM pinterest_pins")
    assert {pin_id: json.loads(payload) for pin_id, payload in rows} == {
        "p1": {
            "id": "p1",
            "look_again": {"reason": "board_unknown", "looks": 3, "retry_at": LATER}
            | {"sandbox_signed_in": True, "sign_in": 0, "went_up_on": None},
        },
        "p2": {
            "id": "p2",
            "look_again": {"reason": "went_up_late", "looks": 1, "retry_at": None}
            | {"sandbox_signed_in": False, "sign_in": 0, "went_up_on": "Feb 5"},
        },
        "p3": {"id": "p3"},
    }
    for table in ("pinterest_claims", "pinterest_shadow"):
        copies = db.rows(f"SELECT pin_id, payload_json FROM {table}")
        assert {of: json.loads(payload) for of, payload in copies} == {
            of: {"pin": {"id": of}} for of in unsure
        }
    [(inventory,)] = db.rows("SELECT payload_json FROM kv_state")
    assert json.loads(inventory) == {"writes": 2, "linked": 4}
