"""The copies shadow posting owes and has made (ADR-0082), the rows of ``pinterest_shadow``."""

from __future__ import annotations

import sqlite3

from etsy_listings.core.pinterest.model import ShadowCopy
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace


class ShadowCopies:
    def __init__(self, workspace: Workspace) -> None:
        self._db = state_db(workspace)

    def put(self, copy: ShadowCopy) -> None:
        self._db.execute(
            "INSERT INTO pinterest_shadow (pin_id, slot_at, state, payload_json) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(pin_id) DO UPDATE SET slot_at = excluded.slot_at, "
            "state = excluded.state, payload_json = excluded.payload_json",
            (copy.pin.id, copy.slot_at.isoformat(), copy.state, copy.model_dump_json()),
        )

    def cancel(self, pin_id: str) -> None:
        self._db.execute("DELETE FROM pinterest_shadow WHERE pin_id = ?", (pin_id,))

    def all(self) -> list[ShadowCopy]:
        """Every copy owed or done, the earliest slot first."""
        found = self._db.records(ShadowCopy, "SELECT payload_json FROM pinterest_shadow")
        return sorted(found, key=lambda copy: (copy.slot_at, copy.pin.id))


def forget_in(conn: sqlite3.Connection) -> None:
    """The copies still owed stay after a disconnect, without what Pinterest said of them."""
    conn.execute(
        "UPDATE pinterest_shadow SET payload_json = "
        "json_set(payload_json, '$.missed', 'Pinterest was disconnected') "
        "WHERE json_extract(payload_json, '$.missed') IS NOT NULL"
    )
