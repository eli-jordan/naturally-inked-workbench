"""Name -> id resolution for the fields `shop.yaml`/`listing.yaml` refer to by
name (decision 2, per-listing shop sections): a shop section, a shipping profile, a return
policy addressed by its terms, and the production partner ladder (decision 3).

Pure resolution logic over lists the fakes hand back, so this is the unit
layer -- no workspace, no transport -- per features/etsy-listing-20260910/spec.md's "Testing" table:
"name normalisation and resolution failure messages".
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest

from etsy_listings.core.clients.etsy.fakes import FakeEtsyListingClient
from etsy_listings.core.clients.etsy.models import (
    ProductionPartner,
    ReturnPolicy,
    ShippingProfile,
    ShopSection,
)
from etsy_listings.core.clients.etsy.shopcatalog import (
    EtsyShopCatalog,
    ReturnPolicyTerms,
    ShopCatalogError,
)

SHOP_ID = 67961328
SECTIONS = [
    ShopSection(shop_section_id=44, title="Tees"),
    ShopSection(shop_section_id=45, title="Hoodies"),
]
PROFILES = [
    ShippingProfile(shipping_profile_id=1, title="NOK standard tee"),
    ShippingProfile(shipping_profile_id=2, title="US origin"),
]
TAKES_RETURNS = ReturnPolicy(
    return_policy_id=1, accepts_returns=True, accepts_exchanges=True, return_deadline=30
)
NO_RETURNS = ReturnPolicy(return_policy_id=2, accepts_returns=False, accepts_exchanges=False)
POLICIES = [TAKES_RETURNS, NO_RETURNS]
WITHIN_30_DAYS = ReturnPolicyTerms(accepts_returns=True, accepts_exchanges=True, within_days=30)
MIAMI = ProductionPartner(
    production_partner_id=1, partner_name="The Print Provider", location="Miami, FL"
)
RENO = ProductionPartner(
    production_partner_id=2, partner_name="The Print Provider", location="Reno, NV"
)


def _shop(
    *,
    sections: list[ShopSection] = SECTIONS,
    policies: list[ReturnPolicy] = POLICIES,
    shipping_profiles: list[ShippingProfile] = PROFILES,
    partners: Sequence[ProductionPartner] = (MIAMI,),
) -> FakeEtsyListingClient:
    return FakeEtsyListingClient(
        sections=sections,
        policies=policies,
        shipping_profiles=shipping_profiles,
        production_partners=list(partners),
    )


def _catalog(**shop: Any) -> EtsyShopCatalog:
    return EtsyShopCatalog(_shop(**shop), SHOP_ID)


def test_a_section_and_a_shipping_profile_resolve_by_title() -> None:
    assert _catalog().shop_section("Hoodies").shop_section_id == 45
    assert _catalog().shipping_profile("US origin").shipping_profile_id == 2


def test_terms_resolve_to_the_matching_policy_and_a_lone_policy_needs_none() -> None:
    assert _catalog().return_policy(WITHIN_30_DAYS).return_policy_id == 1
    assert _catalog(policies=[TAKES_RETURNS]).return_policy(None).return_policy_id == 1


def test_a_lone_partner_needs_no_name_and_a_name_need_not_match_its_case() -> None:
    """ADR-0005's blueprint: trademark signs and case fold away. Etsy renders
    partner names plainly, but the config author should not have to match its
    capitalisation exactly either."""
    assert _catalog().production_partner("the print provider").production_partner_id == 1
    assert _catalog().production_partner(None).production_partner_id == 1


@pytest.mark.parametrize(
    ("shop", "resolve", "named"),
    [
        ({}, lambda c: c.shop_section("Retro Tees"), ["Tees", "Hoodies"]),
        ({"sections": []}, lambda c: c.shop_section("Retro Tees"), ["Shop Manager"]),
        ({}, lambda c: c.shipping_profile("NOK heavy tee"), ["NOK standard tee", "US origin"]),
        (
            {"shipping_profiles": [PROFILES[0].model_copy(update={"is_deleted": True})]},
            lambda c: c.shipping_profile("NOK standard tee"),
            ["Shop Manager"],
        ),
        # Several policies and none named: they are listed by their terms.
        ({}, lambda c: c.return_policy(None), ["returns and exchanges within 30 days"]),
        (
            {"policies": [TAKES_RETURNS]},
            lambda c: c.return_policy(
                ReturnPolicyTerms(accepts_returns=True, accepts_exchanges=True, within_days=14)
            ),
            ["returns and exchanges within 30 days"],
        ),
        # Generic partner names make the location the distinguishing half.
        (
            {"partners": (MIAMI, RENO)},
            lambda c: c.production_partner(None),
            ["The Print Provider", "Miami, FL", "Reno, NV"],
        ),
        # The API is read-only for partners -- there is no createShopProductionPartner --
        # so the message has to send a human to Shop Manager.
        ({"partners": ()}, lambda c: c.production_partner(None), ["Shop Manager"]),
        ({}, lambda c: c.production_partner("Some Other Partner"), ["The Print Provider"]),
    ],
    ids=[
        "unknown section",
        "no sections",
        "unknown shipping profile",
        "deleted shipping profile",
        "which policy",
        "no policy with these terms",
        "which partner",
        "no partner",
        "unknown partner",
    ],
)
def test_what_does_not_resolve_names_what_the_shop_has(
    shop: dict[str, Any], resolve: Callable[[EtsyShopCatalog], object], named: list[str]
) -> None:
    with pytest.raises(ShopCatalogError) as refused:
        resolve(_catalog(**shop))

    offered = str(refused.value)
    assert [name for name in named if name not in offered] == []


def test_each_list_is_fetched_at_most_once_and_reads_drifted_ids_back() -> None:
    client = _shop()
    catalog = EtsyShopCatalog(client, SHOP_ID)

    for _ in range(2):
        catalog.shop_section("Tees")
        catalog.shipping_profile("NOK standard tee")
        catalog.return_policy(WITHIN_30_DAYS)

    assert catalog.shop_section_title(45) == "Hoodies"
    assert catalog.shop_section_title(999) is None, "an id the shop does not have"
    assert catalog.shop_section_title(None) is None
    assert catalog.shipping_profile_title(2) == "US origin"
    assert catalog.shipping_profile_title(999) is None
    assert catalog.return_policy_label(2) == "no returns or exchanges"
    assert catalog.return_policy_label(999) is None
    assert (client.section_calls, client.shipping_profile_calls) == (1, 1)
    assert client.return_policy_calls == 1


def test_naming_a_drifted_id_never_fetches_on_its_own() -> None:
    """Naming a drifted id is a nicety, not a rule `plan()` must enforce --
    it must never cost the request `desired()` did not already make."""
    client = _shop()
    catalog = EtsyShopCatalog(client, SHOP_ID)

    assert catalog.shop_section_title(44) is None
    assert catalog.shipping_profile_title(1) is None
    assert catalog.return_policy_label(1) is None
    assert client.section_calls + client.shipping_profile_calls + client.return_policy_calls == 0
