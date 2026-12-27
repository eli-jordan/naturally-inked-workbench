"""Printify's read-only reference data over HTTP: blueprints, print providers,
variants, shipping. Every ``/v1/catalog/*.json`` call needs a token with the
``catalog.read`` scope; without one Printify answers ``401``.
"""

from __future__ import annotations

from etsy_listings.core.clients.printify.models import (
    Blueprint,
    PrintProvider,
    ShippingRates,
    VariantSet,
)
from etsy_listings.core.clients.printify.transport import Transport


class CatalogClient:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def blueprints(self) -> list[Blueprint]:
        response = self._transport.get("/v1/catalog/blueprints.json")
        return [Blueprint.model_validate(item) for item in response.json()]

    def print_providers(self, blueprint_id: int) -> list[PrintProvider]:
        response = self._transport.get(
            f"/v1/catalog/blueprints/{blueprint_id}/print_providers.json"
        )
        return [PrintProvider.model_validate(item) for item in response.json()]

    def all_print_providers(self) -> list[PrintProvider]:
        """Every provider in the catalog, whatever it prints: what a seller
        may prefer before any garment is chosen (Admin plan, *Shop*)."""
        response = self._transport.get("/v1/catalog/print_providers.json")
        return [PrintProvider.model_validate(item) for item in response.json()]

    def variants(self, blueprint_id: int, provider_id: int) -> VariantSet:
        response = self._transport.get(
            f"/v1/catalog/blueprints/{blueprint_id}/print_providers/{provider_id}/variants.json"
        )
        return VariantSet.model_validate(response.json())

    def shipping(self, blueprint_id: int, provider_id: int) -> ShippingRates:
        response = self._transport.get(
            f"/v1/catalog/blueprints/{blueprint_id}/print_providers/{provider_id}/shipping.json"
        )
        return ShippingRates.model_validate(response.json())
