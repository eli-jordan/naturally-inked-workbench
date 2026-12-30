"""Pin weeks, pins, boards and SEO variants in ``state.db`` (technical design, *Data model*;
ADR-0078): key columns for the queries, each record whole in ``payload_json``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Final

from pydantic import TypeAdapter

from etsy_listings.core.pinterest.model import (
    Board,
    Pin,
    PinStatus,
    PinWeek,
    SandboxTest,
    SeoVariant,
)
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

PINNED: Final[tuple[PinStatus, ...]] = ("scheduled", "posted")
"""The statuses that keep a listing from another pin for 4 weeks (spec, *Which listings get
pinned*)."""

_PINS_WHERE = "SELECT payload_json FROM pinterest_pins WHERE"
_VARIANTS = TypeAdapter(tuple[SeoVariant, ...])


class PinterestStore:
    def __init__(self, workspace: Workspace) -> None:
        self._db = state_db(workspace)

    def put_week(self, week: PinWeek) -> None:
        self._db.execute(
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
        self._db.execute(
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

    def sandbox_pin_ids(self) -> frozenset[str]:
        """Pinterest's ids of the pins the app made in the sandbox."""
        return self._ids(
            "SELECT json_extract(payload_json, '$.sandbox_pin_id') FROM pinterest_sandbox"
        )

    def sandbox_board_ids(self) -> frozenset[str]:
        return self._ids("SELECT board_id FROM pinterest_sandbox_boards")

    def put_sandbox_test(self, test: SandboxTest) -> None:
        self._db.execute(
            "INSERT INTO pinterest_sandbox (id, pin_id, kind, created_at, payload_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                test.id,
                test.pin_id,
                test.kind,
                test.created_at.isoformat(),
                test.model_dump_json(),
            ),
        )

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

    def put_sandbox_board(self, name: str, board_id: str, *, now: datetime) -> None:
        self._db.execute(
            "INSERT INTO pinterest_sandbox_boards (name, board_id, created_at) VALUES (?, ?, ?)",
            (name, board_id, now.isoformat()),
        )

    def sandbox_boards(self) -> dict[str, str]:
        """Pinterest's id of each board the app made in the sandbox, by name."""
        return dict(self._db.rows("SELECT name, board_id FROM pinterest_sandbox_boards"))

    def sandbox_board(self, name: str) -> str | None:
        return self.sandbox_boards().get(name)

    def _ids(self, sql: str) -> frozenset[str]:
        return frozenset(found for (found,) in self._db.rows(sql) if found is not None)

    def forget_pinterest(self) -> None:
        """Drops what came from Pinterest: each pin's id and address, each board's id, and all of
        a sandbox test but its pin's id. Pins keep their board, status and every other field.

        The sandbox's pin and board ids stay because its pins do too: the account's own list has
        them after the next sign-in, and only these ids tell them apart (ADR-0082)."""
        with self._db.write() as conn:
            conn.execute(
                "UPDATE pinterest_pins SET payload_json = "
                "json_remove(payload_json, '$.pinterest_id', '$.url')"
            )
            conn.execute(
                "UPDATE pinterest_boards SET payload_json = json_remove(payload_json, '$.id')"
            )
            conn.execute(
                "UPDATE pinterest_sandbox SET payload_json = json_object("
                "'sandbox_pin_id', json_extract(payload_json, '$.sandbox_pin_id'))"
            )

    def last_pinned(self) -> dict[str, datetime]:
        """Each listing's latest scheduled or posted pin's slot."""
        latest: dict[str, datetime] = {}
        for pin in self.pins_with(PINNED):
            # Compared as datetimes, not as the column's text: slots carry their UTC offset,
            # which changes with daylight saving.
            if pin.slot_at is not None:
                before = latest.get(pin.listing_name, pin.slot_at)
                latest[pin.listing_name] = max(before, pin.slot_at)
        return latest

    def put_board(self, board: Board) -> None:
        self._db.execute(
            "INSERT INTO pinterest_boards (name, payload_json) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET payload_json = excluded.payload_json",
            (board.name, board.model_dump_json()),
        )

    def replace_boards(self, boards: Sequence[Board]) -> None:
        """The account's boards as a read-back saw them, and no others; of two with one name, the
        first."""
        with self._db.write() as conn:
            conn.execute("DELETE FROM pinterest_boards")
            conn.executemany(
                "INSERT INTO pinterest_boards (name, payload_json) VALUES (?, ?) "
                "ON CONFLICT(name) DO NOTHING",
                [(board.name, board.model_dump_json()) for board in boards],
            )

    def boards(self) -> list[Board]:
        return self._db.records(Board, "SELECT payload_json FROM pinterest_boards ORDER BY name")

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


def _marks(values: Sequence[object]) -> str:
    return ", ".join("?" for _ in values)
