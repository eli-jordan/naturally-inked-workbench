"""``core/pinterest/ledger.py``: which attempt has a pin, and what its end writes (ADR-0083)."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

import pytest

from etsy_listings.core.clients.pinterest import Environment
from etsy_listings.core.pinterest.forgetting import forget_pinterest
from etsy_listings.core.pinterest.ledger import ClaimedError, PostingLedger, save_outcome
from etsy_listings.core.pinterest.model import Pin, PinWeek
from etsy_listings.core.pinterest.store import PinterestStore, write_week
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest import PREPARE, WEEK, make_pin

LIVE = Environment.PRODUCTION


def _never(_conn: sqlite3.Connection) -> None:
    raise AssertionError("nothing is written")


def test_only_the_attempt_itself_ends_it(ws: Workspace) -> None:
    ledger = PostingLedger(ws)
    first = ledger.attempt("post_now", LIVE, make_pin(1), now=PREPARE)
    with pytest.raises(ClaimedError):
        ledger.attempt("post_now", LIVE, make_pin(1), now=PREPARE)
    assert ledger.release(first)
    second = ledger.attempt("post_now", LIVE, make_pin(1), now=PREPARE)

    assert not ledger.release(first)
    assert not ledger.finish(first, _never)
    ledger.finish_together("an upload", [first.pin.id], lambda _conn: None)
    ledger.unanswered(first, "timed out")

    assert ledger.on(LIVE, first.pin.id) == second


def test_an_outcome_keeps_what_changed_on_the_pin_meanwhile(ws: Workspace) -> None:
    store, ledger = PinterestStore(ws), PostingLedger(ws)
    store.put_week(PinWeek(id=WEEK, status="running", created_at=PREPARE))
    sent = make_pin(1, title="As sent", status="approved", pinterest_id="101", new_board=True)
    store.put_pin(sent)
    attempt = ledger.attempt("post_now", LIVE, sent, now=PREPARE)
    forget_pinterest(ws)
    dropped = store.pin(sent.id)
    assert dropped is not None
    assert dropped.pinterest_id is None
    store.put_pin(dropped.model_copy(update={"title": "Changed", "new_board": False}))

    def posted(pin: Pin) -> Pin:
        return pin.model_copy(update={"status": "posted"})

    assert ledger.finish(attempt, lambda conn: save_outcome(conn, attempt, posted))

    saved = store.pin(sent.id)
    assert saved is not None
    assert (saved.status, saved.title) == ("posted", "As sent")
    assert (saved.pinterest_id, saved.new_board) == (None, False)


def test_a_finish_writes_nothing_when_the_attempt_has_ended(ws: Workspace) -> None:
    ledger = PostingLedger(ws)
    attempt = ledger.attempt("shadow", Environment.SANDBOX, make_pin(1), now=PREPARE)
    assert ledger.finish(attempt, lambda _conn: None)

    assert not ledger.finish(attempt, _never)


def test_an_attempt_goes_on_when_its_outcome_can_t_be_saved(ws: Workspace) -> None:
    ledger = PostingLedger(ws)
    attempt = ledger.attempt("post_now", LIVE, make_pin(1), now=PREPARE)

    with pytest.raises(AssertionError):
        ledger.finish(attempt, _never)

    assert ledger.on(LIVE, attempt.pin.id) == attempt


def test_a_group_takes_every_pin_or_none(ws: Workspace) -> None:
    store, ledger = PinterestStore(ws), PostingLedger(ws)
    week = PinWeek(id=WEEK, status="running", created_at=PREPARE)
    pins = [make_pin(n) for n in (1, 2, 3)]
    other = ledger.attempt("post_now", LIVE, pins[1], now=PREPARE)

    def take() -> bool:
        return ledger.attempt_together(
            "u1", pins, now=PREPARE, also=lambda conn: write_week(conn, week)
        )

    assert not take()
    assert (ledger.open(LIVE), store.week(WEEK)) == ([other], None)

    ledger.release(other)
    assert take()
    assert [attempt.pin for attempt in ledger.open(LIVE, "csv")] == pins
    assert store.week(WEEK) == week


def test_a_group_ends_only_the_pins_named(ws: Workspace) -> None:
    ledger = PostingLedger(ws)
    pins = [make_pin(n) for n in (1, 2)]
    later = PREPARE + timedelta(hours=1)
    ledger.attempt_together("u1", pins, now=PREPARE, also=lambda _conn: None)
    ledger.finish_together("u1", [pins[0].id], lambda _conn: None)
    ledger.attempt_together("u2", pins[:1], now=later, also=lambda _conn: None)

    ledger.finish_together("u1", [pin.id for pin in pins], lambda _conn: None)

    assert [(each.pin.id, each.upload) for each in ledger.open(LIVE)] == [(pins[0].id, "u2")]
