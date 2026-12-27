"""The 7-day market cache in `.cache/cache.db` (ADR-0078), wrapping any
:class:`~etsy_listings.core.clients.etsy.market.EtsyMarketClient`."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from datetime import timedelta

from pydantic import TypeAdapter

from etsy_listings.core.clients.etsy.market import EtsyMarketClient, search_params
from etsy_listings.core.clients.etsy.models import ALREADY_DECODED, MarketCandidate, MarketListing
from etsy_listings.core.workspace.derived import FetchedAnswers
from etsy_listings.core.workspace.sqlite import WorkspaceDb, cache_db
from etsy_listings.core.workspace.workspace import Workspace

DEFAULT_TTL = timedelta(days=7)

_CANDIDATES = TypeAdapter(list[MarketCandidate])
_LISTING: TypeAdapter[MarketListing | None] = TypeAdapter(MarketListing | None)
_COUNT = TypeAdapter(int)


class CachedEtsyMarketClient(EtsyMarketClient):
    def __init__(
        self,
        inner: EtsyMarketClient,
        *,
        db: WorkspaceDb,
        ttl: timedelta = DEFAULT_TTL,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._inner = inner
        self._cache = FetchedAnswers(
            db, "etsy-market-2", ttl=ttl, clock=clock, context=ALREADY_DECODED
        )

    @classmethod
    def in_workspace(cls, inner: EtsyMarketClient, workspace: Workspace) -> CachedEtsyMarketClient:
        return cls(inner, db=cache_db(workspace))

    def search_active(self, query: str, *, limit: int = 25) -> list[MarketCandidate]:
        params = json.dumps(search_params(query, limit=limit), sort_keys=True)
        return self._cache.get_or_fetch(
            f"search:{params}", _CANDIDATES, lambda: self._inner.search_active(query, limit=limit)
        )

    def listings_by_ids(self, ids: Sequence[int]) -> list[MarketListing]:
        """Each listing's batch fields, in the order asked, asking Etsy only
        about those with no live entry; one Etsy left out is cached as gone."""
        keys = {listing_id: f"listing:{listing_id}" for listing_id in ids}
        known = self._cache.get_many(keys.values(), _LISTING)
        missing = [listing_id for listing_id, key in keys.items() if key not in known]
        if missing:
            known |= self._fetch(missing)
        found = (known[keys[listing_id]] for listing_id in ids)
        return [listing for listing in found if listing is not None]

    def _fetch(self, ids: Sequence[int]) -> dict[str, MarketListing | None]:
        found = {row.listing_id: row for row in self._inner.listings_by_ids(ids)}
        fetched = {f"listing:{listing_id}": found.get(listing_id) for listing_id in ids}
        self._cache.put_many(fetched, _LISTING)
        return fetched

    def review_count(self, listing_id: int) -> int:
        return self._cache.get_or_fetch(
            f"reviews:{listing_id}", _COUNT, lambda: self._inner.review_count(listing_id)
        )

    def shop_active_listings(self, shop_id: int) -> list[MarketCandidate]:
        """Not cached here: ``pinterest_signals`` keeps the daily answer."""
        return self._inner.shop_active_listings(shop_id)
