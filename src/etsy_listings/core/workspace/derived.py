"""Disposable answers in one ``cache.db`` table (ADR-0078): those computed from files, found
only at the stamp of the files they came from, and those fetched from a service, served for a
time. Nothing needs invalidating, and a cache that can't be read or written only costs getting
the answer again."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from etsy_listings.core.workspace.file_version import file_version
from etsy_listings.core.workspace.sqlite import WorkspaceDb, cache_db
from etsy_listings.core.workspace.workspace import Workspace

LISTING_INDEX = "listing-index"


def path_stamp(path: Path) -> tuple[str, str]:
    """A file's key and its stamp now."""
    resolved = path.resolve()
    return str(resolved).casefold(), repr(file_version(resolved))


@dataclass(frozen=True)
class Derived:
    db: WorkspaceDb
    kind: str

    @classmethod
    def of(cls, workspace: Workspace, kind: str) -> Derived:
        return cls(cache_db(workspace), kind)

    def get(self, key: str, stamp: str = "") -> str | None:
        return self.get_many({key: stamp}).get(key)

    def get_many(self, stamps: Mapping[str, str]) -> dict[str, str]:
        rows = self.stamped(stamps)
        return {key: value for key, (stamp, value) in rows.items() if stamp == stamps[key]}

    def stamped(self, keys: Iterable[str]) -> dict[str, tuple[str, str]]:
        """Each saved key's stamp and value, whatever the stamp."""
        wanted = list(keys)
        marks = ",".join("?" * len(wanted))
        sql = f"SELECT key, stamp, value FROM derived WHERE kind = ? AND key IN ({marks})"
        with suppress(OSError, sqlite3.Error):
            rows = self.db.rows(sql, (self.kind, *wanted)) if wanted else []
            return {key: (stamp, value) for key, stamp, value in rows}
        return {}

    def all(self) -> dict[str, str]:
        sql = "SELECT key, value FROM derived WHERE kind = ?"
        with suppress(OSError, sqlite3.Error):
            return dict(self.db.rows(sql, (self.kind,)))
        return {}

    def put(self, key: str, value: str, stamp: str = "") -> None:
        self.put_many([(key, stamp, value)])

    def put_many(self, rows: list[tuple[str, str, str]]) -> None:
        if rows:
            with suppress(OSError, sqlite3.Error):
                self.write(lambda conn: self.insert(conn, rows))

    def insert(self, conn: sqlite3.Connection, rows: list[tuple[str, str, str]]) -> None:
        sql = "INSERT OR REPLACE INTO derived (kind, key, stamp, value) VALUES (?, ?, ?, ?)"
        conn.executemany(sql, [(self.kind, *row) for row in rows])

    def write[T](self, action: Callable[[sqlite3.Connection], T]) -> T:
        return self.db.change(action)

    def move(self, old: str, new: str) -> None:
        """Whatever was at ``new`` goes, even when ``old`` has no answer to take its place."""
        if old == new:
            return

        def move(conn: sqlite3.Connection) -> None:
            conn.execute("DELETE FROM derived WHERE kind = ? AND key = ?", (self.kind, new))
            sql = "UPDATE derived SET key = ? WHERE kind = ? AND key = ?"
            conn.execute(sql, (new, self.kind, old))

        with suppress(OSError, sqlite3.Error):
            self.db.change(move)

    def remove(self, key: str) -> None:
        sql = "DELETE FROM derived WHERE kind = ? AND key = ?"
        with suppress(OSError, sqlite3.Error):
            self.db.execute(sql, (self.kind, key))


class FetchedAnswers:
    """What a service answered, each served until it is ``ttl`` old. ``kind`` carries a
    version, bumped when a cached shape changes, so an older build's answer is fetched again
    rather than decoded into something wrong."""

    def __init__(
        self,
        db: WorkspaceDb,
        kind: str,
        *,
        ttl: timedelta,
        clock: Callable[[], float] = time.time,
        context: Mapping[str, Any] | None = None,
    ) -> None:
        self._kept, self._ttl, self._clock = Derived(db, kind), ttl.total_seconds(), clock
        self._context = context

    def get_many[T](self, keys: Iterable[str], shape: TypeAdapter[T]) -> dict[str, T]:
        found: dict[str, T] = {}
        for key, (fetched_at, value) in self._kept.stamped(keys).items():
            with suppress(ValueError):
                if self._clock() - float(fetched_at) < self._ttl:
                    found[key] = shape.validate_json(value, context=self._context)
        return found

    def put_many[T](self, answers: Mapping[str, T], shape: TypeAdapter[T]) -> None:
        now = repr(self._clock())
        rows = [(key, now, shape.dump_json(value).decode()) for key, value in answers.items()]
        self._kept.put_many(rows)

    def get_or_fetch[T](self, key: str, shape: TypeAdapter[T], fetch: Callable[[], T]) -> T:
        found = self.get_many([key], shape)
        if key not in found:
            found[key] = fetch()
            self.put_many(found, shape)
        return found[key]
