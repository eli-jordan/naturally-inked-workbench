"""``core/pinterest/store.py``: pin weeks, pins, boards and SEO variants round-trip through
``state.db`` (technical design, *Data model*), and the last time each listing was pinned."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from etsy_listings.core.pinterest.model import (
    ArtworkSource,
    Board,
    MockupSource,
    Pin,
    PinWeek,
    Shortlist,
    ShortlistEntry,
    ShortlistReasons,
    Turn,
)
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest import WEEK, evening, make_pin, variant

NOW = datetime(2026, 12, 26, 14, 0, tzinfo=UTC)


def _week(week: date = WEEK) -> PinWeek:
    entry = ShortlistEntry(
        listing_name="moss",
        etsy_id=4630158848,
        title="Moss tee",
        tags=("plant",),
        section="Artistic",
        taken_as="best",
        reasons=ShortlistReasons(units_sold=3),
    )
    return PinWeek(
        id=week,
        status="building",
        thread_id="thread-1",
        created_at=NOW,
        slots=(evening(week),),
        shortlist=Shortlist(entries=(entry,)),
        turn=Turn(kind="build", sent_at=NOW, deadline=NOW),
    )


def _pin(n: int, listing: str, **changes: object) -> Pin:
    artwork = ArtworkSource(artwork="listings/moss/design.png", colour="#2f4f2f")
    given = {"pattern": "artwork", "source": artwork, "new_board": True, **changes}
    return make_pin(n, listing_name=listing, **given)


@pytest.fixture
def store(ws: Workspace) -> PinterestStore:
    return PinterestStore(ws)


def test_a_week_and_its_pins_round_trip(store: PinterestStore) -> None:
    week, first, removed = (
        _week(),
        _pin(1, "moss"),
        _pin(2, "fern", status="removed", slot_at=None),
    )
    store.put_week(week)
    store.put_pin(removed)
    store.put_pin(first)

    assert store.week(WEEK) == week
    assert store.week(date(2027, 1, 4)) is None
    assert store.pins(WEEK) == [first, removed]
    assert store.pin(first.id) == first


def test_writing_a_week_or_pin_again_replaces_it(store: PinterestStore) -> None:
    ready = _week().model_copy(update={"status": "ready", "ready_at": NOW})
    approved = _pin(1, "moss", status="approved")
    for week, pin in ((_week(), _pin(1, "moss")), (ready, approved)):
        store.put_week(week)
        store.put_pin(pin)

    assert store.week(WEEK) == ready
    assert store.pins(WEEK) == [approved]


def test_weeks_list_newest_first(store: PinterestStore) -> None:
    before, after = date(2026, 12, 21), date(2027, 1, 4)
    for week in (before, after, WEEK):
        store.put_week(_week(week))

    assert [w.id for w in store.weeks()] == [after, WEEK, before]


def test_boards_and_seo_variants_round_trip(store: PinterestStore) -> None:
    board = Board(name="Plant shirts", url="https://pinterest.com/x/plant-shirts/", pin_count=4)
    moss = variant("v1", "Moss tee", "Green.", keywords=("moss",))

    store.put_board(board)
    store.put_seo("moss", (moss,))

    assert store.boards() == [board]
    assert (store.seo("moss"), store.seo("fern")) == ((moss,), ())


def test_last_pinned_counts_only_scheduled_and_posted_pins(store: PinterestStore) -> None:
    store.put_week(_week())
    pinned = [("moss", "posted"), ("moss", "scheduled"), ("fern", "approved"), ("oak", "dropped")]
    for n, (listing, status) in enumerate(pinned, start=1):
        store.put_pin(_pin(n, listing, status=status))
    ivy = _pin(5, "ivy", status="posted", source=MockupSource(mockup="listings/ivy/renders/a.png"))
    store.put_pin(ivy)

    assert store.last_pinned() == {"moss": evening(date(2026, 12, 29)), "ivy": ivy.slot_at}
