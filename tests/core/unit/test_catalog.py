from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from etsy_listings.core.clients.printify.cache import CachedCatalogClient
from etsy_listings.core.clients.printify.fakes import FakeCatalogClient
from etsy_listings.core.clients.printify.models import (
    Blueprint,
    PrintAreaPlaceholder,
    PrintProvider,
    ShippingCost,
    ShippingProfile,
    ShippingRates,
    Variant,
    VariantOptions,
    VariantSet,
)
from etsy_listings.core.clients.printify.resolve import (
    AmbiguousBlueprintError,
    CatalogResolutionError,
    resolve_blueprint,
    resolve_print_provider,
)
from etsy_listings.core.workspace import Workspace
from etsy_listings.core.workspace.sqlite import (
    WorkspaceDb,
    cache_db,
    cache_db_at,
    close_workspace_dbs,
)

BLUEPRINTS = [
    # Titles as Printify really returns them: generic, and shared between
    # brands. That is exactly why they are not what resolution matches on.
    Blueprint(id=6, title="Unisex Garment-Dyed T-shirt", brand="Comfort Colors", model="1717"),
    Blueprint(id=12, title="Unisex Heavy Cotton Tee", brand="Gildan", model="5000"),
]
PROVIDERS = {6: [PrintProvider(id=29, title="Monster Digital")]}
FRONT = (PrintAreaPlaceholder(position="front", width=4500, height=5400),)
VARIANTS = {
    (6, 29): VariantSet(
        variants=(
            Variant(
                id=1,
                title="Black / S",
                options=VariantOptions(color="Black", size="S"),
                placeholders=FRONT,
            ),
            Variant(
                id=2,
                title="Blue Jean / S",
                options=VariantOptions(color="Blue Jean", size="S"),
                placeholders=FRONT,
            ),
        ),
    )
}


SHIPPING = {
    (6, 29): ShippingRates(
        profiles=(
            ShippingProfile(
                variant_ids=(1, 2),
                first_item=ShippingCost(currency="USD", cost=500),
                additional_items=ShippingCost(currency="USD", cost=200),
            ),
        )
    )
}


@pytest.mark.parametrize(
    ("brand", "model", "catalog_brand"),
    [
        ("Comfort Colors", "1717", "Comfort Colors"),
        ("Comfort Colors®", "1717", "Comfort Colors"),  # the catalog's own spelling
        ("comfort colors", "1717", "Comfort Colors"),  # a hand-written profile
        ("  Comfort   Colors  ", " 1717 ", "Comfort Colors"),  # sloppy YAML
        ("Comfort Colors®", "1717", "Comfort Colors® Print on Demand"),
        ("Comfort Colors® Print on Demand", "1717", "Comfort Colors"),
    ],
)
def test_a_blueprint_resolves_however_its_brand_is_spelled(
    brand: str, model: str, catalog_brand: str
) -> None:
    """ADR-0005: nobody should have to type ® into a YAML file to make their
    profile resolve."""
    named = BLUEPRINTS[0].model_copy(update={"brand": catalog_brand})
    assert resolve_blueprint(brand, model, [BLUEPRINTS[1], named]).id == 6


def test_resolve_blueprint_ignores_the_title_entirely() -> None:
    retitled = [b.model_copy(update={"title": "Something Else Entirely"}) for b in BLUEPRINTS]
    assert resolve_blueprint("Comfort Colors", "1717", retitled).id == 6


def test_catalog_resolution_error_does_not_dump_the_entire_catalog() -> None:
    names = [f"Brand {index:04d} 1717" for index in range(2_000)]
    error = CatalogResolutionError("blueprint", "Missing 1717", names)

    assert len(str(error)) < 500
    assert error.valid_names == names


def test_catalog_resolution_error_suggests_a_nearby_name_instead_of_the_first_entries() -> None:
    names = [f"Other Brand {index:04d}" for index in range(20)]
    names.append("Comfort Colors Print on Demand 1717")

    message = str(CatalogResolutionError("blueprint", "Comfort Colors 1717", names))

    assert "Comfort Colors Print on Demand 1717" in message
    assert "16 more" in message


@pytest.mark.parametrize(
    ("brand", "model"),
    [("Other Brand", "1717"), ("Comfort Colors", "1717Y"), ("Comfort Colors Print", "1717")],
)
def test_brand_alias_does_not_guess_a_different_brand_or_model(brand: str, model: str) -> None:
    renamed = BLUEPRINTS[0].model_copy(update={"brand": "Comfort Colors® Print on Demand"})

    with pytest.raises(CatalogResolutionError):
        resolve_blueprint(brand, model, [renamed])


def test_resolve_blueprint_unknown_lists_the_brand_model_pairs() -> None:
    """Listed as pairs, not titles: a list of titles cannot be pasted into a
    `blueprint:` block."""
    with pytest.raises(CatalogResolutionError) as exc_info:
        resolve_blueprint("Nope", "0000", BLUEPRINTS)
    message = str(exc_info.value)
    assert "Comfort Colors 1717" in message
    assert "Gildan 5000" in message


@pytest.mark.parametrize("brand", ["Comfort Colors", "Comfort Colors® Print on Demand"])
def test_two_blueprints_sharing_brand_and_model_is_an_error_not_a_guess(brand: str) -> None:
    twin = BLUEPRINTS[0].model_copy(
        update={"id": 999, "title": "A Different Shirt", "brand": brand}
    )
    with pytest.raises(AmbiguousBlueprintError) as exc_info:
        resolve_blueprint("Comfort Colors", "1717", [*BLUEPRINTS, twin])
    assert "A Different Shirt" in str(exc_info.value)
    assert "999" in str(exc_info.value)


def test_resolve_print_provider_unknown_lists_valid_names() -> None:
    with pytest.raises(CatalogResolutionError) as exc_info:
        resolve_print_provider("Nonexistent Printer", PROVIDERS[6])
    assert "Monster Digital" in str(exc_info.value)


def test_variant_set_colors_deduplicates_in_order() -> None:
    variant_set = VARIANTS[(6, 29)]
    assert variant_set.colors == ["Black", "Blue Jean"]


def test_variant_set_placeholder_lookup() -> None:
    variant_set = VARIANTS[(6, 29)]
    assert variant_set.placeholder("front") is not None
    assert variant_set.placeholder("back") is None


def _sized(variant_id: int, *placeholders: tuple[str, int, int]) -> Variant:
    return Variant(
        id=variant_id,
        title=f"Black / {variant_id}",
        options=VariantOptions(color="Black", size=str(variant_id)),
        placeholders=tuple(
            PrintAreaPlaceholder(position=p, width=w, height=h) for p, w, h in placeholders
        ),
    )


SMALL_FRONT = ("front", 3461, 3955)
LARGE_FRONT = ("front", 4200, 4800)
LARGER_BACK = ("back", 5000, 6000)


@pytest.mark.parametrize(
    "small_first", [True, False], ids=["small-sizes-first", "large-sizes-first"]
)
def test_the_largest_print_area_wins_when_sizes_differ(*, small_first: bool) -> None:
    """Print areas differ per garment size and a profile carries exactly one,
    so `new` records the largest: art sized for the 3XL panel still covers the
    S panel, and the reverse prints soft where it matters most. Real 1717 /
    Monster Digital sizes; a larger panel at another position does not count."""
    variants = [
        _sized(1, SMALL_FRONT, LARGER_BACK),
        _sized(2, SMALL_FRONT),
        _sized(3, LARGE_FRONT),
    ]
    variant_set = VariantSet(variants=tuple(variants if small_first else reversed(variants)))

    front = variant_set.placeholder("front")

    assert front is not None
    assert (front.width, front.height) == (4200, 4800)
    assert [(p.width, p.height) for p in variant_set.placeholder_sizes("front")] == [
        (4200, 4800),
        (3461, 3955),
    ], "distinct sizes, largest first"


@pytest.fixture
def db(tmp_path: Path) -> WorkspaceDb:
    return cache_db_at(tmp_path / "cache.db")


class CountingCatalog(FakeCatalogClient):
    """The fake catalog, noting each question that reached it."""

    def __init__(self) -> None:
        super().__init__(BLUEPRINTS, PROVIDERS, VARIANTS, SHIPPING)
        self.asked: list[str] = []

    def blueprints(self) -> list[Blueprint]:
        self.asked.append("blueprints")
        return super().blueprints()

    def print_providers(self, blueprint_id: int) -> list[PrintProvider]:
        self.asked.append(f"providers:{blueprint_id}")
        return super().print_providers(blueprint_id)

    def all_print_providers(self) -> list[PrintProvider]:
        self.asked.append("all")
        return super().all_print_providers()

    def variants(self, blueprint_id: int, provider_id: int) -> VariantSet:
        self.asked.append(f"variants:{blueprint_id}:{provider_id}")
        return super().variants(blueprint_id, provider_id)

    def shipping(self, blueprint_id: int, provider_id: int) -> ShippingRates:
        self.asked.append(f"shipping:{blueprint_id}:{provider_id}")
        return super().shipping(blueprint_id, provider_id)


def test_every_catalog_answer_is_kept_in_the_workspace_cache_db_until_it_is_stale(
    workspace: Workspace,
) -> None:
    clock = {"t": 1000.0}
    inner = CountingCatalog()

    def ask_everything() -> None:
        ttl = timedelta(seconds=10)
        cached = CachedCatalogClient(inner, cache_db(workspace), ttl=ttl, clock=lambda: clock["t"])
        assert cached.blueprints() == BLUEPRINTS
        assert cached.print_providers(6) == PROVIDERS[6]
        assert cached.all_print_providers() == PROVIDERS[6]
        assert cached.variants(6, 29) == VARIANTS[(6, 29)]
        assert cached.shipping(6, 29) == SHIPPING[(6, 29)]

    ask_everything()
    ask_everything()
    every_question = ["blueprints", "providers:6", "all", "variants:6:29", "shipping:6:29"]
    assert inner.asked == every_question
    assert workspace.cache_db_file().is_file()

    clock["t"] += 20
    ask_everything()
    assert inner.asked == every_question * 2


def test_an_entry_from_an_older_schema_is_ignored_not_decoded(db: WorkspaceDb) -> None:
    """Schema 1 entries recorded no print areas, and still validate: only the generation in
    their kind says they are stale."""
    with db.write() as conn:
        conn.execute(
            "INSERT INTO derived (kind, key, stamp, value) VALUES (?, ?, ?, ?)",
            ("printify-catalog-1", "variants:6:29", "1e12", '{"variants": [], "placeholders": []}'),
        )

    assert CachedCatalogClient(CountingCatalog(), db).variants(6, 29) == VARIANTS[(6, 29)]


def test_wiping_cache_db_falls_back_to_catalog_cache_miss(workspace: Workspace) -> None:
    inner = CountingCatalog()
    cached = CachedCatalogClient(inner, cache_db(workspace))
    assert cached.blueprints() == BLUEPRINTS
    close_workspace_dbs(workspace.root)
    workspace.cache_db_file().unlink()

    assert cached.blueprints() == BLUEPRINTS
    assert cached.blueprints() == BLUEPRINTS
    assert inner.asked == ["blueprints", "blueprints"]


@pytest.mark.parametrize(
    "payload",
    ["{not json", json.dumps([{"bad": "shape"}])],
    ids=["invalid-json", "wrong-shape"],
)
def test_corrupt_catalog_payload_is_a_miss_not_an_error(db: WorkspaceDb, payload: str) -> None:
    inner = CountingCatalog()
    cached = CachedCatalogClient(inner, db)
    cached.blueprints()
    with db.write() as conn:
        conn.execute("UPDATE derived SET value = ? WHERE key = 'blueprints'", (payload,))

    assert cached.blueprints() == BLUEPRINTS
    assert cached.blueprints() == BLUEPRINTS
    assert inner.asked == ["blueprints", "blueprints"]


def test_the_fake_refuses_a_shipping_question_it_has_no_answer_for() -> None:
    with pytest.raises(KeyError):
        CountingCatalog().shipping(999, 999)


def test_the_fake_lists_every_provider_once_or_the_list_it_was_given() -> None:
    monster, swift = (
        PrintProvider(id=29, title="Monster Digital"),
        PrintProvider(id=3, title="SwiftPOD"),
    )
    by_blueprint = {6: [monster], 7: [monster, swift]}
    fake = FakeCatalogClient(BLUEPRINTS, by_blueprint, VARIANTS)
    assert fake.all_print_providers() == [monster, swift]

    everyone = [PrintProvider(id=1, title="Dimona Tee")]
    told = FakeCatalogClient(BLUEPRINTS, PROVIDERS, VARIANTS, all_providers=everyone)
    assert told.all_print_providers() == everyone
