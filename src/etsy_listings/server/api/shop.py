"""The Admin page's Shop tab over HTTP: ``/api/admin/shop``."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header

from etsy_listings.core.application import shop_settings
from etsy_listings.core.application.yaml_documents import DocumentView
from etsy_listings.core.config.currencies import OFFERED_CURRENCIES
from etsy_listings.core.config.defaults import Defaults
from etsy_listings.server.api.app_state import App, Shop
from etsy_listings.server.api.refusal_status import loading_config, patching
from etsy_listings.server.api.schemas import (
    CurrencyOption,
    ShopChanges,
    ShopSettingsResponse,
)

router = APIRouter(prefix="/api/admin/shop", tags=["admin"])

_PATHS = {
    field: {
        "currency": "etsy.currency",
        "preferred_print_provider": "printify.preferred_print_provider",
    }.get(field, f"etsy.listing_defaults.{field}")
    for field in ShopChanges.model_fields
}
"""Each patch field to the shop.yaml key it writes."""


def _response(view: DocumentView[Defaults]) -> ShopSettingsResponse:
    etsy = view.model.etsy
    return ShopSettingsResponse(
        revision=view.revision,
        currency=etsy.currency,
        supported_currencies=[
            CurrencyOption(code=code, name=name) for code, name in OFFERED_CURRENCIES.items()
        ],
        listing_defaults=etsy.listing_defaults,
        preferred_print_provider=view.model.printify.preferred_print_provider,
    )


@router.get("")
def read_shop(workspace: Shop) -> ShopSettingsResponse:
    with loading_config():
        return _response(shop_settings.read_shop(workspace))


@router.patch("")
def edit_shop(
    workspace: Shop, body: ShopChanges, if_match: Annotated[str, Header()]
) -> ShopSettingsResponse:
    """Merge the fields sent into shop.yaml against the ``If-Match`` revision."""
    changes = {_PATHS[field]: value for field, value in body.model_dump(exclude_unset=True).items()}
    with patching(_PATHS):
        view = shop_settings.edit_shop(workspace, expected_revision=if_match, changes=changes)
    return _response(view)


@router.get("/connections")
def read_connections(workspace: Shop, services: App) -> shop_settings.ShopConnections:
    clients = services.clients
    return shop_settings.shop_connections(
        workspace,
        etsy=clients.etsy_shop(workspace.root),
        printify=clients.printify(workspace),
    )


@router.get("/lookups")
def read_lookups(workspace: Shop, services: App) -> shop_settings.ShopLookups:
    """Fresh on every call: the page asks again when its window regains
    focus or the seller retries (ADR-0033 forbids a disk cache for Etsy's)."""
    clients = services.clients
    return shop_settings.shop_lookups(
        workspace,
        etsy=clients.etsy_listing(workspace.root),
        catalog=clients.catalog(workspace),
    )
