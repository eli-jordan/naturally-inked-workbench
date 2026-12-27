from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from etsy_listings.core.config.description import DescriptionConfig
from etsy_listings.core.config.errors import ConfigLoadError
from etsy_listings.core.config.listing import EMPTY_DRAFT, EtsyListingConfig, Listing
from etsy_listings.core.config.money import Money
from etsy_listings.core.config.pricing_plan import PricingPlan

THUMB = {"id": "flat-lay-01-black", "template": "flat-lay-01", "colour": "black"}
FEATURED = "common-media/size-guide.mp4"
SECOND = "./close-up.mov"
BASE: dict[str, object] = {
    "garment_profile": "comfort-colors-1717",
    "design": {"default": "designs/take-a-hike.png"},
    "colors": ["black"],
    "brief": "test brief",
    "prices": {"S": "349 NOK"},
    "media": [THUMB],
}


def _load(**fields: object) -> Listing:
    """``BASE`` with ``fields`` over it, validated in NOK."""
    return Listing.model_validate({**BASE, **fields}, context={"currency": "NOK"})


def _without(*keys: str, **fields: object) -> Listing:
    """``BASE`` without ``keys``, with ``fields`` over it."""
    kept = {key: value for key, value in BASE.items() if key not in keys}
    return Listing.model_validate({**kept, **fields}, context={"currency": "NOK"})


def _images(count: int) -> list[str]:
    return [f"common-media/{i}.png" for i in range(count)]


def test_loads_valid_listing(workspace_root: Path) -> None:
    path = workspace_root / "listings" / "take-a-hike" / "listing.yaml"
    listing = Listing.load(path, currency="NOK")
    assert listing.garment_profile == "comfort-colors-1717"
    assert listing.resolved_price("black", "XL") == Money.parse("359 NOK")


def test_a_file_that_is_missing_or_does_not_validate_is_named(tmp_path: Path) -> None:
    path = tmp_path / "listing.yaml"
    with pytest.raises(ConfigLoadError, match="not found"):
        Listing.load(path, currency="NOK")
    path.write_text(yaml.safe_dump({**BASE, "prices": {"S": 349}}))
    with pytest.raises(ConfigLoadError) as exc_info:
        Listing.load(path, currency="NOK")
    assert str(path) in str(exc_info.value)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("design", {"default": "designs/take-a-hike.png"}),
        ("design", {"on-light": "designs/dark-ink.png", "on-dark": "designs/light-ink.png"}),
        # The editor saves each choice as it is made, so even a pair with
        # nothing chosen yet survives a reload (spec: *A partial light/dark pair*).
        ("design", {"on-light": None, "on-dark": None}),
        ("design", {"default": "designs/a.png", "black": "designs/b.png"}),
        ("printify_placement", {"default": {"x": 0.5, "y": 0.4, "scale": 0.85}}),
        # A listing that never mentions these inherits them from `shop.yaml`'s
        # `listing_defaults` (decision 2).
        (
            "etsy",
            {
                "section": "Retro Tees",
                "shipping_profile": "NOK heavy tee",
                "variation_images": "flat-lay-01",
            },
        ),
        ("etsy", {"description": {"lead": "A relaxed tee.", "text": "Printed to order."}}),
        ("etsy", {"description": {"lead": "", "ref": "common-copy/comfort-colors.md"}}),
        ("lifecycle", "retired"),
        ("lifecycle", "deleted"),
        ("lifecycle", "renew"),
        ("media", [{"id": "colour-chart-01", "template": "colour-chart-01"}]),
        ("media", [{**THUMB, "layers": "./layers/flat-lay-01-black.yaml"}]),
        ("media", [THUMB, "common-media/sizing-chart.png"]),
        ("media", [THUMB, FEATURED, "common-media/care.png"]),
        ("media", [THUMB, FEATURED, SECOND]),
        ("media", [THUMB, FEATURED, *_images(5), SECOND]),
        # Twenty images and two videos are both within their own caps.
        ("media", [THUMB, FEATURED, *_images(19), SECOND]),
    ],
)
def test_a_well_formed_field_is_kept_as_written(field: str, value: object) -> None:
    kept = _load(**{field: value}).model_dump(mode="json", exclude_unset=True)
    assert kept[field] == value


def test_listing_fields_are_kept_in_order_by_name() -> None:
    fields = {
        "tagline": {"label": "Tagline", "kind": "text", "value": "Long live {listing.name}"},
        "accent": {"label": "Accent", "kind": "colour", "value": "#7a4fd6"},
    }
    listing = _load(fields=fields)
    assert list(listing.fields) == ["tagline", "accent"]
    assert listing.fields["accent"].kind == "colour"


def test_what_a_listing_leaves_out_is_unset_and_empty() -> None:
    """Working listings carry no `lifecycle` value: the table already has a
    Status column. Title, tags and description are ordinary empty values, not a
    literal the editor has to special-case."""
    listing = _without("design")
    assert (listing.design, listing.fields) == ({}, {})
    assert (listing.lifecycle, listing.pricing_plan) == (None, None)
    assert "layers" not in listing.model_dump()["media"][0]
    etsy = EtsyListingConfig()
    assert (etsy.title, etsy.tags, etsy.description) == ("", [], DescriptionConfig())
    assert (etsy.section, etsy.shipping_profile, etsy.variation_images) == (None, None, None)


def test_an_empty_draft_is_an_ordinary_listing_with_nothing_chosen() -> None:
    """ADR-0043: incompleteness is not a validation failure, so there is no
    separate draft rule and nothing for one to waive. The banner says what is
    missing, and the stages refuse to deploy it."""
    draft = Listing.empty_draft(currency="NOK")
    assert draft == Listing.model_validate(EMPTY_DRAFT, context={"currency": "NOK"})
    assert (draft.garment_profile, draft.design, draft.colors, draft.media) == ("", {}, [], [])
    assert (draft.pricing_plan, draft.prices) == (None, {})
    assert (draft.etsy.title, draft.etsy.description) == ("", DescriptionConfig())


@pytest.mark.parametrize(
    ("design", "message"),
    [
        (
            {"default": "designs/a.png", "on-dark": "designs/b.png"},
            "default cannot be combined with on-light or on-dark",
        ),
        ({"default": None}, "design.default has no file"),
        ({"on-dark": "designs/b.png", "black": None}, "design.black has no file"),
        ({"on-dark": ""}, "design.on-dark has no file"),
        (
            {"default": "designs/a.png", "ivory": "designs/b.png"},
            "design.ivory is not a colour this listing sells",
        ),
        ({"black": "designs/b.png"}, "no base design"),
    ],
)
def test_a_malformed_design_map_is_a_field_error(design: object, message: str) -> None:
    """Malformed rather than incomplete (spec: *Saving, blockers and
    warnings*): each refuses the write, against the ``design`` field, so the
    editor can show it inline."""
    with pytest.raises(ValidationError) as exc:
        _load(design=design)
    [error] = exc.value.errors()
    assert error["loc"] == ("design",)
    assert message in error["msg"]


@pytest.mark.parametrize(
    ("fields", "loc", "message"),
    [
        ({"prices": {"S": 349}}, ("prices", "S"), "price 349 is a bare number with no currency"),
        (
            {"prices": {"S": "349 USD"}},
            (),
            "prices.S: price is in USD, but this workspace's currency is NOK",
        ),
        (
            {"colors": ["black", "ice-blue"], "price_overrides": {"ice-blue": {"XXL": "379 USD"}}},
            (),
            "price_overrides.ice-blue.XXL: price is in USD",
        ),
        (
            {"price_overrides": {"ivory": {"S": "349 NOK"}}},
            (),
            "price_overrides has an entry for 'ivory', which is not in colors",
        ),
        (
            {"media": [{**THUMB, "colour": "ivory"}]},
            (),
            "media references colour 'ivory', which is not in colors",
        ),
        ({"media": _images(21)}, (), "21 images, over Etsy's 20-image limit"),
        ({"media": [THUMB, "common-media/size-guide.gif"]}, (), "common-media/size-guide.gif"),
        ({"media": [FEATURED, THUMB]}, (), "position 1 is the thumbnail"),
        ({"media": [FEATURED]}, (), "position 1 is the thumbnail"),
        (
            {"media": [THUMB, "common-media/care.png", FEATURED]},
            (),
            f"media has a video ({FEATURED}) but position 2 is not one",
        ),
        (
            {"media": [THUMB, FEATURED, SECOND, "./third.mp4"]},
            (),
            "3 videos, over Etsy's 2-video limit",
        ),
        ({"etsy": {"title": "x" * 141}}, ("etsy",), "over Etsy's 140-character limit"),
        ({"etsy": {"tags": [f"tag{i}" for i in range(14)]}}, ("etsy",), "13-tag limit"),
        (
            {"etsy": {"description": {"text": "inline", "ref": "common-copy/x.md"}}},
            ("etsy", "description"),
            "text and ref must not both be set",
        ),
        # Un-retire is deleting the key, not writing `active`.
        ({"lifecycle": "active"}, ("lifecycle",), "'retired', 'deleted' or 'renew'"),
        (
            {"printify_placement": {"on-dark": {"x": 0.5, "y": 0.4, "scale": 0.85}}},
            ("printify_placement",),
            "printify_placement.on-dark names no design",
        ),
        (
            {"printify_placement": {"default": {"x": 0.5, "y": 0.4, "scale": 0}}},
            ("printify_placement", "default", "scale"),
            "greater than 0",
        ),
        # `{listing.field.a.b}` could not tell the name from a path.
        (
            {"fields": {"a.b": {"label": "A", "kind": "text", "value": ""}}},
            ("fields", "a.b", "[key]"),
            "should match pattern",
        ),
    ],
)
def test_an_incomplete_listing_still_cannot_contradict_itself(
    fields: dict[str, object], loc: tuple[str, ...], message: str
) -> None:
    """The line ADR-0043 draws: *incomplete* is fine, *malformed* is not.

    Every case here is a field somebody filled in that breaks a rule of its own
    or disagrees with another one. Those are what the editor shows inline
    against the field that caused them, and they still refuse the write.
    """
    with pytest.raises(ValidationError) as exc:
        _load(**fields)
    [error] = exc.value.errors()
    assert error["loc"] == loc
    assert message in error["msg"]


# --- pricing plans: prices becomes optional, resolved_price gains a fallback tier ---


def test_a_listing_with_neither_pricing_plan_nor_prices_still_parses() -> None:
    """ADR-0043: this model stopped owning the price-source refusal. It is a
    `listing_validation.check_price_source` block issue and a
    `gates.check_price_source` refusal -- the same two places every other
    incompleteness is reported from -- so the file is written and the deploy
    is what stops."""
    listing = _without("prices")
    assert listing.pricing_plan is None
    assert listing.prices == {}


PLAN = PricingPlan(garment_profile="comfort-colors-1717", prices={"S": Money.parse("100 NOK")})
PLANNED = _without("prices", pricing_plan="pricing-plans/launch-low.yaml")
"""A listing priced by a pricing plan alone."""


def test_a_pricing_plan_reference_alone_leaves_prices_empty() -> None:
    assert PLANNED.pricing_plan == "pricing-plans/launch-low.yaml"
    assert PLANNED.prices == {}


@pytest.mark.parametrize(
    ("listing", "plan", "expected"),
    [
        (_load(price_overrides={"black": {"S": "300 NOK"}}), PLAN, "300 NOK"),
        (_load(), PLAN, "349 NOK"),
        (PLANNED, PLAN, "100 NOK"),
        (
            PLANNED,
            PLAN.model_copy(update={"price_overrides": {"black": {"S": Money.parse("120 NOK")}}}),
            "120 NOK",
        ),
    ],
    ids=[
        "listing-override-beats-everything",
        "listing-price-beats-the-plan",
        "plan-when-the-listing-has-none",
        "the-plans-own-colour-override",
    ],
)
def test_resolved_price_takes_the_first_tier_that_names_the_size(
    listing: Listing, plan: PricingPlan, expected: str
) -> None:
    assert listing.resolved_price("black", "S", pricing_plan=plan) == Money.parse(expected)


def test_resolved_price_raises_when_nothing_covers_the_size() -> None:
    with pytest.raises(KeyError):
        PLANNED.resolved_price("black", "XXXL", pricing_plan=PLAN)
    with pytest.raises(KeyError):
        _load().resolved_price("black", "XXXL")
