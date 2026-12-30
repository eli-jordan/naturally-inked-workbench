"""``core/pinterest/lifecycle.py``: the moves a pin can make, and the one word for where it is
(pinterest-architecture technical design, *PR 4: the pin lifecycle*)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, get_args

import pytest

from etsy_listings.core.clients.pinterest import ApiPin
from etsy_listings.core.pinterest import lifecycle
from etsy_listings.core.pinterest.lifecycle import (
    UNANSWERED,
    UPLOADING,
    IllegalPinMoveError,
    Look,
    PinState,
    Shown,
)
from etsy_listings.core.pinterest.model import Candidate, Dispatch, Pin, PinStatus

from tests.support.pinterest import WEEK, evening, make_pin

SLOT = evening(WEEK)
NOW = SLOT + timedelta(hours=2)
MINUTE = timedelta(minutes=1)
MADE = ApiPin(id="101", board_id="b-1")
SENT = Dispatch(sent_at=NOW, board_id="b-1", before=("99",))
ASKED = SENT.model_copy(update={"candidates": (Candidate(id="101"), Candidate(id="102"))})
REFUSED = "Pinterest couldn't fetch the image"
NOT_THERE = "Didn't post: not on Pinterest 2 hours after its time"

type Move = Callable[[Pin], Pin]

MOVES: dict[str, tuple[Move, dict[PinStatus, PinStatus]]] = {
    "approved": (lambda pin: lifecycle.approved(pin, now=NOW), {"pending": "approved"}),
    "skipped": (lifecycle.skipped, {"pending": "skipped"}),
    "back_to_review": (
        lifecycle.back_to_review,
        {"approved": "pending", "skipped": "pending"},
    ),
    "removed": (lifecycle.removed, {"pending": "removed", "approved": "removed"}),
    "missed": (
        lambda pin: lifecycle.missed(pin, "too late"),
        {"pending": "dropped", "approved": "dropped"},
    ),
    "scheduled": (
        lifecycle.scheduled,
        {"approved": "scheduled", "uploading": "scheduled"},
    ),
    "refused": (lambda pin: lifecycle.refused(pin, REFUSED), {"approved": "approved"}),
    "retried": (lifecycle.retried, {"approved": "approved"}),
    "posted_now": (
        lambda pin: lifecycle.posted_now(pin, MADE, at=NOW),
        {"approved": "posted"},
    ),
    "said_posted": (lambda pin: lifecycle.said_posted(pin, SENT), {"approved": "posted"}),
    "several": (
        lambda pin: lifecycle.several(pin, ASKED.candidates),
        {"scheduled": "scheduled", "posted": "posted"},
    ),
    "chosen": (
        lambda pin: lifecycle.chosen(pin, "102"),
        {"scheduled": "scheduled", "posted": "posted"},
    ),
    "found": (
        lambda pin: lifecycle.found(pin, MADE),
        {"scheduled": "posted", "posted": "posted"},
    ),
    "not_found": (
        lambda pin: lifecycle.not_found(pin, Look(at=NOW, sandbox_signed_in=False)),
        {"scheduled": "scheduled"},
    ),
    "unlinked": (
        lifecycle.unlinked,
        {"scheduled": "scheduled", "posted": "scheduled"},
    ),
}
STATUSES: tuple[PinStatus, ...] = get_args(PinStatus)


@pytest.mark.parametrize("start", STATUSES)
@pytest.mark.parametrize("name", MOVES)
def test_a_move_is_made_from_its_own_statuses_and_refused_from_every_other(
    name: str, start: PinStatus
) -> None:
    move, ends = MOVES[name]
    pin = make_pin(status=start, dispatch=SENT)

    if start in ends:
        assert move(pin).status == ends[start]
    else:
        with pytest.raises(IllegalPinMoveError, match=f"pin {pin.id} can't move from {start}"):
            move(pin)


def _changed(before: Pin, after: Pin) -> dict[str, Any]:
    old = before.model_dump()
    return {name: value for name, value in after.model_dump().items() if value != old[name]}


def test_an_approval_says_when() -> None:
    pin = make_pin()

    assert _changed(pin, lifecycle.approved(pin, now=NOW)) == {
        "status": "approved",
        "approved_at": NOW,
    }


def test_a_pin_goes_back_to_review_proposing_its_board_only_when_asked() -> None:
    pin = make_pin(status="approved")

    assert not lifecycle.back_to_review(pin).new_board
    assert lifecycle.back_to_review(pin, proposing_board=True).new_board


def test_a_refusal_stands_until_the_pin_is_tried_again_or_scheduled() -> None:
    refused = lifecycle.refused(make_pin(status="approved"), REFUSED)

    assert refused.error == REFUSED
    assert lifecycle.retried(refused).error is None
    assert lifecycle.scheduled(refused).error is None


def test_a_post_that_pinterest_answered_is_linked_and_verified() -> None:
    pin = make_pin(status="approved", new_board=True, error=REFUSED)

    assert _changed(pin, lifecycle.posted_now(pin, MADE, at=NOW)) == {
        "status": "posted",
        "pinterest_id": "101",
        "id_verified": True,
        "url": "https://www.pinterest.com/pin/101/",
        "new_board": False,
        "error": None,
        "posted_early": True,
        "published_at": NOW,
    }


def test_the_seller_s_word_keeps_what_was_known_of_the_post_until_the_pin_is_found() -> None:
    said = lifecycle.said_posted(make_pin(status="approved", error=REFUSED), SENT)

    assert (said.posted_early, said.published_at, said.error) == (True, NOW, None)
    assert (said.pinterest_id, said.dispatch) == (None, SENT)
    asked = lifecycle.several(said, ASKED.candidates)
    assert asked.dispatch == ASKED
    chosen = lifecycle.chosen(asked, "102")
    assert (chosen.pinterest_id, chosen.verified_id) == ("102", None)
    assert chosen.url == "https://www.pinterest.com/pin/102/"
    assert chosen.dispatch == SENT.model_copy(update={"chosen": "102"})
    found = lifecycle.found(chosen, ApiPin(id="102", board_id="b-1"))
    assert (found.verified_id, found.dispatch, found.published_at) == ("102", None, NOW)


def test_a_found_pin_loses_what_was_said_while_it_was_missing() -> None:
    unsure = _look(_checked(5), reason="board_unknown")
    asked_again = lifecycle.not_found(
        unsure, Look(at=NOW, sandbox_signed_in=False, reason="board_unknown", by_seller=True)
    )

    found = lifecycle.found(asked_again.model_copy(update={"new_board": True}), MADE)

    assert (found.unsure, found.error, found.checked_again_at) == (None, None, None)
    assert (found.verified_id, found.new_board, found.posted_early) == ("101", False, False)


def test_an_unlinked_pin_is_looked_for_from_the_start() -> None:
    posted = lifecycle.found(make_pin(status="scheduled", checks=3), MADE)
    chosen = lifecycle.chosen(posted.model_copy(update={"dispatch": ASKED}), "102")

    unlinked = lifecycle.unlinked(chosen)

    assert (unlinked.status, unlinked.checks) == ("scheduled", 0)
    assert (unlinked.pinterest_id, unlinked.id_verified, unlinked.url) == (None, False, None)
    assert unlinked.dispatch == SENT


# -- looks that didn't find it


def _checked(times: int, **changes: Any) -> Pin:
    return make_pin(status="scheduled", checks=times, **changes)


def _look(pin: Pin, *, at: datetime = NOW, **found: Any) -> Pin:
    return lifecycle.not_found(pin, Look(at=at, sandbox_signed_in=False, **found))


def test_a_pin_is_missing_only_after_its_last_publish_check() -> None:
    pin = _checked(0)
    for looked in range(1, 6):
        pin = _look(pin)
        assert (pin.checks, pin.error) == (looked, None)

    assert (_look(pin).checks, _look(pin).error) == (6, NOT_THERE)
    assert _look(_look(pin)).checks == 6


def test_a_seller_s_look_doesn_t_use_up_a_check() -> None:
    early = _look(_checked(2), by_seller=True)
    assert (early.checks, early.error, early.checked_again_at) == (2, None, NOW)

    late = _look(_checked(6, error=NOT_THERE), by_seller=True, reason="sandbox_unread")
    assert (late.checks, late.error, late.checked_again_at) == (6, None, NOW)
    assert late.unsure is not None


@pytest.mark.parametrize(
    ("found", "words"),
    [
        ({"reason": "sandbox_unread"}, "may be a test copy, and the sandbox can't be read"),
        ({"reason": "board_unknown"}, "but not the board it is on"),
        ({"late_twin_at": evening(WEEK) + timedelta(days=2)}, "similar pin went up on Dec 30"),
    ],
)
def test_a_pin_like_it_is_no_proof_that_it_didn_t_post(found: dict[str, Any], words: str) -> None:
    unsure = _look(_checked(5), **found)

    assert unsure.error is None
    assert unsure.unsure is not None
    assert words in unsure.unsure.text


def test_each_look_that_can_t_tell_waits_twice_as_long_until_a_week_after_the_slot() -> None:
    pin, at, waits = _checked(5), NOW, []
    while (pin := _look(pin, at=at, reason="board_unknown")).unsure is not None:
        if pin.unsure.retry_at is None:
            break
        waits.append((pin.unsure.retry_at - at) // MINUTE)
        at = pin.unsure.retry_at

    assert waits[:9] == [10, 20, 40, 80, 160, 320, 640, 1280, 1440]
    assert at + timedelta(days=1) > SLOT + timedelta(days=7)


def test_a_pin_that_went_up_late_is_the_seller_s_to_look_at() -> None:
    late = _look(_checked(5), late_twin_at=SLOT + timedelta(days=2))

    assert late.unsure is not None
    assert (late.unsure.reason, late.unsure.retry_at) == ("went_up_late", None)


# -- the one word for where it is

HELD = "The app can't tell whether the board is yours"
UNSURE = _look(_checked(5), reason="board_unknown")
assert UNSURE.unsure is not None
UNSURE_TEXT = UNSURE.unsure.text
UPLOAD_BY = SLOT - timedelta(hours=3)


def _shown(pin: Pin, **known: str) -> Shown:
    return lifecycle.shown(
        pin, locked=known.get("locked"), asked=known.get("asked"), held=known.get("held")
    )


@pytest.mark.parametrize(
    ("pin", "known", "expected"),
    [
        (make_pin(), {}, Shown("pending", None, SLOT)),
        (make_pin(status="approved"), {}, Shown("approved", None, UPLOAD_BY)),
        (make_pin(status="approved"), {"held": HELD}, Shown("held", HELD, UPLOAD_BY)),
        (
            make_pin(status="approved"),
            {"locked": UPLOADING},
            Shown("sending", UPLOADING, SLOT),
        ),
        (UNSURE, {}, Shown("uncertain", UNSURE_TEXT, SLOT)),
        (_look(_checked(5)), {}, Shown("didnt_post", NOT_THERE, None)),
        (make_pin(status="scheduled"), {}, Shown("scheduled", None, SLOT)),
        (make_pin(status="posted"), {}, Shown("posted")),
        (make_pin(status="skipped"), {}, Shown("skipped")),
        (make_pin(status="dropped", error="too late"), {}, Shown("missed", "too late")),
        (make_pin(status="removed", slot_at=None), {}, Shown("removed")),
    ],
    ids=get_args(PinState),
)
def test_each_state_with_why_and_when_the_app_next_changes_it(
    pin: Pin, known: dict[str, str], expected: Shown
) -> None:
    assert _shown(pin, **known) == expected


REFUSED_PIN = make_pin(status="approved", error=REFUSED)


@pytest.mark.parametrize(
    ("pin", "known", "state", "why"),
    [
        (REFUSED_PIN, {}, "didnt_post", REFUSED),
        (REFUSED_PIN, {"held": HELD}, "held", HELD),
        (REFUSED_PIN, {"asked": "Look on Pinterest", "held": HELD}, "uncertain", None),
        (REFUSED_PIN, {"locked": UPLOADING, "held": HELD}, "sending", UPLOADING),
        (REFUSED_PIN, {"locked": UNANSWERED}, "uncertain", UNANSWERED),
        (make_pin(status="posted"), {"asked": "Look on Pinterest"}, "uncertain", None),
        (make_pin(status="uploading"), {}, "sending", None),
        (make_pin(status="pending", error=REFUSED), {"held": HELD}, "pending", None),
    ],
)
def test_what_the_app_can_t_tell_comes_first_then_what_waits_then_what_failed(
    pin: Pin, known: dict[str, str], state: PinState, why: str | None
) -> None:
    shown = _shown(pin, **known)

    assert (shown.state, shown.why) == (state, why or known.get("asked"))


def test_only_a_pin_still_the_seller_s_may_be_edited() -> None:
    free = {s for s in STATUSES if lifecycle.may_edit(make_pin(status=s), locked=None)}

    assert free == {"pending", "approved", "skipped"}
    assert not lifecycle.may_edit(make_pin(status="approved"), locked=UPLOADING)


def test_a_listing_is_pinned_once_its_pin_is_scheduled_or_posted() -> None:
    pinned = {s for s in STATUSES if lifecycle.counts_as_pinned(s)}

    assert pinned == {"scheduled", "posted"}


def test_a_scheduled_pin_may_turn_up_for_a_week_after_its_slot() -> None:
    def may(pin: Pin, after: timedelta) -> bool:
        return lifecycle.may_turn_up(pin, now=SLOT + after)

    week = timedelta(days=7)
    assert may(make_pin(status="scheduled"), week - MINUTE)
    assert not may(make_pin(status="scheduled"), week)
    assert not may(make_pin(status="posted"), MINUTE)
