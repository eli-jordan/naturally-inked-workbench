"""Per-run name -> id resolution for the shop resources `shop.yaml` and
`listing.yaml` refer to by name."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property

from etsy_listings.core.clients.etsy.listings import EtsyListingClient
from etsy_listings.core.clients.etsy.models import (
    ProductionPartner,
    ReturnPolicy,
    ShippingProfile,
    ShopSection,
)
from etsy_listings.core.clients.printify.resolve import normalise
from etsy_listings.core.errors import UserFacingError

SHOP_MANAGER_HINT = "create one in Shop Manager -- the API cannot"


class ShopCatalogError(UserFacingError, ValueError):
    pass


@dataclass(frozen=True)
class ReturnPolicyTerms:
    """A return policy's identity, since Etsy gives the resource no title.
    ``within_days`` of ``None`` matches any deadline."""

    accepts_returns: bool
    accepts_exchanges: bool
    within_days: int | None = None


class EtsyShopCatalog:
    """Each list is asked for once, when first needed. A ``*_title`` or ``*_label``
    names an id read back, from the list if it was already fetched."""

    def __init__(self, client: EtsyListingClient, shop_id: int) -> None:
        self._client = client
        self._shop_id = shop_id

    @cached_property
    def shop_sections(self) -> list[ShopSection]:
        return self._client.shop_sections(self._shop_id)

    @cached_property
    def shipping_profiles(self) -> list[ShippingProfile]:
        profiles = self._client.shipping_profiles(self._shop_id)
        return [profile for profile in profiles if not profile.is_deleted]

    @cached_property
    def return_policies(self) -> list[ReturnPolicy]:
        return self._client.return_policies(self._shop_id)

    @cached_property
    def production_partners(self) -> list[ProductionPartner]:
        return self._client.production_partners(self._shop_id)

    def shop_section(self, name: str) -> ShopSection:
        return _titled("shop section", name, self.shop_sections)

    def shop_section_title(self, section_id: int | None) -> str | None:
        fetched: list[ShopSection] = vars(self).get("shop_sections", [])
        return next((s.title for s in fetched if s.shop_section_id == section_id), None)

    def shipping_profile(self, name: str) -> ShippingProfile:
        return _titled("shipping profile", name, self.shipping_profiles)

    def shipping_profile_title(self, profile_id: int | None) -> str | None:
        fetched: list[ShippingProfile] = vars(self).get("shipping_profiles", [])
        return next((p.title for p in fetched if p.shipping_profile_id == profile_id), None)

    def return_policy(self, terms: ReturnPolicyTerms | None) -> ReturnPolicy:
        policies = self.return_policies
        if terms is None:
            if len(policies) == 1:
                return policies[0]
            raise ShopCatalogError(
                "no return_policy given, and the shop has more than one to choose "
                f"from. {_options((p.describe() for p in policies), empty=SHOP_MANAGER_HINT)}"
            )
        for policy in policies:
            if (
                policy.accepts_returns == terms.accepts_returns
                and policy.accepts_exchanges == terms.accepts_exchanges
                and (terms.within_days is None or policy.return_deadline == terms.within_days)
            ):
                return policy
        raise ShopCatalogError(
            "no return policy matches the terms given. "
            f"{_options((p.describe() for p in policies), empty=SHOP_MANAGER_HINT)}"
        )

    def return_policy_label(self, policy_id: int | None) -> str | None:
        fetched: list[ReturnPolicy] = vars(self).get("return_policies", [])
        return next((p.describe() for p in fetched if p.return_policy_id == policy_id), None)

    def production_partner(self, name: str | None) -> ProductionPartner:
        partners = self.production_partners
        if not partners:
            raise ShopCatalogError(
                "the shop has no production partners, and none can be created "
                f"through the API. {SHOP_MANAGER_HINT} before who_made: someone_else "
                "can be used."
            )
        if name is not None:
            wanted = normalise(name)
            for partner in partners:
                if partner.partner_name is not None and normalise(partner.partner_name) == wanted:
                    return partner
            raise ShopCatalogError(
                f"no production partner named {name!r}. {_options(_partner_labels(partners))}"
            )
        if len(partners) == 1:
            return partners[0]
        raise ShopCatalogError(
            "several production partners exist and none was named. Set "
            f"production_partner: to one of: {_options(_partner_labels(partners))}"
        )


def _titled[T: (ShopSection, ShippingProfile)](kind: str, title: str, found: list[T]) -> T:
    for item in found:
        if item.title == title:
            return item
    raise ShopCatalogError(f"no {kind} named {title!r}. {_options(i.title for i in found)}")


def _partner_labels(partners: list[ProductionPartner]) -> list[str]:
    return [f"{p.partner_name} ({p.location})" for p in partners]


def _options(names: Iterable[str], *, empty: str = SHOP_MANAGER_HINT) -> str:
    """``Valid names: a, b``, or the Shop Manager hint when there are none
    (the API cannot create them)."""
    listed = sorted(names)
    return f"Valid names: {', '.join(listed)}" if listed else empty
