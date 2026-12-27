"""Contract layer for the Printify catalog client: payload shape and auth, driven
through real ``httpx`` with a mock transport standing in for the network
(ADR-0010's "cassette" job -- a fake would tell us nothing about the wire format
or the headers that actually go out).

The reason this file exists: Printify's catalog endpoints are *not*
unauthenticated, contrary to what the catalog client used to claim. Every
``/v1/catalog/*.json`` call needs a personal access token with the
``catalog.read`` scope, so a token-less client gets a bare 401 and ``new``
falls over before it can prompt for anything. Refusals, retries and the lazy token are
the shared transport's, in ``test_printify_shops_http.py``.
"""

from __future__ import annotations

from etsy_listings.core.clients.printify import CatalogClient

from tests.support.http import Recorder, recorded, transport

BLUEPRINTS_PAYLOAD = [
    {"id": 6, "title": "Comfort Colors 1717", "brand": "Comfort Colors", "model": "1717"},
]
PROVIDERS_PAYLOAD = [{"id": 29, "title": "Monster Digital"}]
VARIANTS_PAYLOAD = recorded("printify-variants")
"""Transcribed from a real response (blueprint 706 / provider 29), not invented. An
earlier fixture put `placeholders` at the top level, which Printify does not, and that
fiction is what let a profile ship with no print area at all: every layer above agreed
with the fixture and none of them agreed with the API. A contract fixture that is not a
transcript is worse than no contract test."""


def _client(handler) -> CatalogClient:
    return CatalogClient(transport(handler))


def test_every_catalog_request_carries_the_bearer_token_to_its_documented_path() -> None:
    """The bug: no Authorization header at all, so Printify answers 401."""
    seen = Recorder(BLUEPRINTS_PAYLOAD, PROVIDERS_PAYLOAD, VARIANTS_PAYLOAD, SHIPPING_PAYLOAD)

    client = _client(seen)
    blueprints = client.blueprints()
    providers = client.print_providers(6)
    client.variants(6, 29)
    client.shipping(6, 29)

    assert [(b.id, b.title) for b in blueprints] == [(6, "Comfort Colors 1717")]
    assert [(p.id, p.title) for p in providers] == [(29, "Monster Digital")]
    assert [r.headers.get("authorization") for r in seen.requests] == ["Bearer test-token"] * 4
    assert [r.url.path.removeprefix("/v1/catalog") for r in seen.requests] == [
        "/blueprints.json",
        "/blueprints/6/print_providers.json",
        "/blueprints/6/print_providers/29/variants.json",
        "/blueprints/6/print_providers/29/shipping.json",
    ]


def test_placeholders_are_read_from_inside_each_variant() -> None:
    """The bug: they were read from a top-level `placeholders` key that the
    response does not have, so every set came back with none and `new` died
    with "has no 'front' placeholder. Available: (none)"."""
    variant_set = _client(Recorder(VARIANTS_PAYLOAD)).variants(6, 29)

    assert "placeholders" not in VARIANTS_PAYLOAD  # the key it used to look for
    assert variant_set.colors == ["Black"]
    assert sorted(variant_set.positions()) == ["back", "front"]
    assert [(v.id, len(v.placeholders)) for v in variant_set.variants] == [(1, 2), (2, 2)]
    fronts = {
        v.id: [(p.width, p.height) for p in v.placeholders if p.position == "front"]
        for v in variant_set.variants
    }
    assert fronts == {1: [(3461, 3955)], 2: [(4200, 4800)]}, "which wins is test_catalog.py's"


SHIPPING_PAYLOAD = {
    "handling_time": {"value": 10, "unit": "day"},
    "profiles": [
        {
            "variant_ids": [1, 2],
            "first_item": {"currency": "USD", "cost": 500},
            "additional_items": {"currency": "USD", "cost": 200},
            "countries": ["US"],
        }
    ],
}


def test_shipping_decodes_profiles_and_ignores_unknown_fields() -> None:
    """`handling_time`/`countries` are in the real payload and mean nothing
    here -- a third-party payload grows fields, decoding must not break."""
    rates = _client(Recorder(SHIPPING_PAYLOAD)).shipping(6, 29)

    assert rates.first_item_cost_cents(1) == 500
    assert rates.first_item_cost_cents(2) == 500
    assert rates.first_item_cost_cents(999) is None


def test_every_print_provider_comes_from_the_catalog_wide_list() -> None:
    """The Admin page's preferred provider offers the whole catalog, not one
    blueprint's providers (Admin plan, *Shop*). Printify's own documented
    shape; `location` is extra detail the model ignores."""
    seen = Recorder(
        [
            {"id": 29, "title": "Monster Digital", "location": {"country": "US"}},
            {"id": 99, "title": "Printify Choice"},
        ]
    )

    providers = _client(seen).all_print_providers()

    assert [r.url.path for r in seen.requests] == ["/v1/catalog/print_providers.json"]
    assert [(p.id, p.title) for p in providers] == [
        (29, "Monster Digital"),
        (99, "Printify Choice"),
    ]
