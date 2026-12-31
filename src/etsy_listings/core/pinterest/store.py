"""Pin weeks, pins, their sandbox copies and SEO variants in ``state.db`` (technical design,
*Data model*; ADR-0078): key columns for the queries, each record whole in ``payload_json``."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from typing import Final, get_args

from pydantic import TypeAdapter

from etsy_listings.core.pinterest import identity
from etsy_listings.core.pinterest.lifecycle import counts_as_pinned
from etsy_listings.core.pinterest.model import (
    Pin,
    PinStatus,
    PinWeek,
    SandboxTest,
    SeoVariant,
)
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

PINNED: Final[tuple[PinStatus, ...]] = tuple(
    status for status in get_args(PinStatus) if counts_as_pinned(status)
)

_PINS_WHERE = "SELECT payload_json FROM pinterest_pins WHERE"
_VARIANTS = TypeAdapter(tuple[SeoVariant, ...])


class PinterestStore:
    def __init__(self, workspace: Workspace) -> None:
        self._db = state_db(workspace)

    def put_week(self, week: PinWeek) -> None:
        self._db.change(lambda conn: write_week(conn, week))

    def delete_week(self, week_id: date) -> None:
        """The week and its pins: a build whose thread didn't start, so the next run retries."""
        with self._db.write() as conn:
            conn.execute("DELETE FROM pinterest_pins WHERE week_id = ?", (week_id.isoformat(),))
            conn.execute("DELETE FROM pinterest_weeks WHERE id = ?", (week_id.isoformat(),))

    def week(self, week_id: date) -> PinWeek | None:
        sql = "SELECT payload_json FROM pinterest_weeks WHERE id = ?"
        return self._db.record(PinWeek, sql, week_id.isoformat())

    def weeks(self) -> list[PinWeek]:
        """Newest first."""
        sql = "SELECT payload_json FROM pinterest_weeks ORDER BY id DESC"
        return self._db.records(PinWeek, sql)

    def put_pin(self, pin: Pin) -> None:
        self._db.change(lambda conn: write_pin(conn, pin))

    def pin(self, pin_id: str) -> Pin | None:
        return self._db.record(Pin, f"{_PINS_WHERE} id = ?", pin_id)

    def pins(self, week_id: date) -> list[Pin]:
        """In slot order, removed pins (no slot) last."""
        sql = f"{_PINS_WHERE} week_id = ? ORDER BY slot_at IS NULL, slot_at, id"
        return self._db.records(Pin, sql, week_id.isoformat())

    def pins_with(self, statuses: Sequence[PinStatus]) -> list[Pin]:
        """Every week's pins at ``statuses``, in slot order."""
        sql = f"{_PINS_WHERE} status IN ({_marks(statuses)}) ORDER BY slot_at, id"
        return self._db.records(Pin, sql, *statuses)

    def listing_pins(self, listing_name: str, statuses: Sequence[PinStatus]) -> list[Pin]:
        """The listing's pins at any of ``statuses``, in any week."""
        sql = f"{_PINS_WHERE} listing_name = ? AND status IN ({_marks(statuses)}) ORDER BY id"
        return self._db.records(Pin, sql, listing_name, *statuses)

    def remaking(self) -> list[Pin]:
        """Every pin waiting for a remake's new AI scene, in any week."""
        remaking = "json_extract(payload_json, '$.remaking') IS NOT NULL"
        return self._db.records(Pin, f"{_PINS_WHERE} {remaking} ORDER BY id")

    def pinterest_ids(self) -> frozenset[str]:
        """Pinterest's own id of every pin that has one."""
        return self._ids("SELECT json_extract(payload_json, '$.pinterest_id') FROM pinterest_pins")

    def pins_linked_to(self, pinterest_ids: Iterable[str]) -> list[Pin]:
        """The pins that have one of Pinterest's own ids given."""
        linked = "json_extract(payload_json, '$.pinterest_id') IN (SELECT value FROM json_each(?))"
        sql = f"{_PINS_WHERE} {linked} ORDER BY id"
        return self._db.records(Pin, sql, json.dumps(list(pinterest_ids)))

    def sandbox_copy_ids(self) -> frozenset[str]:
        """Those of the copies on record."""
        copied = "json_extract(payload_json, '$.sandbox_pin_id')"
        return self._ids(f"SELECT {copied} FROM pinterest_sandbox")

    def put_sandbox_test(self, test: SandboxTest) -> None:
        with self._db.write() as conn:
            write_sandbox_test(conn, test)

    def sandbox_tests(self, pin_id: str) -> list[SandboxTest]:
        """The pin's, the latest last, without those from before a disconnect."""
        sql = (
            "SELECT payload_json FROM pinterest_sandbox WHERE pin_id = ? "
            "AND json_extract(payload_json, '$.status') IS NOT NULL ORDER BY rowid"
        )
        return self._db.records(SandboxTest, sql, pin_id)

    def sandbox_kinds(self, pin_id: str) -> list[str]:
        """The kind of each test the pin has had, those from before a disconnect too."""
        sql = "SELECT kind FROM pinterest_sandbox WHERE pin_id = ? ORDER BY rowid"
        return [kind for (kind,) in self._db.rows(sql, (pin_id,))]

    def _ids(self, sql: str) -> frozenset[str]:
        return frozenset(found for (found,) in self._db.rows(sql) if found is not None)

    def last_pinned(self) -> dict[str, datetime]:
        """When each listing's latest scheduled or posted pin went up, or will."""
        latest: dict[str, datetime] = {}
        for pin in self.pins_with(PINNED):
            # Compared as datetimes, not as the column's text: slots carry their UTC offset,
            # which changes with daylight saving.
            if (at := pin.went_up_at) is not None:
                latest[pin.listing_name] = max(latest.get(pin.listing_name, at), at)
        return latest

    def put_seo(self, listing_name: str, variants: tuple[SeoVariant, ...]) -> None:
        self._db.execute(
            "INSERT INTO pinterest_seo (listing_name, payload_json) VALUES (?, ?) "
            "ON CONFLICT(listing_name) DO UPDATE SET payload_json = excluded.payload_json",
            (listing_name, _VARIANTS.dump_json(variants).decode()),
        )

    def seo(self, listing_name: str) -> tuple[SeoVariant, ...]:
        rows = self._db.rows(
            "SELECT payload_json FROM pinterest_seo WHERE listing_name = ?", (listing_name,)
        )
        return next((_VARIANTS.validate_json(payload) for (payload,) in rows), ())

    def variant(self, listing_name: str, variant_id: str | None) -> SeoVariant | None:
        return next((v for v in self.seo(listing_name) if v.id == variant_id), None)


def write_week(conn: sqlite3.Connection, week: PinWeek) -> None:
    conn.execute(
        "INSERT INTO pinterest_weeks (id, status, thread_id, created_at, payload_json) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
        "status = excluded.status, thread_id = excluded.thread_id, "
        "payload_json = excluded.payload_json",
        (
            week.id.isoformat(),
            week.status,
            week.thread_id,
            week.created_at.isoformat(),
            week.model_dump_json(),
        ),
    )


def pin_in(conn: sqlite3.Connection, pin_id: str) -> Pin | None:
    row = conn.execute(f"{_PINS_WHERE} id = ?", (pin_id,)).fetchone()
    return None if row is None else Pin.model_validate_json(row[0])


def write_pin(conn: sqlite3.Connection, pin: Pin) -> None:
    conn.execute(
        "INSERT INTO pinterest_pins "
        "(id, week_id, slot_at, listing_name, status, payload_json) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
        "slot_at = excluded.slot_at, listing_name = excluded.listing_name, "
        "status = excluded.status, payload_json = excluded.payload_json",
        (
            pin.id,
            pin.week_id.isoformat(),
            None if pin.slot_at is None else pin.slot_at.isoformat(),
            pin.listing_name,
            pin.status,
            pin.model_dump_json(),
        ),
    )


def forget_in(conn: sqlite3.Connection) -> None:
    """What a disconnect drops of the pins and their sandbox copies: each pin's id and address,
    and all of a sandbox test but its pin's id. Pins keep their board, status and every other
    field."""
    conn.execute(
        "UPDATE pinterest_pins SET payload_json = "
        "json_remove(payload_json, '$.pinterest_id', '$.id_verified', '$.url', "
        "'$.dispatch.board_id', '$.dispatch.before', '$.dispatch.candidates', "
        "'$.dispatch.chosen')"
    )
    conn.execute(
        "UPDATE pinterest_sandbox SET payload_json = json_object("
        "'sandbox_pin_id', json_extract(payload_json, '$.sandbox_pin_id'))"
    )


def write_sandbox_test(
    conn: sqlite3.Connection, test: SandboxTest, *, forgotten: bool = False
) -> None:
    """The copy on record and, in the same transaction, its id kept out of the account's lists.
    One ``forgotten`` by a disconnect is kept as :func:`forget_in` leaves them."""
    if test.sandbox_pin_id is not None:
        identity.exclude_in(conn, pins=[test.sandbox_pin_id], now=test.created_at)
    payload = json.dumps({"sandbox_pin_id": test.sandbox_pin_id})
    if not forgotten:
        payload = test.model_dump_json()
    conn.execute(
        "INSERT INTO pinterest_sandbox (id, pin_id, kind, created_at, payload_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (test.id, test.pin_id, test.kind, test.created_at.isoformat(), payload),
    )


def _marks(values: Sequence[object]) -> str:
    return ", ".join("?" for _ in values)
