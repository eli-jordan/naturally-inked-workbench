"""The `new` wizard's picker rows: designs, garments and pricing plans as
the terminal lists them -- order, columns and markers. No live Printify
catalog and no terminal. The core operations behind the rows live with their
owners (test-suite quality plan, PR 9): ``tests/core/unit/test_garment_profiles.py``,
``test_listing_stubs.py``, ``test_starting_prices.py`` and ``test_workspace.py``."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from etsy_listings.cli.pickers import (
    build_blueprint_choices,
    build_design_choices,
    build_pricing_plan_choices,
)
from etsy_listings.core.application.garment_profiles import local_blueprint_keys
from etsy_listings.core.clients.printify.models import Blueprint
from etsy_listings.core.clients.printify.resolve import normalise
from etsy_listings.core.config.money import Money
from etsy_listings.core.config.pricing_plan import PricingPlan
from etsy_listings.core.workspace.workspace import Workspace


def test_build_pricing_plan_choices_marks_the_exact_profile_match(tmp_path: Path) -> None:
    matching = PricingPlan(
        garment_profile="comfort-colors-1717", prices={"S": Money.parse("100 NOK")}
    )
    other = PricingPlan(garment_profile="a-different-profile", prices={"S": Money.parse("100 NOK")})
    plans = [(tmp_path / "b-other.yaml", other), (tmp_path / "a-matching.yaml", matching)]

    choices = build_pricing_plan_choices(plans, "comfort-colors-1717")

    assert [c.marked for c in choices] == [True, False]
    assert choices[0].value.stem == "a-matching"
    assert choices[0].label.strip().endswith("a-matching")
    assert choices[1].label.startswith("  ")  # no marker for the non-matching row


def test_design_rows_are_newest_first_dated_and_say_which_have_a_listing(
    workspace_root: Path,
) -> None:
    """Newest artwork first, since a design is usually made minutes before the
    listing that ships it; ties break on the name."""
    local = datetime.now().astimezone().tzinfo
    base = datetime(2026, 3, 1, 9, 30, tzinfo=local).timestamp()
    for name, mtime in (
        ("oldest", base),
        ("newest", base + 7200),
        ("beta", base + 3600),
        ("alpha", base + 3600),
    ):
        path = workspace_root / "designs" / f"{name}.png"
        path.write_bytes(b"")
        os.utime(path, (mtime, mtime))
    workspace = Workspace.discover(root_override=workspace_root)

    # take-a-hike is the fixture's own design, checked out just now, so it
    # sorts above every backdated one.
    fixture, *rows = build_design_choices(workspace.design_files(), {"take-a-hike"})

    assert fixture.marked
    assert fixture.label.endswith("  take-a-hike  (listing exists)")
    assert [(row.label, row.marked) for row in rows] == [
        ("2026-03-01 11:30  newest", False),
        ("2026-03-01 10:30  alpha", False),
        ("2026-03-01 10:30  beta", False),
        ("2026-03-01 09:30  oldest", False),
    ]


COMFORT_TEE = Blueprint(
    id=6, title="Unisex Garment-Dyed Heavy Weight Tee", brand="Comfort Colors", model="1717"
)
GILDAN_TEE = Blueprint(id=12, title="Unisex Heavy Cotton Tee", brand="Gildan", model="5000")
GILDAN_HOODIE = Blueprint(id=99, title="Unisex Pullover Hoodie", brand="Gildan", model="18500")
GILDAN_LONG = Blueprint(id=13, title="Unisex Long Sleeve Tee", brand="Gildan", model="2400")
ALL = [COMFORT_TEE, GILDAN_HOODIE, GILDAN_TEE, GILDAN_LONG]


def test_garment_rows_are_aligned_columns_with_the_ones_used_here_first() -> None:
    """Brand and model, not an inferred garment type: "Gildan 18500" is what
    identifies a blank, and Printify supplies it rather than us guessing. Within
    a group rows sort by brand, then title. Every row puts the title at the same
    column, which is what makes the list scannable rather than ragged."""
    used = (normalise(GILDAN_HOODIE.brand), normalise(GILDAN_HOODIE.model))

    choices = build_blueprint_choices(ALL, {used}, marker="* ")

    assert choices[0].value == GILDAN_HOODIE
    assert [(choice.label, choice.marked) for choice in choices] == [
        ("*   Gildan          18500  Unisex Pullover Hoodie", True),
        ("    Comfort Colors  1717   Unisex Garment-Dyed Heavy Weight Tee", False),
        ("    Gildan          5000   Unisex Heavy Cotton Tee", False),
        ("    Gildan          2400   Unisex Long Sleeve Tee", False),
    ]
    assert build_blueprint_choices([], set()) == []


def test_a_local_key_ignores_case_and_the_trademark_sign(workspace_root: Path) -> None:
    """The catalog says "Comfort Colors®"; a hand-written garment profile says
    "Comfort Colors". The marker has to survive that, or the garment you used
    yesterday stops sorting to the top for a reason nobody can see."""
    workspace = Workspace.discover(root_override=workspace_root)
    catalog_entry = Blueprint(
        id=706, title="Unisex Garment-Dyed T-shirt", brand="Comfort Colors®", model="1717"
    )
    choices = build_blueprint_choices([catalog_entry], local_blueprint_keys(workspace))
    assert choices[0].marked is True
