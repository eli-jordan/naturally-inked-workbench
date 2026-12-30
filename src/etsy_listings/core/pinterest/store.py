"""Pin weeks, pins, boards and SEO variants in ``state.db`` (technical design, *Data model*;
ADR-0078): key columns for the queries, each record whole in ``payload_json``."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Final

from pydantic import TypeAdapter

from etsy_listings.core.clients.pinterest import SANDBOX_PREFIX, sandbox_board_name
from etsy_listings.core.pinterest.model import (
    Board,
    Pin,
    PinStatus,
    PinWeek,
    SandboxTest,
    SeoVariant,
    same_words,
)
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

PINNED: Final[tuple[PinStatus, ...]] = ("scheduled", "posted")
"""The statuses that keep a listing from another pin for 4 weeks (spec, *Which listings get
pinned*)."""

LOST_TRACK: Final = (
    "Pinterest was disconnected before the app knew whether this was posted. Look on Pinterest"
)

_PINS_WHERE = "SELECT payload_json FROM pinterest_pins WHERE"
_OF_SANDBOX = (
    "(COALESCE(json_extract(payload_json, '$.id'), '') IN "
    "(SELECT id FROM pinterest_excluded WHERE kind = 'board') "
    f"OR name LIKE '{SANDBOX_PREFIX}%')"
)
type _Found = tuple[str, str, str | None]
"""A sandbox object: ``board`` or ``pin``, Pinterest's id and a board's name."""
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

    def sandbox_posted(self) -> list[Pin]:
        """The posted pins whose Pinterest id is a sandbox pin's."""
        pinterest_id = "json_extract(payload_json, '$.pinterest_id')"
        listed = "(SELECT id FROM pinterest_excluded WHERE kind = 'pin')"
        return self._db.records(Pin, f"{_PINS_WHERE} {pinterest_id} IN {listed} ORDER BY id")

    def sandbox_pin_ids(self) -> frozenset[str]:
        """Pinterest's ids of every pin the sandbox has listed, whoever made it."""
        return self._ids("SELECT id FROM pinterest_excluded WHERE kind = 'pin'")

    def sandbox_copy_ids(self) -> frozenset[str]:
        """Those of the copies on record."""
        copied = "json_extract(payload_json, '$.sandbox_pin_id')"
        return self._ids(f"SELECT {copied} FROM pinterest_sandbox")

    def sandbox_board_ids(self) -> frozenset[str]:
        return self._ids("SELECT id FROM pinterest_excluded WHERE kind = 'board'")

    def own_boards(self) -> dict[str, str]:
        """The names, by Pinterest's id, of the boards known to be the account's own: each was in
        its list and then not in a later one of the sandbox."""
        sql = (
            "SELECT id, name FROM pinterest_own_boards WHERE id NOT IN "
            "(SELECT id FROM pinterest_excluded WHERE kind = 'board')"
        )
        return dict(self._db.rows(sql))

    def put_own_boards(self, boards: Mapping[str, str], *, now: datetime) -> None:
        """``boards``: names by id."""
        with self._db.write() as conn:
            conn.executemany(
                "INSERT INTO pinterest_own_boards (id, name, seen_at) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET name = excluded.name",
                [(of, name, now.isoformat()) for of, name in boards.items()],
            )

    def sandbox_board_names(self) -> frozenset[str]:
        """Of every board the sandbox has ever had."""
        return self._ids("SELECT name FROM pinterest_excluded WHERE kind = 'board'")

    def exclude(
        self, *, boards: Mapping[str, str] | None = None, pins: Iterable[str] = (), now: datetime
    ) -> None:
        """Sandbox ``boards`` (names by id) and ``pins``, which no reader of the account's own
        lists may take for its own from now on."""
        found: list[_Found] = [("board", of, name) for of, name in (boards or {}).items()]
        found += [("pin", pin_id, None) for pin_id in pins]
        with self._db.write() as conn:
            _exclude(conn, found, now)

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

    def put_sandbox_board(self, name: str, board_id: str, *, now: datetime) -> None:
        """A board made in the sandbox, ``name`` its own there."""
        with self._db.write() as conn:
            _exclude(conn, [("board", board_id, name)], now)
            conn.execute(
                "INSERT INTO pinterest_sandbox_boards (name, board_id, created_at) "
                "VALUES (?, ?, ?) ON CONFLICT(name) DO UPDATE SET board_id = excluded.board_id",
                (name, board_id, now.isoformat()),
            )

    def keep_sandbox_boards(self, listed: Mapping[str, str], *, now: datetime) -> None:
        """The sandbox's boards, after a full listing of it (names by id): of several with one name
        the one copies already go on, else the first; and none that is gone or renamed."""
        held = self.sandbox_boards().items()
        kept = {name: of for name, of in held if same_words(name, listed.get(of, ""))}
        for board_id, name in listed.items():
            if not any(same_words(name, other) for other in kept):
                kept[name] = board_id
        with self._db.write() as conn:
            conn.execute("DELETE FROM pinterest_sandbox_boards")
            conn.executemany(
                "INSERT INTO pinterest_sandbox_boards (name, board_id, created_at) "
                "VALUES (?, ?, ?)",
                [(name, board_id, now.isoformat()) for name, board_id in kept.items()],
            )

    def sandbox_boards(self) -> dict[str, str]:
        """The boards the sandbox has, by their names there, with Pinterest's ids. Copies go only on
        those :meth:`sandbox_board` finds."""
        return dict(self._db.rows("SELECT name, board_id FROM pinterest_sandbox_boards"))

    def sandbox_board(self, name: str) -> str | None:
        """The id of the sandbox board that copies of pins on the board ``name`` go on. One that
        an earlier version made under the same name isn't used any more."""
        twin = sandbox_board_name(name)
        return next(
            (of for held, of in self.sandbox_boards().items() if same_words(held, twin)), None
        )

    def _ids(self, sql: str) -> frozenset[str]:
        return frozenset(found for (found,) in self._db.rows(sql) if found is not None)

    def forget_pinterest(self) -> None:
        """Drops what came from Pinterest: each pin's id and address, each board's id, and all of
        a sandbox test but its pin's id. Pins keep their board, status and every other field. Of
        the boards, :meth:`lasting_boards` stay.

        The sandbox's pin and board ids stay because its pins do too: the account's own list has
        them after the next sign-in, and only these ids tell them apart (ADR-0082). So do the
        copies shadow posting still owes, without what Pinterest said of them, and the creates
        whose outcome isn't known: of a copy only its id is kept once it is found, and a real pin
        is the seller's to look for."""
        lasting = self.lasting_boards()
        with self._db.write() as conn:
            conn.execute(
                "UPDATE pinterest_pins SET payload_json = "
                "json_remove(payload_json, '$.pinterest_id', '$.id_verified', '$.url', "
                "'$.dispatch.board_id', '$.dispatch.before', '$.dispatch.candidates')"
            )
            _replace_boards(conn, lasting)
            conn.execute("DELETE FROM pinterest_own_boards")
            conn.execute(
                "UPDATE pinterest_claims SET payload_json = "
                "json_set(payload_json, '$.forgotten', json('true')) WHERE environment = 'sandbox'"
            )
            conn.execute(
                "UPDATE pinterest_sandbox SET payload_json = json_object("
                "'sandbox_pin_id', json_extract(payload_json, '$.sandbox_pin_id'))"
            )
            conn.execute(
                "UPDATE pinterest_shadow SET payload_json = "
                "json_set(payload_json, '$.missed', 'Pinterest was disconnected') "
                "WHERE json_extract(payload_json, '$.missed') IS NOT NULL"
            )
            # The review text of a live post, whose board and look-alikes were known by id.
            conn.execute(
                "UPDATE pinterest_claims SET payload_json = json_remove("
                "json_set(payload_json, '$.review', ?), '$.board_id', '$.before', "
                "'$.candidates') "
                "WHERE environment = 'production' AND "
                "json_extract(payload_json, '$.kind') = 'post_now'",
                (LOST_TRACK,),
            )

    def last_pinned(self) -> dict[str, datetime]:
        """When each listing's latest scheduled or posted pin went up, or will."""
        latest: dict[str, datetime] = {}
        for pin in self.pins_with(PINNED):
            # Compared as datetimes, not as the column's text: slots carry their UTC offset,
            # which changes with daylight saving.
            if (at := pin.went_up_at) is not None:
                latest[pin.listing_name] = max(latest.get(pin.listing_name, at), at)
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
            _replace_boards(conn, boards)

    def verified_boards(self) -> list[Board]:
        """The boards known to be the account's own: the only ones the seller or the agent is
        offered, and an upload may name as existing."""
        own = self.own_boards()
        return [board for board in self.boards() if board.id in own]

    def lasting_boards(self) -> list[Board]:
        """The boards a disconnect keeps, as it leaves them: those whose name is known to be the
        account's. Only its id could tell any other from the sandbox's."""
        own = self.own_boards()
        return [
            board.model_copy(update={"id": None, "vouched": True})
            for board in self.boards()
            if board.vouched or board.id in own
        ]

    def boards(self) -> list[Board]:
        """Every board on record, those not told from the sandbox's yet too. One saved under a
        sandbox board's id, or a name kept for the sandbox, is left out."""
        sql = f"SELECT payload_json FROM pinterest_boards WHERE NOT {_OF_SANDBOX} ORDER BY name"
        return self._db.records(Board, sql)

    def drop_sandbox_boards(self) -> int:
        """Forgets the boards saved under a sandbox board's id or name; how many there were."""
        return self._db.execute(f"DELETE FROM pinterest_boards WHERE {_OF_SANDBOX}")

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


def _replace_boards(conn: sqlite3.Connection, boards: Iterable[Board]) -> None:
    conn.execute("DELETE FROM pinterest_boards")
    conn.executemany(
        "INSERT INTO pinterest_boards (name, payload_json) VALUES (?, ?) "
        "ON CONFLICT(name) DO NOTHING",
        [(board.name, board.model_dump_json()) for board in boards],
    )


def write_sandbox_test(
    conn: sqlite3.Connection, test: SandboxTest, *, forgotten: bool = False
) -> None:
    """The copy on record and, in the same transaction, its id kept out of the account's lists.
    One ``forgotten`` by a disconnect is kept as :meth:`PinterestStore.forget_pinterest` leaves
    them."""
    if test.sandbox_pin_id is not None:
        _exclude(conn, [("pin", test.sandbox_pin_id, None)], test.created_at)
    payload = json.dumps({"sandbox_pin_id": test.sandbox_pin_id})
    if not forgotten:
        payload = test.model_dump_json()
    conn.execute(
        "INSERT INTO pinterest_sandbox (id, pin_id, kind, created_at, payload_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (test.id, test.pin_id, test.kind, test.created_at.isoformat(), payload),
    )


def _exclude(conn: sqlite3.Connection, found: Iterable[_Found], now: datetime) -> None:
    conn.executemany(
        "INSERT INTO pinterest_excluded (kind, id, name, seen_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(kind, id) DO UPDATE SET name = COALESCE(excluded.name, name)",
        [(kind, of, name, now.isoformat()) for kind, of, name in found],
    )


def _marks(values: Sequence[object]) -> str:
    return ", ".join("?" for _ in values)
