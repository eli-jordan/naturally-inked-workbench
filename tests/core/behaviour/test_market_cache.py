"""The 7-day market caches (features/market-seo-20260924/spec.md, *Cache*;
implementation plan, PR 3).

Behaviour through the client's own three calls, against the in-memory Etsy
market with an injected clock: what reaches Etsy is read from the fake's call
log, since a call that reaches Etsy is quota spent.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from etsy_listings.core.clients.etsy import market
from etsy_listings.core.clients.etsy.fakes import (
    FakeEtsyMarketClient,
    MarketMethod,
    market_listing,
)
from etsy_listings.core.clients.etsy.models import MarketCandidate
from etsy_listings.core.market import research
from etsy_listings.core.market.cache import CachedEtsyMarketClient
from etsy_listings.core.workspace import Workspace
from etsy_listings.core.workspace.sqlite import cache_db_at, close_workspace_dbs

DAY = 86_400.0
WEEK = 7 * DAY
TODAY = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
QUERIES = ("retro sunset hiking shirt", "mountain sunset tee", "hiking gift shirt")


class MarketCache:
    """The cache under test, the market behind it, and the time."""

    def __init__(self, tmp_path: Path) -> None:
        self.now = 1_800_000_000.0
        self.market = FakeEtsyMarketClient()
        self.db = cache_db_at(tmp_path / "cache.db")
        self.reopen()

    def reopen(self) -> CachedEtsyMarketClient:
        self.client = CachedEtsyMarketClient(self.market, db=self.db, clock=lambda: self.now)
        return self.client

    def rewrite_entries(self, column: str, value: str) -> None:
        with self.db.write() as conn:
            assert conn.execute(f"UPDATE derived SET {column} = ?", (value,)).rowcount == 1


def _seed(market: FakeEtsyMarketClient) -> None:
    for listing_id in (1, 2, 3):
        market.seed_listing(market_listing(listing_id), reviews=listing_id * 10)
    market.seed_search("hiking shirt", [1, 2, 3])


@pytest.fixture
def cache(tmp_path: Path) -> MarketCache:
    cache = MarketCache(tmp_path)
    _seed(cache.market)
    return cache


def _ids(listings: Sequence[MarketCandidate]) -> list[int]:
    return [listing.listing_id for listing in listings]


CALLS = {
    "search_active": lambda client: _ids(client.search_active("hiking shirt")) == [1, 2, 3],
    "listings_by_ids": lambda client: _ids(client.listings_by_ids([2])) == [2],
    "review_count": lambda client: client.review_count(2) == 20,
}
"""Each of the client's calls, and whether it gave the seeded answer."""


@pytest.mark.parametrize("method", CALLS)
def test_an_answer_is_asked_for_again_once_seven_days_have_passed(
    cache: MarketCache, method: MarketMethod
) -> None:
    asked = []
    for age in (0, 0, WEEK - 1, WEEK, WEEK):
        cache.now = 1_800_000_000.0 + age
        assert CALLS[method](cache.client)
        asked.append(cache.market.count(method))
    assert asked == [1, 1, 1, 2, 2]


@pytest.mark.parametrize("method", CALLS)
@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("value", "{not json"),
        ("value", '[{"title": "no ids"}]'),
        ("value", '{"title": "no ids"}'),
        ("value", '"ten"'),
        ("kind", "etsy-market-1"),
    ],
    ids=["not JSON", "a list without ids", "a listing without an id", "a word", "an older build"],
)
def test_an_entry_that_cannot_be_read_is_a_miss_not_an_error(
    cache: MarketCache, method: MarketMethod, column: str, value: str
) -> None:
    assert CALLS[method](cache.client)
    cache.rewrite_entries(column, value)

    assert CALLS[method](cache.client)
    assert cache.market.count(method) == 2
    assert CALLS[method](cache.client)
    assert cache.market.count(method) == 2


def test_the_search_key_includes_every_search_parameter(
    cache: MarketCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The query, the page size, and the parameters every search sends
    (sort order, buyer country): change any one and it is a new question."""
    cache.client.search_active("hiking shirt", limit=25)
    cache.client.search_active("hiking tee", limit=25)
    cache.client.search_active("hiking shirt", limit=10)
    assert cache.market.count("search_active") == 3

    monkeypatch.setitem(market.SEARCH_DEFAULTS, "buyer_country", "GB")
    cache.client.search_active("hiking shirt", limit=25)
    monkeypatch.setitem(market.SEARCH_DEFAULTS, "sort_on", "created")
    cache.client.search_active("hiking shirt", limit=25)
    assert cache.market.count("search_active") == 5


def test_text_comes_back_from_the_cache_exactly_as_decoded(cache: MarketCache) -> None:
    """Etsy's text is unescaped once, on the way in. A seller who typed a
    literal ``&amp;`` keeps it on a cache hit."""
    # As Etsy sends it: the seller typed a literal "&amp;", and Etsy escaped that.
    escaped = market_listing(9, title="Salt &amp;amp; Pepper", tags=["r&amp;amp;b tee"])
    cache.market.seed_listing(escaped)
    cache.market.seed_search("tee", [9])

    fresh = cache.client.search_active("tee")
    again = cache.client.search_active("tee")

    assert again == fresh
    assert (again[0].title, again[0].tags) == ("Salt &amp; Pepper", ("r&amp;b tee",))


def test_listing_stats_are_cached_per_listing(cache: MarketCache) -> None:
    """Keyed by ``listing_id``, not by the batch: a later batch that shares
    listings with an earlier one only asks Etsy about the new ones, and one
    Etsy no longer has is remembered as gone."""
    first = cache.client.listings_by_ids([1, 2])
    assert _ids(first) == [1, 2]
    assert _ids(cache.client.listings_by_ids([2, 1])) == [2, 1]
    wider = cache.client.listings_by_ids([1, 2, 3, 99])
    assert _ids(wider) == [1, 2, 3]
    assert wider[0] == first[0]
    assert _ids(cache.client.listings_by_ids([99, 1])) == [1]
    assert [call.argument for call in cache.market.calls] == [(1, 2), (3, 99)]


def test_review_counts_are_cached_per_listing(cache: MarketCache) -> None:
    assert [cache.client.review_count(listing_id) for listing_id in (2, 3, 2)] == [20, 30, 20]
    assert cache.market.count("review_count") == 2


def test_a_review_count_and_the_batch_fields_age_separately(cache: MarketCache) -> None:
    """Both live in one listing's entry, but were fetched at different
    moments -- each expires on its own clock."""
    cache.client.listings_by_ids([1])
    cache.now += 3 * DAY
    cache.client.review_count(1)
    cache.now += 5 * DAY  # the batch fields are 8 days old, the count 5

    cache.client.listings_by_ids([1])
    cache.client.review_count(1)

    assert cache.market.count("listings_by_ids") == 2
    assert cache.market.count("review_count") == 1


def test_a_second_research_makes_no_etsy_calls_until_the_week_is_up(tmp_path: Path) -> None:
    """Enough listings that research rations review counts (25 per query,
    overlapping), all old enough to score."""
    cache = MarketCache(tmp_path)
    created = int(TODAY.timestamp()) - 100 * int(DAY)
    for listing_id in range(1, 41):
        cache.market.seed_listing(
            market_listing(
                listing_id,
                num_favorers=listing_id,
                views=10 * listing_id,
                original_creation_timestamp=created,
                tags=[f"tag {listing_id % 7}"],
            ),
            reviews=listing_id % 5,
        )
    for query, ids in zip(QUERIES, (range(1, 26), range(10, 35), range(16, 41)), strict=True):
        cache.market.seed_search(query, ids)

    first = research(QUERIES, cache.client, today=TODAY)
    assert len(cache.market.calls) == 3 + 1 + 20
    cache.now += WEEK - 60
    assert research(QUERIES, cache.reopen(), today=TODAY) == first
    assert len(cache.market.calls) == 3 + 1 + 20
    cache.now += 60
    research(QUERIES, cache.reopen(), today=TODAY)
    assert len(cache.market.calls) == 2 * (3 + 1 + 20)


def test_wiping_cache_db_falls_back_to_market_cache_misses(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    fake = FakeEtsyMarketClient()
    _seed(fake)
    cached = CachedEtsyMarketClient.in_workspace(fake, workspace)
    assert all(right(cached) for right in CALLS.values())

    close_workspace_dbs(workspace.root)
    workspace.cache_db_file().unlink()

    assert all(right(cached) for right in CALLS.values())
    assert [fake.count(method) for method in CALLS] == [2, 2, 2]
