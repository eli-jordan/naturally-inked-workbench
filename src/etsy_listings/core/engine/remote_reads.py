"""Remote objects several listings or stages need, each read once: shop-wide lists for one
run, and a listing's own Etsy listing and Printify product for one plan (ADR-0009)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass, field
from functools import partial

from etsy_listings.core.clients.etsy.listings import EtsyListingClient
from etsy_listings.core.clients.etsy.models import Listing as EtsyListing
from etsy_listings.core.clients.etsy.shopcatalog import EtsyShopCatalog
from etsy_listings.core.clients.printify.models import Product
from etsy_listings.core.clients.printify.products import PrintifyClient, ProductCopy

READ_WORKERS = 4
"""Printify allows 600 requests a minute, and Etsy's own pacing holds its reads back."""


@dataclass
class RunCaches:
    shop_catalogs: dict[int, EtsyShopCatalog] = field(default_factory=dict)
    product_ids: dict[int, dict[ProductCopy, str]] = field(default_factory=dict)


def read_etsy_listing(client: EtsyListingClient, listing_id: int) -> EtsyListing | None:
    return client.get_listing(listing_id, include_images=True, include_videos=True)


@dataclass(frozen=True)
class RemoteIds:
    """What one lockfile says the listing is on each side."""

    etsy_listing_id: int | None = None
    product_id: str | None = None


@dataclass
class ReadsAhead:
    """Reads already under way. Taking one waits for it, and raises its error, in the
    listing that needed it. Each is handed out once, so a second plan reads afresh."""

    etsy_listings: dict[int, Future[EtsyListing | None]] = field(default_factory=dict)
    products: dict[str, Future[Product | None]] = field(default_factory=dict)


@contextmanager
def reading_ahead(
    wanted: Iterable[RemoteIds],
    *,
    etsy: EtsyListingClient | None,
    printify: PrintifyClient | None,
    shop_id: int | None,
) -> Iterator[ReadsAhead]:
    ahead = ReadsAhead()
    pool = ThreadPoolExecutor(max_workers=READ_WORKERS, thread_name_prefix="plan-read")
    try:
        for ids in wanted:
            if etsy is not None and ids.etsy_listing_id is not None:
                read = partial(read_etsy_listing, etsy, ids.etsy_listing_id)
                _start(pool, ahead.etsy_listings, ids.etsy_listing_id, read)
            if printify is not None and shop_id is not None and ids.product_id is not None:
                fetch = partial(printify.get_product, shop_id, ids.product_id)
                _start(pool, ahead.products, ids.product_id, fetch)
        yield ahead
    finally:
        pool.shutdown(cancel_futures=True)


def _start[K, V](
    pool: ThreadPoolExecutor, reads: dict[K, Future[V]], key: K, read: Callable[[], V]
) -> None:
    if key not in reads:
        reads[key] = pool.submit(copy_context().run, read)


class PlanReads:
    """One plan's own copy of each remote object, whichever stage asks first."""

    def __init__(self, ahead: ReadsAhead) -> None:
        self._ahead = ahead
        self._etsy_listings: dict[int, EtsyListing | None] = {}
        self._products: dict[str, Product | None] = {}

    def etsy_listing(self, client: EtsyListingClient, listing_id: int) -> EtsyListing | None:
        read = partial(read_etsy_listing, client, listing_id)
        return _once(self._etsy_listings, self._ahead.etsy_listings, listing_id, read)

    def product(self, client: PrintifyClient, shop_id: int, product_id: str) -> Product | None:
        read = partial(client.get_product, shop_id, product_id)
        return _once(self._products, self._ahead.products, product_id, read)


def _once[K, V](known: dict[K, V], ahead: dict[K, Future[V]], key: K, read: Callable[[], V]) -> V:
    if key not in known:
        started = ahead.pop(key, None)
        known[key] = read() if started is None else started.result()
    return known[key]
