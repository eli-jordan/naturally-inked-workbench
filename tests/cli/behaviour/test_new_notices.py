"""What `new` tells the user on the way, and what it refuses before asking anything.

Subject: the notices and early refusals in ``cli.new``. The rows each picker
offers are ``test_new_picker.py``'s; the whole walk is ``test_new.py``'s.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from etsy_listings.cli import new
from etsy_listings.core.clients.printify.models import (
    PrintAreaPlaceholder,
    PrintProvider,
    Variant,
    VariantOptions,
    VariantSet,
)
from etsy_listings.core.workspace.workspace import Workspace


def _variant(variant_id: int, size: str, width: int, height: int) -> Variant:
    return Variant(
        id=variant_id,
        title=f"Black / {size}",
        options=VariantOptions(color="Black", size=size),
        placeholders=(PrintAreaPlaceholder(position="front", width=width, height=height),),
    )


def test_the_shops_preferred_print_provider_is_the_first_row(
    workspace_root: Path, scripted
) -> None:
    script = scripted({"Print provider": "Monster Digital"})
    workspace = Workspace.discover(root_override=workspace_root)
    providers = [
        PrintProvider(id=1, title="Awkward Styles"),
        PrintProvider(id=29, title="Monster Digital"),
    ]

    new._pick_provider(workspace, providers)

    assert script.rows_for("Print provider")[0] == "Monster Digital"


def test_a_print_area_that_varies_by_garment_size_is_announced(capsys) -> None:
    variants = VariantSet(
        variants=(_variant(1, "S", 3600, 4800), _variant(2, "2XL", 4500, 5400)),
    )

    new._report_print_area_choice(variants)

    out = capsys.readouterr().out
    assert "3600x4800 to 4500x5400" in out
    assert "Recording the largest" in out


@pytest.mark.parametrize(
    ("template", "kind", "classified", "said"),
    [
        (
            "lifestyle-01",
            "single",
            True,
            "lifestyle-01 is a single-kind template: one image for the listing.",
        ),
        ("flat-lay-01", "colour-matrix", True, "no images until colours are on"),
        (
            "flat-lay-01",
            "colour-matrix",
            False,
            "garment-profiles/gildan-5000.yaml classifies none of its 3 colours yet",
        ),
    ],
)
def test_every_new_listing_is_told_its_colours_start_off(
    capsys: pytest.CaptureFixture[str], template: str, kind: str, *, classified: bool, said: str
) -> None:
    new._report_starting_colours(
        template, kind, slug="gildan-5000", classified=classified, offered=3
    )

    out = capsys.readouterr().out
    assert "starts with every colour off" in out
    assert said in out
    assert ("classifies none" in out) is not classified


def test_a_design_saved_with_a_doubled_extension_is_a_warning_that_names_it(
    workspace_root: Path, capsys
) -> None:
    """Writing the listing before its artwork exists is a legitimate order, so
    a missing design only warns; a near-miss name is the likely cause."""
    (workspace_root / "designs" / "duke-java.png.png").write_bytes(b"")
    workspace = Workspace.discover(root_override=workspace_root)

    new._warn_if_design_missing(workspace, "duke-java")

    assert "Did you mean 'duke-java.png.png'?" in capsys.readouterr().out
