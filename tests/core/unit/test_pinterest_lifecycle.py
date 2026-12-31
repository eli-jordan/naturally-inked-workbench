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
    SignedIn,
)
from etsy_listings.core.pinterest.matching import Absent, Missing, Several, Unsure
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


def _missed(answer: Missing | None = None, *, at: datetime = NOW, sign_in: int = 1) -> Look:
    return Look(at=at, sign_in=sign_in, sandbox_signed_in=False, answer=answer or Absent())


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
        lambda pin: lifecycle.not_found(pin, _missed()),
        {"scheduled": "scheduled"},
    ),
    "not_linked": (
        lambda pin: lifecycle.not_linked(pin, _missed()),
        {"scheduled": "scheduled", "posted": "posted"},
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
    unsure = _look(_checked(5), UNKNOWN)
    asked_again = _look(unsure, UNKNOWN, by_seller=True)

    found = lifecycle.found(asked_again.model_copy(update={"new_board": True}), MADE)

    assert (found.look_again, found.error, found.checked_again_at) == (None, None, None)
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


UNREAD, UNKNOWN = Unsure("sandbox_unread", MADE), Unsure("board_unknown", MADE)


def _late(at: datetime) -> Unsure:
    return Unsure("went_up_late", MADE.model_copy(update={"created_at": at}))


def _look(
    pin: Pin, answer: Missing | None = None, *, at: datetime = NOW, by_seller: bool = False
) -> Pin:
    return lifecycle.not_found(pin, _missed(answer, at=at), by_seller=by_seller)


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

    late = _look(_checked(6, error=NOT_THERE), UNREAD, by_seller=True)
    assert (late.checks, late.error, late.checked_again_at) == (6, None, NOW)
    assert late.look_again is not None


@pytest.mark.parametrize(
    ("found", "words"),
    [
        (UNREAD, "may be a test copy, and the sandbox can't be read"),
        (UNKNOWN, "but not the board it is on"),
        (_late(evening(WEEK) + timedelta(days=2)), "similar pin went up on Dec 30"),
    ],
)
def test_a_pin_like_it_is_no_proof_that_it_didn_t_post(found: Unsure, words: str) -> None:
    unsure = _look(_checked(5), found)

    assert unsure.error is None
    shown = _shown(unsure)
    assert (shown.state, words in (shown.why or "")) == ("uncertain", True)


def test_each_look_that_can_t_tell_waits_twice_as_long_until_a_week_after_the_slot() -> None:
    pin, at, waits = _checked(5), NOW, []
    while (again := lifecycle.next_check_at(pin := _look(pin, UNKNOWN, at=at))) is not None:
        waits.append((again - at) // MINUTE)
        at = again

    assert waits[:9] == [10, 20, 40, 80, 160, 320, 640, 1280, 1440]
    assert at + timedelta(days=1) > SLOT + timedelta(days=7)


def test_a_pin_that_went_up_late_is_the_seller_s_to_look_at() -> None:
    late = _look(_checked(5), _late(SLOT + timedelta(days=2)))

    assert late.look_again is not None
    assert (late.look_again.reason, late.look_again.retry_at) == ("went_up_late", None)
    assert lifecycle.next_check_at(late) is None


# -- one record, whichever job looks

LATER = SignedIn(production=2, sandbox=True)
SAME = SignedIn(production=1, sandbox=False)


def _is_check_due(pin: Pin, at: datetime, signed_in: SignedIn = SAME) -> bool:
    return lifecycle.is_check_due(pin, at=at, signed_in=signed_in)


def _is_link_due(pin: Pin, at: datetime, signed_in: SignedIn = SAME, *, new: bool = False) -> bool:
    return lifecycle.is_link_due(pin, at=at, signed_in=signed_in, new_sign_in=new)


def test_the_look_for_links_takes_over_when_the_publish_check_gives_up() -> None:
    early, late = _look(_checked(5), UNKNOWN), SLOT + timedelta(days=7)
    given_up = _look(_checked(5), UNKNOWN, at=late)

    assert _is_check_due(early, NOW + 10 * MINUTE)
    assert not _is_link_due(early, NOW + 10 * MINUTE)
    assert not _is_check_due(given_up, late + timedelta(days=1))
    assert _is_link_due(given_up, late + 10 * MINUTE)
    # Gone by then, which is no news to the seller of a week that is over.
    gone = lifecycle.not_linked(given_up, _missed(at=late + 10 * MINUTE))
    assert (gone.error, gone.look_again) == (NOT_THERE, None)


def test_a_sign_in_since_the_last_look_is_worth_one_at_once() -> None:
    unread, unknown = _look(_checked(5), UNREAD), _look(_checked(5), UNKNOWN)
    sandbox = SignedIn(production=1, sandbox=True)

    assert not _is_check_due(unread, NOW)
    assert [_is_check_due(pin, NOW, sandbox) for pin in (unread, unknown)] == [True, False]
    assert [_is_check_due(pin, NOW, LATER) for pin in (unread, unknown)] == [True, True]
    posted = lifecycle.not_linked(make_pin(status="posted"), _missed(UNREAD))
    assert _is_link_due(posted, NOW, sandbox)
    # Not twice, when the publish check has just looked under the new one.
    assert _is_link_due(unknown, NOW, LATER, new=True)
    assert not _is_link_due(unknown, NOW, SAME, new=True)


def test_a_look_for_links_leaves_a_pin_s_state_to_the_publish_check() -> None:
    fresh, unsure = _checked(2), _look(_checked(5), UNKNOWN)

    for answer in (Absent(), UNREAD):
        assert lifecycle.not_linked(fresh, _missed(answer)) == fresh
    # Only the publish check tells the seller that it isn't there.
    assert lifecycle.not_linked(unsure, _missed()) == unsure
    assert lifecycle.not_linked(unsure, _missed(_late(NOW))) == unsure
    put_off = lifecycle.not_linked(unsure, _missed(UNKNOWN))
    assert lifecycle.next_check_at(put_off) == NOW + 20 * MINUTE


def test_what_the_look_for_links_found_of_a_missed_pin_isn_t_shown() -> None:
    missed = _look(_checked(5))

    unsure = lifecycle.not_linked(missed, _missed(UNKNOWN))

    assert _shown(unsure) == Shown("didnt_post", NOT_THERE, None)
    assert lifecycle.may_have_link(unsure)
    assert not _is_check_due(unsure, NOW + timedelta(days=1))
    assert _is_link_due(unsure, NOW + 10 * MINUTE)


@pytest.mark.parametrize(
    ("changes", "answer", "reason", "waits"),
    [
        ({}, Absent(), "absent", False),
        ({"dispatch": SENT}, Absent(), "unlisted", True),
        ({"dispatch": ASKED}, Absent(), "asked", True),
        ({"dispatch": ASKED}, Several((MADE, MADE)), "asked", True),
        ({}, UNREAD, "sandbox_unread", True),
    ],
)
def test_a_posted_pin_without_a_link_keeps_the_numbers_waiting_unless_it_is_gone(
    changes: dict[str, Any], answer: Missing, reason: str, *, waits: bool
) -> None:
    pin = lifecycle.not_linked(make_pin(status="posted", **changes), _missed(answer))

    assert pin.look_again is not None
    assert pin.look_again.reason == reason
    assert lifecycle.may_have_link(pin) is waits
    assert _shown(pin) == Shown("posted")


def test_the_record_of_a_look_goes_with_the_pin_s_id() -> None:
    pin = lifecycle.not_linked(make_pin(status="posted", dispatch=ASKED), _missed(UNKNOWN))
    assert pin.look_again is not None

    after = (lifecycle.found(pin, MADE), lifecycle.chosen(pin, "102"), lifecycle.unlinked(pin))

    assert [each.look_again for each in after] == [None] * 3


def test_a_pin_the_seller_chose_after_the_last_check_is_looked_for() -> None:
    asked = _look(_checked(5, dispatch=ASKED), Several((MADE, MADE)))
    assert not _is_check_due(asked, NOW + timedelta(days=1))

    assert _is_check_due(lifecycle.chosen(asked, "102"), NOW + timedelta(days=1))


# -- the one word for where it is

HELD = "The app can't tell whether the board is yours"
UNSURE = _look(_checked(5), UNKNOWN)
UNSURE_TEXT = (
    "The app can't tell whether it posted: Pinterest lists a pin like it, but not the board it "
    "is on. The app keeps looking"
)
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
