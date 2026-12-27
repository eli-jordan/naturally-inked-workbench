"""Market research end to end against the in-memory Etsy market
(features/market-seo-20260924/spec.md, *Market search* and *Scoring*; implementation plan, PR 2).

Three queries in; out come at most twenty scored listings, a phrase list and
the counts the panel shows. What these tests hold research to is mostly about
*calls*, since calls are quota: at most 3 + 1 + 20 with an empty cache, the
review count -- the one per-listing call -- only for the preliminary top
twenty, never more than five in flight, and none after a cancel.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from etsy_listings.core.clients.etsy.fakes import (
    FakeEtsyMarketClient,
    market_listing,
    network_error,
    server_error,
)
from etsy_listings.core.clients.etsy.models import MarketCandidate, MarketListing, ShopStats
from etsy_listings.core.config.market_weights import MarketWeights
from etsy_listings.core.market import (
    MarketResearchError,
    MarketResult,
    ResearchCancelledError,
    ResearchSettings,
    research,
)

TODAY = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
DAY = 86_400
QUERIES = ("retro sunset hiking shirt", "mountain sunset tee", "hiking gift shirt")
ONLY_REVIEWS = MarketWeights(
    reviews=1,
    favourites_per_day=0,
    search_rank=0,
    views_per_day=0,
    shop_sales=0,
    shop_rating=0,
)


def _days_ago(days: float) -> int:
    return int(TODAY.timestamp() - days * DAY)


class _Watched(FakeEtsyMarketClient):
    """Calls ``during`` with the method's name from inside each of its calls."""

    def __init__(self, during: Callable[[str], None]) -> None:
        super().__init__()
        self._during = during

    def search_active(self, query: str, *, limit: int = 25) -> list[MarketCandidate]:
        self._during("search_active")
        return super().search_active(query, limit=limit)

    def listings_by_ids(self, ids: Sequence[int]) -> list[MarketListing]:
        self._during("listings_by_ids")
        return super().listings_by_ids(ids)

    def review_count(self, listing_id: int) -> int:
        self._during("review_count")
        return super().review_count(listing_id)


def _market(
    *searches: Iterable[int],
    fields: Callable[[int], dict[str, Any]] = lambda _id: {},
    fake: FakeEtsyMarketClient | None = None,
) -> FakeEtsyMarketClient:
    """``fake`` answering each of QUERIES with its own ids, in that order. Every
    listing is 100 days old with no reviews unless ``fields`` says otherwise."""
    fake = fake or FakeEtsyMarketClient()
    found = [list(ids) for ids in searches]
    for listing_id in {listing_id for ids in found for listing_id in ids}:
        given = {"reviews": 0, "original_creation_timestamp": _days_ago(100), **fields(listing_id)}
        reviews = given.pop("reviews")
        fake.seed_listing(market_listing(listing_id, **given), reviews=reviews)
    for query, ids in zip(QUERIES, found, strict=False):
        fake.seed_search(query, ids)
    return fake


def _graded(fake: FakeEtsyMarketClient | None = None) -> FakeEtsyMarketClient:
    """Listings where a lower id is better on every free signal, so the
    preliminary top twenty is ids 1-20 whatever the weights; and review counts
    that run the *other* way, so only the final score sees them. The first two
    queries match more than the 25 one search answers."""

    def fields(listing_id: int) -> dict[str, Any]:
        return {
            "reviews": listing_id,
            "num_favorers": 1000 - listing_id,
            "views": 10_000 - listing_id,
            "shop": ShopStats(
                transaction_sold_count=1000 - listing_id, review_average=5 - listing_id / 10
            ),
        }

    return _market(range(1, 36), range(6, 36), range(1, 11), fields=fields, fake=fake)


def _run(fake: FakeEtsyMarketClient, **kwargs: Any) -> MarketResult:
    return research(QUERIES, fake, today=TODAY, **kwargs)


def _asked(fake: FakeEtsyMarketClient, method: str) -> list[Any]:
    return [call.argument for call in fake.calls if call.method == method]


# ---------------------------------------------------------------- scoring


def _three_listings() -> FakeEtsyMarketClient:
    """Worked by hand from the spec's table (percentiles 0, 0.5, 1 in a
    set of three; default weights 30/30/20/10/5/5):

    ======== ======= ======= ====== ======= ===== ====== =====
    listing  reviews fav/day rank   views/d sales rating score
    ======== ======= ======= ====== ======= ===== ====== =====
    1        10 .5   3 1     1st 1  10 0    50 .5 4.9 1  72.5
    2        40 1    1 0     2nd .5 30 1    500 1 4.5 .5 57.5
    3        0 0     2 .5    3rd 0  20 .5   5 0   none 0 20
    ======== ======= ======= ====== ======= ===== ====== =====
    """
    listings: dict[int, dict[str, Any]] = {
        1: {
            "reviews": 10,
            "num_favorers": 300,
            "views": 1000,
            "title": "Retro Sunset Hiking Shirt",
            "tags": ("hiking shirt", "retro sunset"),
            "description": "A retro sunset over the peaks. Printed to order.",
            "shop": ShopStats(shop_name="TrailTees", transaction_sold_count=50, review_average=4.9),
            "thumbnail_url": "https://img.test/1_170x135.jpg",
        },
        2: {
            "reviews": 40,
            "num_favorers": 100,
            "views": 3000,
            "tags": ("hiking shirt",),
            "shop": ShopStats(transaction_sold_count=500, review_average=4.5),
        },
        3: {
            "num_favorers": 200,
            "views": 2000,
            "tags": ("camping tee",),
            "shop": ShopStats(transaction_sold_count=5, review_average=None),
        },
    }
    return _market([1, 2, 3], fields=listings.__getitem__)


def test_listings_are_scored_ranked_and_described_for_the_panel() -> None:
    result = _run(_three_listings(), settings=ResearchSettings(own_shop_id=1002))

    assert [(row.listing_id, row.rank, row.score, row.own_shop) for row in result.listings] == [
        (1, 1, 73, False),
        (2, 2, 58, True),
        (3, 3, 20, False),
    ]
    assert [row.score_raw for row in result.listings] == pytest.approx([0.725, 0.575, 0.2])
    described = {
        "title": "Retro Sunset Hiking Shirt",
        "shop_name": "TrailTees",
        "shop_rating": 4.9,
        "shop_sales": 50,
        "reviews": 10,
        "favourites_per_day": pytest.approx(3.0),
        "views_per_day": pytest.approx(10.0),
        "search_rank": 1,
        "lead": "A retro sunset over the peaks.",
        "tags": ("hiking shirt", "retro sunset"),
        "thumbnail_url": "https://img.test/1_170x135.jpg",
        "url": "https://www.etsy.test/listing/1",
    }
    assert result.listings[0].model_dump(include=set(described)) == described
    assert (result.found, result.scored, result.relaxed, result.empty) == (3, 3, False, False)
    assert result.queries == QUERIES
    # hiking shirt 0.725 + 0.575 = 1.3; retro sunset 0.725; camping tee 0.2.
    assert [(p.phrase, p.listings) for p in result.phrases] == [
        ("hiking shirt", 2),
        ("retro sunset", 1),
        ("camping tee", 1),
    ]
    assert [p.score for p in result.phrases] == pytest.approx([1.0, 0.725 / 1.3, 0.2 / 1.3])


def test_weights_change_the_order() -> None:
    result = _run(_three_listings(), settings=ResearchSettings(weights=ONLY_REVIEWS))
    assert [(row.listing_id, row.score) for row in result.listings] == [(2, 100), (1, 50), (3, 0)]


def test_equal_scores_keep_the_better_search_position_then_the_lower_id() -> None:
    result = _run(_market([3, 1], [2]), settings=ResearchSettings(weights=ONLY_REVIEWS))

    assert [row.listing_id for row in result.listings] == [2, 3, 1]


# ------------------------------------------------- searching, and what it costs


def test_a_listing_found_by_several_queries_keeps_its_best_position() -> None:
    fake = _market([1, 2, 3, 4, 5], [6, 5], [3])

    result = _run(fake)

    by_id = {row.listing_id: row.search_rank for row in result.listings}
    assert by_id == {1: 1, 2: 2, 3: 1, 4: 4, 5: 2, 6: 1}
    assert result.found == 6
    assert _asked(fake, "listings_by_ids") == [(1, 3, 6, 2, 5, 4)], "one batch, best first"


def test_a_full_research_counts_reviews_for_the_preliminary_top_twenty_only() -> None:
    """3 + 1 + 20 calls, however many listings match: each query is searched once,
    for 25 results, so of the 35 seeded only 30 are found."""
    fake = _graded()

    result = _run(fake)

    assert sorted(_asked(fake, "search_active")) == sorted(QUERIES)
    assert len(_asked(fake, "listings_by_ids")) == 1
    assert sorted(_asked(fake, "review_count")) == list(range(1, 21))
    assert (result.found, result.scored) == (30, 20)
    assert sorted(row.listing_id for row in result.listings) == list(range(1, 21))


def test_no_more_than_five_calls_are_in_flight() -> None:
    gauge = threading.Lock()
    open_now: list[str] = []
    overlaps: list[int] = []

    def hold(method: str) -> None:
        with gauge:
            open_now.append(method)
            overlaps.append(len(open_now))
        time.sleep(0.02)
        with gauge:
            open_now.remove(method)

    _run(_graded(_Watched(hold)))

    assert len(overlaps) == 24
    assert 1 < max(overlaps) <= 5


# ------------------------------------------------------ age filter, relaxing


def test_listings_under_thirty_days_old_or_of_unknown_age_are_filtered_out() -> None:
    created = {1: _days_ago(30), 2: _days_ago(29.9), 3: None}
    fake = _market(created, fields=lambda i: {"original_creation_timestamp": created[i]})

    result = _run(fake)

    assert [row.listing_id for row in result.listings] == [1]
    assert (result.found, result.scored, result.relaxed, result.empty) == (3, 1, False, False)
    assert _asked(fake, "listings_by_ids") == [(1,)]


def test_when_nothing_is_old_enough_the_age_filter_is_dropped_without_searching_again() -> None:
    listings = {
        1: {"original_creation_timestamp": _days_ago(10), "num_favorers": 50, "views": 100},
        2: {"original_creation_timestamp": _days_ago(0.25), "num_favorers": 5},
        3: {"original_creation_timestamp": None, "num_favorers": 500},
    }
    fake = _market(listings, fields=listings.__getitem__)

    result = _run(fake)

    assert (result.relaxed, result.empty) == (True, False)
    assert len(_asked(fake, "search_active")) == 3
    # A listing under a day old is rated over one day, not a fraction of one;
    # an unknown age has no per-day rate at all, and ranks lowest on both.
    assert {
        row.listing_id: (row.favourites_per_day, row.views_per_day) for row in result.listings
    } == {
        1: (pytest.approx(5.0), pytest.approx(10.0)),
        2: (pytest.approx(5.0), 0.0),
        3: (None, None),
    }


def test_nothing_found_is_an_empty_result_that_costs_only_the_searches() -> None:
    fake = FakeEtsyMarketClient()

    result = _run(fake)

    assert (result.empty, result.relaxed) == (True, True)
    assert (result.found, result.scored, result.listings, result.phrases) == (0, 0, (), ())
    assert result.queries == QUERIES
    assert len(fake.calls) == 3


def test_candidates_gone_by_the_batch_leave_an_empty_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _market([1])
    monkeypatch.setattr(fake, "listings_by_ids", lambda ids: [])

    result = _run(fake)

    assert (result.empty, result.found, result.scored, result.relaxed) == (True, 1, 0, False)
    assert _asked(fake, "review_count") == []


# ------------------------------------------------- cancellation and failures


def test_a_cancel_before_research_starts_makes_no_calls() -> None:
    fake = _graded()
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ResearchCancelledError):
        _run(fake, cancel_event=cancel)
    assert fake.calls == []


@pytest.mark.parametrize(
    ("during", "batches", "reviews"),
    [
        ("search_active", 0, range(1)),
        ("listings_by_ids", 1, range(1)),
        # Only the calls already in flight when the first one cancelled.
        ("review_count", 1, range(1, 6)),
    ],
)
def test_a_cancel_during_a_call_starts_no_new_one(
    during: str, batches: int, reviews: range
) -> None:
    cancel = threading.Event()

    def press_cancel(method: str) -> None:
        if method == during:
            cancel.set()
            time.sleep(0.01)

    fake = _graded(_Watched(press_cancel))
    with pytest.raises(ResearchCancelledError):
        _run(fake, cancel_event=cancel)
    assert fake.count("listings_by_ids") == batches
    assert fake.count("review_count") in reviews


@pytest.mark.parametrize(
    ("method", "error", "reason"),
    [
        (
            "search_active",
            server_error(),
            "Etsy refused the request with 503: upstream unavailable",
        ),
        (
            "listings_by_ids",
            server_error(502),
            "Etsy refused the request with 502: upstream unavailable",
        ),
        ("review_count", network_error(), "connection reset by peer"),
        (
            "review_count",
            server_error(),
            "Etsy refused the request with 503: upstream unavailable",
        ),
        # A timeout with no message still names a reason.
        ("listings_by_ids", httpx.ReadTimeout(""), "ReadTimeout"),
    ],
)
def test_a_failed_call_fails_research_with_the_spec_message_and_starts_no_new_one(
    method: str, error: Exception, reason: str
) -> None:
    fake = _graded()
    fake.fail(method, error)  # type: ignore[arg-type]

    with pytest.raises(MarketResearchError) as raised:
        _run(fake)

    assert str(raised.value) == f"Etsy market search failed: {reason}"
    assert fake.calls[-1].method == method
    assert fake.count("review_count") < 20
