"""The product stage's applied document: the bytes ``canonical_hash`` hashes, so a change in what
it dumps re-applies every product in the workspace."""

from __future__ import annotations

from pathlib import Path

import pytest

from etsy_listings.core.config.printify_placement import PrintifyPlacement
from etsy_listings.core.engine.stage import StageBlockedError
from etsy_listings.core.engine.stages.product_document import (
    AppliedProduct,
    ArtworkGroup,
    PricedVariant,
    PrintifyProductDesired,
    check_garment_unchanged,
)

VARIANTS = (
    PricedVariant(id=1, colour_slug="ivory", size="S", price=37900),
    PricedVariant(id=2, colour_slug="black", size="S", price=34900),
    PricedVariant(id=3, colour_slug="black", size="M", price=34900),
)
GROUPS = (
    ArtworkGroup(colours=("ivory",), design=Path("l.png"), design_hash="sha256:l"),
    ArtworkGroup(colours=("black",), design=Path("d.png"), design_hash="sha256:d"),
)
CENTRED = {"x": 0.5, "y": 0.5, "scale": 1.0, "angle": 0}
DOCUMENT = {
    "title": "Take A Hike Tee",
    "description": "A retro sunset.",
    "blueprint_id": 706,
    "print_provider_id": 29,
    "position": "front",
    "variants": [
        {"id": 1, "price": 37900, "colour_slug": "ivory"},
        {"id": 2, "price": 34900, "colour_slug": "black"},
        {"id": 3, "price": 34900, "colour_slug": "black"},
    ],
    "print_areas": [
        {"design_hash": "sha256:d", "variant_ids": [2, 3], "placement": CENTRED},
        {"design_hash": "sha256:l", "variant_ids": [1], "placement": CENTRED},
    ],
}
"""Written out: derived the way the code derives it, any shape at all would pass."""


def _applied(step: int = 1, placements: dict[str, PrintifyPlacement] | None = None) -> object:
    """The document of a listing that wrote its colours in order, or with ``step=-1`` reversed."""
    desired = PrintifyProductDesired(
        title="Take A Hike Tee",
        description="A retro sunset.",
        blueprint_id=706,
        print_provider_id=29,
        position="front",
        variants=VARIANTS[::step],
        groups=GROUPS[::step],
    )
    return desired.applied(placements).model_dump(mode="json")


def test_the_document_does_not_depend_on_the_order_the_colours_were_written_in() -> None:
    assert _applied() == DOCUMENT
    assert _applied(step=-1) == DOCUMENT


def test_an_older_lockfile_reads_the_same_so_an_upgrade_applies_nothing() -> None:
    """Before ADR-0053 an area named its ``artwork``; before ADR-0062 every design was sent
    centred and none said so."""
    old_areas = [
        {"artwork": "default", "design_hash": "sha256:d", "variant_ids": [2, 3]},
        {"artwork": "light", "design_hash": "sha256:l", "variant_ids": [1]},
    ]

    decoded = AppliedProduct.model_validate(DOCUMENT | {"print_areas": old_areas})

    assert decoded.model_dump(mode="json") == DOCUMENT


def test_the_placement_sent_for_a_design_is_recorded_on_its_area() -> None:
    sent = {"x": 0.5, "y": 0.4, "scale": 0.8, "angle": 0}

    document = _applied(placements={"sha256:l": PrintifyPlacement.model_validate(sent)})

    dark, light = DOCUMENT["print_areas"]
    assert document == DOCUMENT | {"print_areas": [dark, light | {"placement": sent}]}


def test_moving_a_product_to_another_garment_is_refused_naming_each_change() -> None:
    """Printify answers 200 to either change and makes neither."""
    applied = AppliedProduct.model_validate(DOCUMENT)
    check_garment_unchanged(applied, blueprint_id=706, print_provider_id=29)
    with pytest.raises(StageBlockedError):
        check_garment_unchanged(applied, blueprint_id=706, print_provider_id=99)

    with pytest.raises(StageBlockedError, match="Start a new listing") as refused:
        check_garment_unchanged(applied, blueprint_id=6, print_provider_id=99)
    assert "blueprint 706 -> 6, print provider 29 -> 99" in str(refused.value)
