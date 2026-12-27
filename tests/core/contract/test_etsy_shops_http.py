"""Contract layer for the shop reads `setup` makes: paths, envelopes, and the
one response shape Etsy documents differently from how it behaves.

All four calls are unscoped -- the app key pair is enough -- which is what
lets `setup` resolve every id in `shop.yaml` without a browser sign-in
. Payloads are transcribed from Etsy's API reference; the `-m e2e`
layer is what re-takes them against the live API.
"""

from __future__ import annotations

import httpx
import pytest

from etsy_listings.core.clients.etsy.shops import EtsyShopClient
from etsy_listings.core.clients.etsy.transport import EtsyApiError

from tests.support.http import Recorder, etsy_transport

SHOP = {
    "shop_id": 12345678,
    "user_id": 87654321,
    "shop_name": "TakeAHikeTees",
    "title": "Trail-worn tees",
    "currency_code": "NOK",
    "is_vacation": False,
    "url": "https://www.etsy.com/shop/TakeAHikeTees",
}


def _client(handler) -> EtsyShopClient:
    return EtsyShopClient(etsy_transport(handler))


def _results(*results: dict) -> dict:
    return {"count": len(results), "results": list(results)}


# ---------------------------------------------------------------- find_shops


def test_a_search_sends_the_name_as_a_query_parameter() -> None:
    """Etsy's Shop carries forty-seven fields. Modelling all of them would
    turn a field Etsy renames into a validation error in a workspace that
    never touched it, so an unknown one is ignored."""
    seen = Recorder(_results({**SHOP, "a_field_added_next_year": True}))

    [found] = _client(seen).find_shops("TakeAHikeTees")

    assert (seen.path, seen.params["shop_name"]) == ("/v3/application/shops", "TakeAHikeTees")
    assert (found.shop_id, found.shop_name) == (12345678, "TakeAHikeTees")
    assert found.currency_code == "NOK"


def test_a_search_with_no_matches_is_an_empty_list_not_an_error() -> None:
    assert _client(Recorder(_results())).find_shops("nothing here") == []


# ------------------------------------------------------------ shop_by_owner


def test_the_owner_lookup_reads_the_single_shop_it_returns() -> None:
    seen = Recorder(SHOP)

    shop = _client(seen).shop_by_owner(87654321)

    assert seen.path == "/v3/application/users/87654321/shops"
    assert shop is not None
    assert shop.shop_id == 12345678


def test_a_seller_with_no_shop_is_none_and_any_other_refusal_raises() -> None:
    """A seller account without a shop is a real state, and one `setup` can
    ask about -- not a failure to report."""
    no_shop = Recorder(httpx.Response(404, json={"error": "Shop not found."}))
    assert _client(no_shop).shop_by_owner(87654321) is None

    with pytest.raises(EtsyApiError):
        _client(Recorder(httpx.Response(400, json={"error": "bad user id"}))).shop_by_owner(1)


# ------------------------------------------------- sections and return policies


def test_sections_come_back_with_their_titles_decoded_once() -> None:
    """Measured on the live shop: a section created as ``Valentine's Day``
    comes back as ``Valentine&#39;s Day``. Left in, a listing naming the
    section by its real title never resolves to it."""
    seen = Recorder(
        _results(
            {"shop_section_id": 44, "title": "Valentine&#39;s Day", "rank": 1},
            {"shop_section_id": 45, "title": "R&amp;amp;D", "active_listing_count": 3},
        )
    )

    sections = _client(seen).shop_sections(12345678)

    assert seen.sent == [("GET", "/v3/application/shops/12345678/sections")]
    assert [(s.shop_section_id, s.title) for s in sections] == [
        (44, "Valentine's Day"),
        (45, "R&amp;D"),
    ]


def test_return_policies_describe_themselves_since_etsy_gives_them_no_title() -> None:
    """Two policies on one shop are otherwise "1122334" and "1122335", which
    is a coin toss in a picker."""
    thirty_days = {"accepts_returns": True, "accepts_exchanges": False, "return_deadline": 30}
    nothing = {"accepts_returns": False, "accepts_exchanges": False}
    seen = Recorder(
        _results(
            {"return_policy_id": 1122334, "shop_id": 12345678, **thirty_days},
            {"return_policy_id": 9, **nothing},
        )
    )

    policies = _client(seen).return_policies(12345678)

    assert seen.sent == [("GET", "/v3/application/shops/12345678/policies/return")]
    assert [policy.describe() for policy in policies] == [
        "returns within 30 days",
        "no returns or exchanges",
    ]


def test_an_unexpected_envelope_reads_as_empty_rather_than_raising() -> None:
    """ "No sections" and "a shape we did not expect" get the same treatment,
    because `setup`'s response to both is to ask."""
    assert _client(Recorder({"unexpected": True})).shop_sections(1) == []
