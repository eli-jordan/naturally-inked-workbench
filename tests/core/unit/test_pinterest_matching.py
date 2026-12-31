"""``core/pinterest/matching.py``: which listed pin is one of the app's. The publish check's and the
ledger's rules, end to end, are in ``tests/server/behaviour/``."""

from __future__ import annotations

from datetime import UTC, timedelta
from typing import Any

from etsy_listings.core.clients.pinterest import ApiPin
from etsy_listings.core.pinterest.matching import Absent, Found, Listing, Several, Sought, Unsure
from etsy_listings.core.pinterest.model import Dispatch

from tests.support.pinterest import WEEK, evening, make_pin, published

SLOT = evening(WEEK).astimezone(UTC)
MINUTE = timedelta(minutes=1)
HIKING = "b-1"
WORDS = {"title": "Hiking Shirt", "link": "https://e/1"}
ONE, TWO = make_pin(1, slot_at=SLOT, **WORDS), make_pin(2, slot_at=SLOT, **WORDS)


def _listed(of: str, board: str = HIKING, **changes: Any) -> ApiPin:
    return published(ONE, of, board, **changes)


def _listing(*pins: ApiPin, recorded: frozenset[str] = frozenset()) -> Listing:
    return Listing(pins, recorded, {HIKING: "Hiking Shirts"})


def test_no_listed_pin_is_two_creates_answer() -> None:
    first = Sought(ONE, Dispatch(sent_at=SLOT, board_id=HIKING))
    second = Sought(TWO, Dispatch(sent_at=SLOT + MINUTE, board_id=HIKING))
    made = _listed("101", created_at=SLOT + MINUTE)

    assert _listing(made).match([first, second]) == {ONE.id: Absent(), TWO.id: Found(made)}


def test_a_create_is_told_by_its_board_s_id_and_not_by_its_name() -> None:
    sent = Dispatch(sent_at=SLOT, board_id="sb-1")
    made, elsewhere = _listed("901", "sb-1"), _listed("101")

    answers = Listing([made, elsewhere], frozenset()).match([Sought(ONE, sent)])

    assert answers == {ONE.id: Found(made)}


def test_a_create_whose_board_never_had_an_answer_made_no_pin() -> None:
    assert _listing(_listed("101")).match([Sought(ONE, Dispatch(sent_at=SLOT))]) == {
        ONE.id: Absent()
    }


def test_only_a_pin_that_was_sent_is_the_seller_s_to_pick() -> None:
    near, far = _listed("101"), _listed("102", created_at=SLOT + 2 * MINUTE)
    sent = TWO.model_copy(update={"dispatch": Dispatch(sent_at=SLOT)})

    assert _listing(near, far).match([Sought(ONE)]) == {ONE.id: Found(near)}
    assert _listing(near, far).match([Sought(sent)]) == {TWO.id: Several((near, far))}
    # One that is another pin's by now is out of the question.
    known = _listing(near, far, recorded=frozenset({"101"}))
    assert known.match([Sought(sent)]) == {TWO.id: Found(far)}


def test_why_a_pin_like_it_isn_t_taken() -> None:
    late = _listed("104", created_at=SLOT + timedelta(days=2))
    unplaced, unknown = _listed("101", "u-1"), _listed("102", "u-2")
    scheduled = make_pin(1, slot_at=SLOT, status="scheduled", **WORDS)

    def answer(*pins: ApiPin) -> object:
        listing = Listing(pins, frozenset(), {HIKING: "Hiking Shirts"}, {"u-1": "Hiking Shirts"})
        return listing.match([Sought(scheduled)])[ONE.id]

    assert answer(unknown, unplaced) == Unsure("sandbox_unread", unplaced)
    assert answer(late, unknown) == Unsure("board_unknown", unknown)
    assert answer(late) == Unsure("went_up_late", late)
