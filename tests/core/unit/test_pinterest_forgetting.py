"""``core/pinterest/forgetting.py``: a disconnect clears four modules' tables or none of them."""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from etsy_listings.core.clients.pinterest import ApiBoard, Environment
from etsy_listings.core.pinterest import ledger
from etsy_listings.core.pinterest.forgetting import forget_pinterest
from etsy_listings.core.pinterest.identity import AccountIdentity
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.model import PinWeek, ShadowCopy
from etsy_listings.core.pinterest.shadow_copies import ShadowCopies
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest import PREPARE, WEEK, evening, make_pin, sandbox_test

CLEARED = {
    "pinterest_pins",
    "pinterest_sandbox",
    "pinterest_shadow",
    "pinterest_boards",
    "pinterest_own_boards",
    "pinterest_unresolved_boards",
    "pinterest_claims",
}
KEPT = {"pinterest_weeks", "pinterest_excluded", "pinterest_sandbox_boards"}


def _fill(workspace: Workspace) -> None:
    store, identity, posting = (
        PinterestStore(workspace),
        AccountIdentity(workspace),
        PostingLedger(workspace),
    )
    store.put_week(PinWeek(id=WEEK, status="running", created_at=PREPARE))
    pin = make_pin(1, status="posted", pinterest_id="101", url="https://p/101")
    store.put_pin(pin)
    store.put_sandbox_test(sandbox_test(1, sandbox_pin_id="901"))
    copy = ShadowCopy(pin=pin, slot_at=evening(WEEK), missed="Pinterest is down")
    ShadowCopies(workspace).put(copy)
    listed = [ApiBoard(id="b-1", name="Hiking Shirts"), ApiBoard(id="b-2", name="Trail Shirts")]
    identity.made_board(listed[0], now=PREPARE)
    identity.saw_account(listed, sandbox_listed_after=False, now=PREPARE)
    identity.made_sandbox_board("Sandbox · Hiking Shirts", "sb-1", now=PREPARE)
    for environment in Environment:
        posting.attempt("post_now", environment, pin, now=PREPARE)


def _tables(workspace: Workspace) -> dict[str, list[Any]]:
    db = state_db(workspace)
    return {table: db.rows(f"SELECT * FROM {table}") for table in CLEARED | KEPT}


def test_a_disconnect_drops_everything_or_nothing(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fill(ws)
    before = _tables(ws)

    def stop(_conn: sqlite3.Connection) -> None:
        raise RuntimeError("stopped half way")

    with monkeypatch.context() as patched:
        patched.setattr(ledger, "forget_in", stop)
        with pytest.raises(RuntimeError, match="half way"):
            forget_pinterest(ws)
    assert _tables(ws) == before

    forget_pinterest(ws)
    after = _tables(ws)
    assert {table for table in after if after[table] != before[table]} == CLEARED
