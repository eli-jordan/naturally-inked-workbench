"""Who is posting each pin, and the copies shadow posting owes, in ``state.db`` (ADR-0082).

Pinterest's Create Pin has no idempotency key, so a create whose answer never came may have made
the pin. The claim is on record before the request leaves and until the app knows how it went."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Final, Literal

from etsy_listings.core.clients.pinterest import Environment
from etsy_listings.core.pinterest.model import (
    Candidate,
    Pin,
    PinModel,
    PinWeek,
    SandboxTest,
    ShadowCopy,
    Upload,
)
from etsy_listings.core.pinterest.store import write_sandbox_test
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

ClaimKind = Literal["shadow", "post_now", "csv"]

LOST_TRACK: Final = (
    "Pinterest was disconnected before the app knew whether this was posted. Look on Pinterest"
)


class Claim(PinModel):
    """The one poster a pin has in an environment, until its outcome is known."""

    environment: Environment
    kind: ClaimKind
    pin: Pin
    """Exactly what is being posted."""
    claimed_at: datetime
    sent_at: datetime | None = None
    """When a create left for Pinterest; none has while it is unset."""
    board_id: str | None = None
    """The pin's board, once there is one: a create sent without it was the board's."""
    unanswered: str | None = None
    """Why nobody knows yet whether it was posted."""
    upload: str | None = None
    """The :attr:`Upload.id` of the CSV it is in."""
    before: tuple[str, ...] = ()
    """The pins like it that Pinterest listed just before the create, by Pinterest's id: none of
    them is what it made."""
    absent_at: datetime | None = None
    """When a listing of the sandbox first didn't have it."""
    review: str | None = None
    """Why only the seller can tell whether a real pin was posted. It isn't looked for again."""
    candidates: tuple[Candidate, ...] = ()
    """The pins it could be, when that is because there are several."""
    forgotten: bool = False
    """Its sign-in was given up: of a copy it made, only the id is kept."""


class _TakenError(Exception):
    """Rolls the transaction back."""


class PostingLedger:
    def __init__(self, workspace: Workspace) -> None:
        self._db = state_db(workspace)

    # -- claims

    def claim(self, claim: Claim) -> bool:
        """Takes the pin for one poster; false, changing nothing, while another has it."""
        with self._db.write() as conn:
            return _claim(conn, claim)

    def update(self, claim: Claim) -> None:
        self._db.execute(
            "UPDATE pinterest_claims SET payload_json = ? WHERE environment = ? AND pin_id = ?",
            (claim.model_dump_json(), claim.environment, claim.pin.id),
        )

    def release(self, claim: Claim) -> None:
        with self._db.write() as conn:
            _release(conn, claim.environment, [claim.pin.id])

    def claim_on(self, environment: Environment, pin_id: str) -> Claim | None:
        sql = "SELECT payload_json FROM pinterest_claims WHERE environment = ? AND pin_id = ?"
        return self._db.record(Claim, sql, environment, pin_id)

    def claims(self, environment: Environment) -> list[Claim]:
        """The oldest first."""
        sql = "SELECT payload_json FROM pinterest_claims WHERE environment = ? ORDER BY rowid"
        return self._db.records(Claim, sql, environment)

    # -- a CSV upload: its week and its pins' claims change together or not at all

    def begin_upload(self, week: PinWeek, claims: Sequence[Claim]) -> bool:
        """Saves the week with its upload and claims every pin in it; false, changing nothing,
        when another poster has one of them."""
        try:
            with self._db.write() as conn:
                for claim in claims:
                    _claim_or_undo(conn, claim)
                _put_week(conn, week)
        except _TakenError:
            return False
        return True

    def end_upload(
        self, week: PinWeek, pins: Iterable[Pin] = (), *, released: Upload | None
    ) -> None:
        """Saves the week and ``pins`` as they are now, and gives up the claims of the
        ``released`` upload, and of no other."""
        with self._db.write() as conn:
            _put_week(conn, week)
            for pin in pins:
                _put_pin(conn, pin)
            if released is not None:
                conn.executemany(
                    "DELETE FROM pinterest_claims WHERE environment = ? AND pin_id = ? "
                    "AND json_extract(payload_json, '$.upload') IS ?",
                    [(Environment.PRODUCTION, of, released.id) for of in released.pin_ids],
                )

    def finish_post(self, claim: Claim, pin: Pin) -> None:
        """The claimed pin, posted."""
        with self._db.write() as conn:
            _put_pin(conn, pin)
            _release(conn, claim.environment, [claim.pin.id])

    # -- sandbox copies

    def finish_copy(self, claim: Claim, test: SandboxTest) -> None:
        with self._db.write() as conn:
            write_sandbox_test(conn, test, forgotten=claim.forgotten)
            _release(conn, claim.environment, [claim.pin.id])

    def put_copy(self, copy: ShadowCopy) -> None:
        self._db.execute(
            "INSERT INTO pinterest_shadow (pin_id, slot_at, state, payload_json) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(pin_id) DO UPDATE SET slot_at = excluded.slot_at, "
            "state = excluded.state, payload_json = excluded.payload_json",
            (copy.pin.id, copy.slot_at.isoformat(), copy.state, copy.model_dump_json()),
        )

    def cancel_copy(self, pin_id: str) -> None:
        self._db.execute("DELETE FROM pinterest_shadow WHERE pin_id = ?", (pin_id,))

    def copies(self) -> list[ShadowCopy]:
        """Every copy owed or done, the earliest slot first."""
        found = self._db.records(ShadowCopy, "SELECT payload_json FROM pinterest_shadow")
        return sorted(found, key=lambda copy: (copy.slot_at, copy.pin.id))


def forget_in(conn: sqlite3.Connection) -> None:
    """The creates whose outcome isn't known when a disconnect gives up their sign-in: of a copy
    only its id is kept once it is found, and a real pin is the seller's to look for."""
    conn.execute(
        "UPDATE pinterest_claims SET payload_json = "
        "json_set(payload_json, '$.forgotten', json('true')) WHERE environment = 'sandbox'"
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


def _claim(conn: sqlite3.Connection, claim: Claim) -> bool:
    values = (claim.environment, claim.pin.id, claim.model_dump_json())
    sql = (
        "INSERT INTO pinterest_claims (environment, pin_id, payload_json) VALUES (?, ?, ?) "
        "ON CONFLICT(environment, pin_id) DO NOTHING"
    )
    return conn.execute(sql, values).rowcount == 1


def _claim_or_undo(conn: sqlite3.Connection, claim: Claim) -> None:
    if not _claim(conn, claim):
        raise _TakenError


def _release(conn: sqlite3.Connection, environment: Environment, pins: Iterable[str]) -> None:
    conn.executemany(
        "DELETE FROM pinterest_claims WHERE environment = ? AND pin_id = ?",
        [(environment, pin_id) for pin_id in pins],
    )


def _put_week(conn: sqlite3.Connection, week: PinWeek) -> None:
    conn.execute(
        "UPDATE pinterest_weeks SET status = ?, thread_id = ?, payload_json = ? WHERE id = ?",
        (week.status, week.thread_id, week.model_dump_json(), week.id.isoformat()),
    )


def _put_pin(conn: sqlite3.Connection, pin: Pin) -> None:
    slot = None if pin.slot_at is None else pin.slot_at.isoformat()
    conn.execute(
        "UPDATE pinterest_pins SET slot_at = ?, listing_name = ?, status = ?, payload_json = ? "
        "WHERE id = ?",
        (slot, pin.listing_name, pin.status, pin.model_dump_json(), pin.id),
    )
