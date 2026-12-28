from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from etsy_listings.core.clients.etsy.listings import EtsyListingClient
from etsy_listings.core.clients.etsy.models import Listing as EtsyListing
from etsy_listings.core.clients.etsy.shopcatalog import EtsyShopCatalog
from etsy_listings.core.clients.printify.catalog import CatalogClient
from etsy_listings.core.clients.printify.models import Product
from etsy_listings.core.clients.printify.products import PrintifyClient, ProductCopy
from etsy_listings.core.engine.remote_reads import (
    PlanReads,
    ReadsAhead,
    RemoteIds,
    RunCaches,
    reading_ahead,
)
from etsy_listings.core.workspace.workspace import Workspace


class MissingClientError(RuntimeError):
    """Not user-facing: ``plan`` blocks an unconfigured workspace before any
    ``apply``, so only a wrongly wired run gets here."""

    def __init__(self, service: str) -> None:
        super().__init__(
            f"this run has no {service} client, so a stage that needs one cannot run. "
            f"That is a wiring bug, not a configuration problem."
        )


Swatch = tuple[int, int, int]
"""An 8-bit sRGB colour a sink may render next to an event. Structured, not an
ANSI escape baked into the message: the CLI colours it, the UI's SSE
serialiser sends it as JSON, and a log file gets neither."""


@dataclass(frozen=True)
class Event:
    message: str
    swatches: tuple[Swatch, ...] = ()


EventSink = Callable[[Event], None]
RemoteSink = Callable[[Mapping[str, Any]], None]


def _noop_sink(_event: Event) -> None:
    return None


def _noop_remote(_remote: Mapping[str, Any]) -> None:
    return None


@dataclass
class RunContext:
    workspace: Workspace
    catalog: CatalogClient
    printify: PrintifyClient | None = None
    """``plan`` runs without a token for a workspace that only renders mockups."""
    etsy: EtsyListingClient | None = None
    """``plan`` runs for a workspace that has never signed in to Etsy."""
    on_event: EventSink = field(default=_noop_sink)
    rewrites: Mapping[Path, Path | None] = field(default_factory=dict)
    """Files an earlier stage will rewrite, each mapped to a file already
    holding the new bytes (``None`` when none exists yet): a later stage reading
    the original at plan time reads what is about to be replaced."""
    record_remote: RemoteSink = field(default=_noop_remote)
    """Saves ids into ``lock.remote`` before the stage ends, so an apply that dies in it
    does not make again what the other side already has."""
    _run_caches: RunCaches | None = field(default=None, repr=False)
    _ahead: ReadsAhead = field(default_factory=ReadsAhead, repr=False)
    _plan_reads: PlanReads | None = field(default=None, repr=False)

    def with_run_caches(self) -> RunContext:
        """A context sharing shop-wide lookups across one run's listings."""
        return self if self._run_caches is not None else replace(self, _run_caches=RunCaches())

    @contextmanager
    def reading_ahead(self, wanted: Iterable[RemoteIds]) -> Iterator[RunContext]:
        """A context whose plans find these remote objects already being read."""
        shop_id = self.workspace.defaults.printify.shop_id
        with reading_ahead(
            wanted, etsy=self.etsy, printify=self.printify, shop_id=shop_id
        ) as ahead:
            yield replace(self, _ahead=ahead)

    def with_plan_reads(self) -> RunContext:
        """A context reading each remote object once within one plan."""
        return replace(self, _plan_reads=PlanReads(self._ahead))

    def shop_catalog(self, shop_id: int) -> EtsyShopCatalog:
        client = self.require_etsy()
        if self._run_caches is None:
            return EtsyShopCatalog(client, shop_id)
        catalogs = self._run_caches.shop_catalogs
        if shop_id not in catalogs:
            catalogs[shop_id] = EtsyShopCatalog(client, shop_id)
        return catalogs[shop_id]

    def product_ids_by_copy(self, shop_id: int) -> dict[ProductCopy, str]:
        """Read once a run, then kept true by :meth:`product_written`."""
        client = self.require_printify()
        if self._run_caches is None:
            return client.product_ids_by_copy(shop_id)
        known = self._run_caches.product_ids
        if shop_id not in known:
            known[shop_id] = client.product_ids_by_copy(shop_id)
        return known[shop_id]

    def product_written(self, shop_id: int, product_id: str, copy: ProductCopy) -> None:
        """The product no longer answers to the copy it had, which another listing may now use."""
        known = {} if self._run_caches is None else self._run_caches.product_ids
        if shop_id in known:
            others = {was: id_ for was, id_ in known[shop_id].items() if id_ != product_id}
            known[shop_id] = {copy: product_id} | others

    def read_etsy_listing(self, listing_id: int) -> EtsyListing | None:
        """With its images and videos."""
        reads = self._plan_reads or PlanReads(ReadsAhead())
        return reads.etsy_listing(self.require_etsy(), listing_id)

    def read_product(self, shop_id: int, product_id: str) -> Product | None:
        reads = self._plan_reads or PlanReads(ReadsAhead())
        return reads.product(self.require_printify(), shop_id, product_id)

    def emit(self, message: str, *, swatches: Sequence[Swatch] = ()) -> None:
        self.on_event(Event(message=message, swatches=tuple(swatches)))

    def with_event_sink(self, sink: EventSink) -> RunContext:
        current = self.on_event

        def emit(event: Event) -> None:
            current(event)
            sink(event)

        return replace(self, on_event=emit)

    def require_printify(self) -> PrintifyClient:
        if self.printify is None:
            raise MissingClientError("Printify")
        return self.printify

    def require_etsy(self) -> EtsyListingClient:
        if self.etsy is None:
            raise MissingClientError("Etsy")
        return self.etsy
