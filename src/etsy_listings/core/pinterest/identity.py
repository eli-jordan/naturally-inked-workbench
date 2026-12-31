"""Whose a board or pin on Pinterest is (ADR-0082; ``CONTEXT.md``, *The account's own*).

Pinterest lists the sandbox's boards and pins with the account's, with nothing that tells them
apart, while the sandbox lists only its own. So the id of everything the sandbox has ever listed is
kept, and a board is the account's own only once a listing of the sandbox made after it was seen
doesn't have it; or, while the sandbox can't be listed, once the account has it under a name that
is vouched for (:attr:`Board.vouched`) and that no sandbox board on record shares. A sandbox pin is
always on a sandbox board, so its board tells what a pin is.

This module alone reads and writes the tables behind that. It calls Pinterest for nothing and
changes no pin: ``core/application/pinterest/inventory.py`` does both."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal

from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    ApiPin,
    is_sandbox_name,
    sandbox_board_name,
)
from etsy_listings.core.pinterest import inventory_state
from etsy_listings.core.pinterest.model import Board, Pin, same_words
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

NOT_TOLD_APART: Final = (
    "The app can't tell whether the board {name} is yours or the sandbox's. "
    "Run naturally-inked-workbench pinterest auth --sandbox-only on the PC"
)
KEPT_NAME: Final = (
    "{name} can't be used: names that start with Sandbox · are for the app's test boards. "
    "Choose another board"
)
_TWO_OF_A_NAME: Final = (
    "Pinterest's sandbox has a board named {name} too, so the pin could go up on the wrong one. "
    "Choose another board"
)
_NOT_READ: Final = (
    "The app must find the board {name} on Pinterest first. "
    "Run naturally-inked-workbench pinterest auth on the PC"
)
_READING_BOARDS: Final = "The app is checking the board {name} on Pinterest first"

type _Found = tuple[Literal["board", "pin"], str, str | None]
"""A sandbox object: Pinterest's id, and a board's name."""


@dataclass(frozen=True)
class AccountBoards:
    """One reading of the account's list, without the boards known to be the sandbox's."""

    own: tuple[ApiBoard, ...]
    unplaced: tuple[ApiBoard, ...] = ()
    """May be the sandbox's. Nothing may be taken from them."""


@dataclass(frozen=True)
class SignIns:
    """Which environments can be read now."""

    production: bool
    sandbox: bool


class AccountIdentity:
    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace
        self._db = state_db(workspace)

    # -- what Pinterest listed or answered

    def saw_sandbox(self, boards: Mapping[str, str], pins: Iterable[str], *, now: datetime) -> None:
        """A full listing of the sandbox: names by board id, and pin ids. Of several boards with
        one name, copies go on the one they already go on, else the first; and on none that is gone
        or renamed."""
        with self._db.write() as conn:
            _exclude(conn, _found(boards, pins), now)
            kept = {
                name: of
                for name, of in _sandbox_boards(conn).items()
                if same_words(name, boards.get(of, ""))
            }
            for board_id, name in boards.items():
                if not _is_among(name, kept):
                    kept[name] = board_id
            conn.execute("DELETE FROM pinterest_sandbox_boards")
            for name, board_id in kept.items():
                _put_sandbox_board(conn, name, board_id, now)
            conn.executemany(
                "DELETE FROM pinterest_unresolved_boards WHERE id = ?", [(of,) for of in boards]
            )

    def needs_sandbox(self, listed: Sequence[ApiBoard]) -> bool:
        """The list has a board that only a later listing of the sandbox can place."""
        with self._db.read() as conn:
            met = _own(conn).keys() | _excluded(conn, "board")
        return any(board.id not in met and not is_reserved(board.name) for board in listed)

    def saw_account(
        self, listed: Sequence[ApiBoard], *, sandbox_listed_after: bool, now: datetime
    ) -> AccountBoards:
        """A full listing of the account's boards, sorted and recorded. One renamed to a kept name
        isn't the account's own any more."""
        with self._db.write() as conn:
            sandbox, known = _excluded(conn, "board"), _own(conn)
            rest = [b for b in listed if b.id not in sandbox and not is_reserved(b.name)]
            told = {b.id for b in rest} if sandbox_listed_after else known.keys()
            told = told | _vouched_ids(conn, rest)
            boards = AccountBoards(
                own=tuple(board for board in rest if board.id in told),
                unplaced=tuple(board for board in rest if board.id not in told),
            )
            conn.executemany(
                "DELETE FROM pinterest_own_boards WHERE id = ?",
                [(board.id,) for board in listed if is_reserved(board.name)],
            )
            for board in boards.own:
                _put_own(conn, board, now)
            conn.execute("DELETE FROM pinterest_unresolved_boards")
            conn.executemany(
                "INSERT OR REPLACE INTO pinterest_unresolved_boards (id, name, seen_at) "
                "VALUES (?, ?, ?)",
                [(board.id, board.name, now.isoformat()) for board in boards.unplaced],
            )
        return boards

    def keep_boards(self, boards: AccountBoards, *, now: datetime) -> None:
        """Replaces the boards the seller and the agent see with this reading; of two with one
        name, the first. One already held that can't be told apart yet stays as it was, and the
        boards stay due."""
        unplaced = {board.name for board in boards.unplaced}
        with self._db.write() as conn:
            held = _on_record(conn)
            seen = [_seen(held, board, now) for board in boards.own]
            _replace_boards(conn, [*seen, *(board for board in held if board.name in unplaced)])
        inventory_state.boards_read(self._workspace, due=bool(unplaced), now=now)

    def made_board(self, board: ApiBoard, *, now: datetime) -> None:
        """The app made it on the account, or found a pin of its own on it."""
        with self._db.write() as conn:
            _put_own(conn, board, now)
            conn.execute("DELETE FROM pinterest_unresolved_boards WHERE id = ?", (board.id,))
            _put_board(conn, _seen(_on_record(conn), board, now))

    def made_sandbox_board(self, name: str, board_id: str, *, now: datetime) -> None:
        """``name`` is its own there."""
        with self._db.write() as conn:
            _exclude(conn, _found({board_id: name}), now)
            _put_sandbox_board(conn, name, board_id, now)

    def made_in_sandbox(
        self, *, boards: Mapping[str, str] | None = None, pins: Iterable[str] = (), now: datetime
    ) -> None:
        """Ids only, kept even when the sign-in ended before the answer came. ``boards``: names by
        id."""
        with self._db.write() as conn:
            _exclude(conn, _found(boards or {}, pins), now)

    def vouch(self, name: str) -> None:
        """The account's own, known by name before the app read the API."""
        with self._db.write() as conn:
            held = next((b for b in _on_record(conn) if b.name == name), Board(name=name))
            _put_board(conn, held.model_copy(update={"vouched": True}))

    def repair(self) -> bool:
        """Drops boards saved from the sandbox by mistake; whether there were any. The account's
        boards are then read again."""
        with self._db.write() as conn:
            kept = {board.name for board in _on_record(conn)}
            wrong = [(board.name,) for board in _saved(conn) if board.name not in kept]
            conn.executemany("DELETE FROM pinterest_boards WHERE name = ?", wrong)
        if wrong:
            inventory_state.set_boards_due(self._workspace)
        return bool(wrong)

    # -- whose it is

    def offerable(self) -> list[Board]:
        """The boards known to be the account's own, by name: the only ones the seller or the
        agent is offered, and an upload may name as existing."""
        with self._db.read() as conn:
            return _offerable(conn)

    def own_board_names(self) -> dict[str, str]:
        """Names by id."""
        with self._db.read() as conn:
            return _own(conn)

    def own_pins(self, listed: Iterable[ApiPin]) -> list[ApiPin]:
        """``listed`` without the pins known to be the sandbox's. One on a board that isn't in
        :meth:`own_board_names` may still be."""
        with self._db.read() as conn:
            pins, boards = _excluded(conn, "pin"), _excluded(conn, "board")
        return [pin for pin in listed if pin.id not in pins and pin.board_id not in boards]

    def sandbox_pin_ids(self) -> frozenset[str]:
        """Of every pin the sandbox has listed, whoever made it."""
        with self._db.read() as conn:
            return _excluded(conn, "pin")

    def sandbox_only_names(self) -> frozenset[str]:
        """Names that some sandbox board has had and no board on record has."""
        sql = "SELECT name FROM pinterest_excluded WHERE kind = 'board' AND name IS NOT NULL"
        with self._db.read() as conn:
            had = frozenset(name for (name,) in conn.execute(sql))
            return had - {board.name for board in _on_record(conn)}

    def twin(self, board: str) -> str | None:
        """The id of the sandbox board that copies of pins on ``board`` go on. One that an earlier
        version made under the same name isn't used any more."""
        name = sandbox_board_name(board)
        found = self.sandbox_boards().items()
        return next((of for held, of in found if same_words(held, name)), None)

    def sandbox_boards(self) -> dict[str, str]:
        """The boards the sandbox has: Pinterest's ids by their names there. Copies go only on
        those :meth:`twin` finds."""
        with self._db.read() as conn:
            return _sandbox_boards(conn)

    def upload_check(self, sign_ins: SignIns) -> UploadCheck:
        read = inventory_state.read(self._workspace).boards_read_at is not None
        # Unresolved before sandbox: a board placed in between is then in one of them at least.
        with self._db.read() as conn:
            own = frozenset(board.name for board in _offerable(conn))
            return UploadCheck(
                own=own,
                undecided=frozenset(board.name for board in _on_record(conn)) - own,
                unresolved=_unresolved_names(conn),
                sandbox=frozenset(_sandbox_boards(conn)),
                wait=_why_wait(sign_ins, read=read),
            )

    def boards_are_due(self, *, sandbox_readable: bool, now: datetime) -> bool:
        """The account's boards must be read again before anything goes up on them. While the
        sandbox can't be listed another read tells no more than the last, so then once a day
        does."""
        state = inventory_state.read(self._workspace)
        with self._db.read() as conn:
            settled = len(_offerable(conn)) == len(_on_record(conn)) and not _unresolved_names(conn)
        if settled and not state.boards_due:
            return False
        last = state.boards_read_at
        return sandbox_readable or last is None or now >= last + inventory_state.EVERY

    def lasting(self) -> list[Board]:
        """The boards a disconnect keeps, as it leaves them."""
        with self._db.read() as conn:
            return _lasting(conn)

    def fleeting_names(self) -> frozenset[str]:
        """Of the boards on record that a disconnect drops, as they were never told apart."""
        with self._db.read() as conn:
            lasting = {board.name for board in _lasting(conn)}
            return frozenset(board.name for board in _on_record(conn)) - lasting


@dataclass(frozen=True)
class UploadCheck:
    """Which pins may go up on their board, read once for a week's pins. A CSV has only the board's
    name, so a name that holds a pin is compared but for case and spacing, and one that lets it up
    exactly: a pin held too long costs the seller a look, and one let up wrongly goes on a test
    board."""

    own: frozenset[str]
    undecided: frozenset[str]
    """On record, and not known to be the account's own."""
    unresolved: frozenset[str]
    """Unfamiliar boards in the account's list that may be the sandbox's."""
    sandbox: frozenset[str]
    wait: str
    """What to say of a board that can't be told yet."""

    def why_held(self, pin: Pin) -> str | None:
        """Why the pin may not go up on its board yet, and what the seller can do about it, or
        ``None`` when it may."""
        name = pin.board
        if is_reserved(name):
            words = KEPT_NAME
        elif _is_among(name, self.sandbox):
            words = _TWO_OF_A_NAME
        elif _is_among(name, self.unresolved):  # whatever else has it
            words = self.wait
        elif name in self.own or (pin.new_board and not _is_among(name, self.undecided)):
            return None
        else:
            words = self.wait
        return words.format(name=name)


def _why_wait(sign_ins: SignIns, *, read: bool) -> str:
    if not sign_ins.production:
        return _NOT_READ
    return _READING_BOARDS if not read or sign_ins.sandbox else NOT_TOLD_APART


def is_reserved(name: str) -> bool:
    """The name is kept for the sandbox's boards."""
    return is_sandbox_name(name)


def exclude_in(conn: sqlite3.Connection, *, pins: Iterable[str], now: datetime) -> None:
    """Sandbox ``pins``, which no reader of the account's own lists may take for its own."""
    _exclude(conn, _found({}, pins), now)


def forget_in(conn: sqlite3.Connection) -> None:
    """What a disconnect drops: each board's id, and the boards never told apart. The sandbox's
    ids stay because its pins and boards do: the account's own list has them after the next
    sign-in, and only these ids tell them apart."""
    _replace_boards(conn, _lasting(conn))
    conn.execute("DELETE FROM pinterest_own_boards")
    conn.execute("DELETE FROM pinterest_unresolved_boards")


# ---------------------------------------------------------------------------
# The tables


def _is_among(name: str, names: Iterable[str]) -> bool:
    return any(same_words(name, other) for other in names)


def _found(boards: Mapping[str, str], pins: Iterable[str] = ()) -> list[_Found]:
    """``boards``: names by id."""
    found: list[_Found] = [("board", of, name) for of, name in boards.items()]
    return [*found, *(("pin", pin_id, None) for pin_id in pins)]


def _exclude(conn: sqlite3.Connection, found: Iterable[_Found], now: datetime) -> None:
    conn.executemany(
        "INSERT INTO pinterest_excluded (kind, id, name, seen_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(kind, id) DO UPDATE SET name = COALESCE(excluded.name, name)",
        [(kind, of, name, now.isoformat()) for kind, of, name in found],
    )


def _excluded(conn: sqlite3.Connection, kind: Literal["board", "pin"]) -> frozenset[str]:
    rows = conn.execute("SELECT id FROM pinterest_excluded WHERE kind = ?", (kind,))
    return frozenset(of for (of,) in rows)


def _own(conn: sqlite3.Connection) -> dict[str, str]:
    """The names, by id, of the boards known to be the account's own."""
    sandbox = _excluded(conn, "board")
    rows = conn.execute("SELECT id, name FROM pinterest_own_boards")
    return {of: name for of, name in rows if of not in sandbox and not is_reserved(name)}


def _put_own(conn: sqlite3.Connection, board: ApiBoard, now: datetime) -> None:
    conn.execute(
        "INSERT INTO pinterest_own_boards (id, name, seen_at) VALUES (?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET name = excluded.name",
        (board.id, board.name, now.isoformat()),
    )


def _saved(conn: sqlite3.Connection) -> list[Board]:
    rows = conn.execute("SELECT payload_json FROM pinterest_boards ORDER BY name")
    return [Board.model_validate_json(payload) for (payload,) in rows]


def _on_record(conn: sqlite3.Connection) -> list[Board]:
    """Those not told from the sandbox's yet too, but none saved under a sandbox board's id or a
    name kept for the sandbox."""
    sandbox = _excluded(conn, "board")
    return [b for b in _saved(conn) if b.id not in sandbox and not is_reserved(b.name)]


def _offerable(conn: sqlite3.Connection) -> list[Board]:
    own = _own(conn)
    return [board for board in _on_record(conn) if board.id in own]


def _lasting(conn: sqlite3.Connection) -> list[Board]:
    """Those whose name is known to be the account's. Only its id could tell any other from the
    sandbox's, and a disconnect drops that."""
    own = _own(conn)
    return [
        board.model_copy(update={"id": None, "vouched": True})
        for board in _on_record(conn)
        if board.vouched or board.id in own
    ]


def _vouched_ids(conn: sqlite3.Connection, listed: Sequence[ApiBoard]) -> set[str]:
    """The ids the account's list has under a vouched name. A name listed twice, or that a sandbox
    board has too, doesn't tell which is the account's."""
    sandbox = _sandbox_boards(conn)
    found = set()
    for name in (board.name for board in _on_record(conn) if board.vouched):
        alike = [board.id for board in listed if same_words(board.name, name)]
        if len(alike) == 1 and not _is_among(name, sandbox):
            found.add(alike[0])
    return found


def _seen(known: Sequence[Board], board: ApiBoard, now: datetime) -> Board:
    held = next((each for each in known if each.name == board.name), Board(name=board.name))
    return held.model_copy(update={"id": board.id, "seen_at": now})


def _put_board(conn: sqlite3.Connection, board: Board) -> None:
    conn.execute(
        "INSERT INTO pinterest_boards (name, payload_json) VALUES (?, ?) "
        "ON CONFLICT(name) DO UPDATE SET payload_json = excluded.payload_json",
        (board.name, board.model_dump_json()),
    )


def _replace_boards(conn: sqlite3.Connection, boards: Iterable[Board]) -> None:
    conn.execute("DELETE FROM pinterest_boards")
    conn.executemany(
        "INSERT INTO pinterest_boards (name, payload_json) VALUES (?, ?) "
        "ON CONFLICT(name) DO NOTHING",
        [(board.name, board.model_dump_json()) for board in boards],
    )


def _sandbox_boards(conn: sqlite3.Connection) -> dict[str, str]:
    return dict(conn.execute("SELECT name, board_id FROM pinterest_sandbox_boards").fetchall())


def _put_sandbox_board(conn: sqlite3.Connection, name: str, board_id: str, now: datetime) -> None:
    conn.execute(
        "INSERT INTO pinterest_sandbox_boards (name, board_id, created_at) VALUES (?, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET board_id = excluded.board_id",
        (name, board_id, now.isoformat()),
    )


def _unresolved_names(conn: sqlite3.Connection) -> frozenset[str]:
    return frozenset(n for (n,) in conn.execute("SELECT name FROM pinterest_unresolved_boards"))
