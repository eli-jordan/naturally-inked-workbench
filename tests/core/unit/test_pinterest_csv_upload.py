"""``core/pinterest/csv_upload.py``: the states of a CSV upload, with what each event makes of its
pins and of its week's post turn (pinterest-architecture technical design, *The state machine*)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

import pytest

from etsy_listings.core.application.pinterest.locks import lock_reason
from etsy_listings.core.clients.pinterest import Environment
from etsy_listings.core.pinterest.csv_upload import (
    NOT_TAKEN,
    CsvUploads,
    Upload,
    UploadOverError,
    UploadRefusal,
)
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.lifecycle import UNANSWERED, UPLOADING
from etsy_listings.core.pinterest.model import Pin, PinWeek, Turn
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest import PREPARE, WEEK, make_pin, pin_id

HOUR = timedelta(hours=1)
DUE = PREPARE + HOUR
"""When the first upload's turn runs out of time."""


class Uploads:
    """A week's uploads A of pins 1 and 2, B of pin 3 and C of pin 4, each sent as its test asks."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.store = PinterestStore(workspace)
        self.csv = CsvUploads(workspace)
        self.store.put_week(PinWeek(id=WEEK, status="ready", created_at=PREPARE))
        for n in range(1, 5):
            self.store.put_pin(make_pin(n, status="approved", error="Refused before"))

    def send(self, upload_id: str, *numbers: int, at: datetime = PREPARE) -> bool:
        pins = [self.pin(n) for n in numbers]
        upload = Upload(
            id=upload_id,
            week_id=WEEK,
            csv=f"{upload_id}.csv",
            sent_at=at,
            pin_ids=tuple(pin.id for pin in pins),
        )
        return self.csv.send_locked(self.week, upload, pins, deadline=at + HOUR)

    def unanswered(self) -> None:
        """A is, and no turn is under way."""
        assert self.send("a", 1, 2)
        assert self.csv.timed_out_locked(WEEK, now=DUE) is not None

    @property
    def week(self) -> PinWeek:
        week = self.store.week(WEEK)
        assert week is not None
        return week

    def pin(self, n: int) -> Pin:
        pin = self.store.pin(pin_id(n))
        assert pin is not None
        return pin

    def locked(self, *numbers: int) -> list[str | None]:
        return [lock_reason(self.workspace, pin_id(n)) for n in numbers]

    def shown(self, *numbers: int) -> list[tuple[str, str | None]]:
        return [(pin.status, pin.error) for pin in map(self.pin, numbers)]


@pytest.fixture
def uploads(ws: Workspace) -> Uploads:
    return Uploads(ws)


FREE = ("approved", "Refused before")
SCHEDULED = ("scheduled", None)


# Each row of the state table


def test_sending_takes_the_pins_and_the_week_s_turn(uploads: Uploads) -> None:
    assert uploads.send("a", 1, 2)

    assert uploads.csv.state("a") == "sending"
    assert uploads.week.turn == Turn(kind="post", sent_at=PREPARE, deadline=DUE, upload="a")
    sending = uploads.csv.sending(WEEK)
    assert sending is not None
    assert sending.pin_ids == (pin_id(1), pin_id(2))
    assert (uploads.locked(1, 3), uploads.csv.waiting(WEEK)) == ([UPLOADING, None], ())


def test_sending_does_nothing_when_another_poster_has_a_pin(uploads: Uploads) -> None:
    ledger = PostingLedger(uploads.workspace)
    ledger.attempt("post_now", Environment.PRODUCTION, uploads.pin(2), now=PREPARE)

    assert not uploads.send("a", 1, 2)

    assert (uploads.csv.state("a"), uploads.week.turn, uploads.locked(1)) == (None, None, [None])


def test_an_answer_schedules_its_pins_and_frees_the_rest_with_the_reason(uploads: Uploads) -> None:
    uploads.send("a", 1, 2)

    ended = uploads.csv.answered_locked("a", [pin_id(1)], now=DUE)

    assert (uploads.csv.state("a"), uploads.week.turn) == ("uploaded", None)
    assert uploads.shown(1, 2) == [SCHEDULED, ("approved", NOT_TAKEN)]
    assert uploads.locked(1, 2) == [None, None]
    assert ended.scheduled == (uploads.pin(1),)
    # As it was, so that the caller can tell whether it had been refused before.
    assert [(pin.id, pin.error) for pin in ended.left_out] == [(pin_id(2), "Refused before")]
    assert uploads.csv.last_uploaded_at(WEEK) == DUE


def test_a_failure_forgets_the_upload_and_the_week_needs_the_seller(uploads: Uploads) -> None:
    uploads.send("a", 1, 2)

    uploads.csv.failed_locked("a", "Chrome is signed out", now=DUE)

    assert (uploads.csv.state("a"), uploads.week.turn) == (None, None)
    assert uploads.week.needs_you is not None
    assert (uploads.week.needs_you.reason, uploads.week.needs_you.at) == (
        "Chrome is signed out",
        DUE,
    )
    assert (uploads.shown(1, 2), uploads.locked(1, 2)) == ([FREE, FREE], [None, None])


def test_time_running_out_leaves_the_pins_locked_and_ends_the_turn(uploads: Uploads) -> None:
    uploads.send("a", 1, 2)
    assert uploads.csv.timed_out_locked(WEEK, now=DUE - timedelta(seconds=1)) is None
    assert uploads.csv.state("a") == "sending"

    late = uploads.csv.timed_out_locked(WEEK, now=DUE)

    assert late is not None
    assert (late.id, uploads.csv.state("a"), uploads.week.turn) == ("a", "unanswered", None)
    assert (uploads.shown(1, 2), uploads.locked(1, 2)) == ([FREE, FREE], [UNANSWERED] * 2)
    [waiting] = uploads.csv.waiting(WEEK)
    assert [pin.id for pin in waiting.pins] == [pin_id(1), pin_id(2)]
    assert uploads.csv.last_unanswered_at(WEEK) == DUE


def test_a_late_answer_leaves_a_later_turn_alone(uploads: Uploads) -> None:
    uploads.unanswered()
    uploads.send("b", 3, at=DUE)
    turn = uploads.week.turn

    uploads.csv.answered_locked("a", [pin_id(1)], now=DUE + HOUR)

    assert (uploads.csv.state("a"), uploads.csv.state("b")) == ("uploaded", "sending")
    assert uploads.shown(1, 2, 3) == [SCHEDULED, ("approved", NOT_TAKEN), FREE]
    assert (uploads.week.turn, uploads.locked(3)) == (turn, [UPLOADING])
    assert uploads.csv.last_unanswered_at(WEEK) is None


@pytest.mark.parametrize("another_runs", [False, True])
def test_a_late_failure_needs_the_seller_unless_another_turn_runs(
    uploads: Uploads, *, another_runs: bool
) -> None:
    uploads.unanswered()
    if another_runs:
        uploads.send("b", 3, at=DUE)
    turn = uploads.week.turn

    uploads.csv.failed_locked("a", "Chrome is signed out", now=DUE)

    assert (uploads.csv.state("a"), uploads.locked(1, 2)) == (None, [None, None])
    assert (uploads.week.turn, uploads.week.needs_you is None) == (turn, another_runs)


def test_the_seller_says_the_pins_are_there(uploads: Uploads) -> None:
    uploads.unanswered()

    ended = uploads.csv.seller_says_locked("a", [pin_id(1), pin_id(2)], uploaded=True, now=DUE)

    assert (uploads.csv.state("a"), uploads.csv.waiting(WEEK)) == ("uploaded", ())
    assert (uploads.shown(1, 2), uploads.locked(1, 2)) == ([SCHEDULED] * 2, [None, None])
    assert ended.scheduled == (uploads.pin(1), uploads.pin(2))


def test_the_seller_says_none_is_there(uploads: Uploads) -> None:
    uploads.unanswered()

    uploads.csv.seller_says_locked("a", [pin_id(1), pin_id(2)], uploaded=False, now=DUE)

    assert (uploads.csv.state("a"), uploads.week.needs_you) == (None, None)
    assert (uploads.shown(1, 2), uploads.locked(1, 2)) == ([FREE, FREE], [None, None])


def test_each_pin_of_an_unanswered_upload_is_scheduled_at_its_slot(uploads: Uploads) -> None:
    uploads.unanswered()
    first = uploads.pin(1).slot_at
    assert first is not None
    assert uploads.csv.slots_passed_locked(WEEK, now=first - HOUR) == ()

    assert uploads.csv.slots_passed_locked(WEEK, now=first) == (uploads.pin(1),)

    assert (uploads.csv.state("a"), uploads.shown(1, 2)) == ("unanswered", [SCHEDULED, FREE])
    [waiting] = uploads.csv.waiting(WEEK)
    assert [pin.id for pin in waiting.pins] == [pin_id(2)]
    # The agent's word is still taken for the rest.
    ended = uploads.csv.answered_locked("a", [pin_id(1), pin_id(2)], now=first)
    assert [pin.id for pin in ended.scheduled] == [pin_id(2)]


# What each state refuses


def _uploaded(uploads: Uploads) -> None:
    uploads.send("a", 1, 2)
    uploads.csv.answered_locked("a", [pin_id(1), pin_id(2)], now=DUE)


def _sending(uploads: Uploads) -> None:
    uploads.send("a", 1, 2)


def _nothing(uploads: Uploads) -> None:
    pass


def _answered(uploads: Uploads) -> None:
    uploads.csv.answered_locked("a", [pin_id(1)], now=DUE)


def _failed(uploads: Uploads) -> None:
    uploads.csv.failed_locked("a", "Chrome is signed out", now=DUE)


def _seller_says(uploads: Uploads) -> None:
    uploads.csv.seller_says_locked("a", [pin_id(1)], uploaded=True, now=DUE)


@pytest.mark.parametrize(
    ("state", "event"),
    [
        (_nothing, _answered),
        (_nothing, _failed),
        (_nothing, _seller_says),
        (_sending, _seller_says),
        (_uploaded, _answered),
        (_uploaded, _failed),
        (_uploaded, _seller_says),
    ],
)
def test_an_event_the_state_refuses_changes_nothing(
    uploads: Uploads, state: Callable[[Uploads], None], event: Callable[[Uploads], None]
) -> None:
    state(uploads)
    before = (uploads.csv.state("a"), uploads.week, uploads.shown(1, 2), uploads.locked(1, 2))

    with pytest.raises(UploadOverError):
        event(uploads)

    after = (uploads.csv.state("a"), uploads.week, uploads.shown(1, 2), uploads.locked(1, 2))
    assert after == before


def test_time_running_out_is_only_for_the_upload_under_way(uploads: Uploads) -> None:
    _uploaded(uploads)
    assert uploads.csv.timed_out_locked(WEEK, now=DUE + HOUR) is None
    build = Turn(kind="build", sent_at=PREPARE, deadline=DUE)
    uploads.store.put_week(uploads.week.model_copy(update={"turn": build}))

    assert uploads.csv.timed_out_locked(WEEK, now=DUE + HOUR) is None

    assert (uploads.csv.state("a"), uploads.week.turn) == ("uploaded", build)


def test_a_slot_passing_leaves_the_upload_under_way_alone(uploads: Uploads) -> None:
    _sending(uploads)

    assert uploads.csv.slots_passed_locked(WEEK, now=PREPARE + timedelta(days=30)) == ()

    assert (uploads.csv.state("a"), uploads.locked(1)) == ("sending", [UPLOADING])


# Which upload a callback is about


def test_the_turn_names_the_upload_under_way_whatever_becomes_of_the_others(
    uploads: Uploads,
) -> None:
    uploads.unanswered()
    uploads.send("b", 3, at=DUE)

    uploads.csv.seller_says_locked("a", [pin_id(1), pin_id(2)], uploaded=True, now=DUE)

    sending = uploads.csv.sending(WEEK)
    assert sending is not None
    assert sending.id == "b"


def test_a_callback_names_an_open_upload_of_its_week(uploads: Uploads) -> None:
    uploads.unanswered()
    uploads.send("b", 3, at=DUE)
    uploads.csv.answered_locked("b", [pin_id(3)], now=DUE)
    uploads.send("c", 4, at=DUE)

    found = uploads.csv.named(WEEK, "a")

    assert isinstance(found, Upload)
    assert found.id == "a"
    assert uploads.csv.named(WEEK, "b") == UploadRefusal(
        "b isn't waiting to hear how it went: the week's open uploads are a, c"
    )
    assert uploads.csv.named(WEEK, None) == UploadRefusal(
        "give --upload, from the turn's brief: the week's open uploads are a, c"
    )
    assert uploads.csv.named(WEEK + timedelta(days=7), "a") == UploadRefusal(
        "no upload is waiting: the app sends a post turn first"
    )
