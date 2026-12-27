"""TTL cache wrapping any :class:`CatalogClient`, stored in `.cache/cache.db` (ADR-0078)."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta

from pydantic import TypeAdapter

from etsy_listings.core.clients.printify.catalog import CatalogClient
from etsy_listings.core.clients.printify.models import (
    Blueprint,
    PrintProvider,
    ShippingRates,
    VariantSet,
)
from etsy_listings.core.workspace.derived import FetchedAnswers
from etsy_listings.core.workspace.sqlite import WorkspaceDb

DEFAULT_TTL = timedelta(days=1)

_BLUEPRINTS = TypeAdapter(list[Blueprint])
_PROVIDERS = TypeAdapter(list[PrintProvider])
_VARIANTS = TypeAdapter(VariantSet)
_SHIPPING = TypeAdapter(ShippingRates)
"""One adapter per cached shape, built once at import: constructing a
``TypeAdapter`` compiles a validator, and doing that per cache hit would cost
more than the read it is wrapping."""


class CachedCatalogClient(CatalogClient):
    def __init__(
        self,
        inner: CatalogClient,
        db: WorkspaceDb,
        *,
        ttl: timedelta = DEFAULT_TTL,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._catalog = inner
        self._cache = FetchedAnswers(db, "printify-catalog-3", ttl=ttl, clock=clock)

    def blueprints(self) -> list[Blueprint]:
        return self._cache.get_or_fetch("blueprints", _BLUEPRINTS, self._catalog.blueprints)

    def print_providers(self, blueprint_id: int) -> list[PrintProvider]:
        return self._cache.get_or_fetch(
            f"blueprint:{blueprint_id}:providers",
            _PROVIDERS,
            lambda: self._catalog.print_providers(blueprint_id),
        )

    def all_print_providers(self) -> list[PrintProvider]:
        return self._cache.get_or_fetch("providers", _PROVIDERS, self._catalog.all_print_providers)

    def variants(self, blueprint_id: int, provider_id: int) -> VariantSet:
        return self._cache.get_or_fetch(
            f"variants:{blueprint_id}:{provider_id}",
            _VARIANTS,
            lambda: self._catalog.variants(blueprint_id, provider_id),
        )

    def shipping(self, blueprint_id: int, provider_id: int) -> ShippingRates:
        return self._cache.get_or_fetch(
            f"shipping:{blueprint_id}:{provider_id}",
            _SHIPPING,
            lambda: self._catalog.shipping(blueprint_id, provider_id),
        )
