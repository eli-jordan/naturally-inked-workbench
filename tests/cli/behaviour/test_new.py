"""`new`, walked end to end on the backend a cygwin pty actually gets.

The plain-`input()` selector, not the prompt double: the wizard's *sequencing*
is what `tests/cli/behaviour/test_new_picker.py` covers through `scripted`, and
what this file adds is that the whole thing survives the one backend that has
to keep working when neither fzf nor prompt_toolkit can run (CLAUDE.md, "the
cygwin pty is not a Windows console").
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from etsy_listings.cli import prompts
from etsy_listings.cli.new import run_new
from etsy_listings.core.clients import fx_rate
from etsy_listings.core.clients.fx_rate import FxRate
from etsy_listings.core.clients.printify import unofficial_variant_costs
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
from etsy_listings.core.config.listing import Listing
from etsy_listings.core.config.money import Money
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.cli_host import ScriptedCliHost
from tests.support.doubles import replies
from tests.support.scripted import Scripted

GILDAN_TEE = Blueprint(id=12, title="Unisex Heavy Cotton Tee", brand="Gildan", model="5000")
FRONT = (PrintAreaPlaceholder(position="front", width=4500, height=5400),)
VARIANTS = tuple(
    Variant(
        id=variant_id,
        title=f"Black / {size}",
        options=VariantOptions(color="Black", size=size),
        placeholders=FRONT,
    )
    for variant_id, size in ((1, "S"), (2, "M"))
)
SHIPPING = ShippingProfile(
    variant_ids=(1, 2),
    first_item=ShippingCost(currency="USD", cost=500),
    additional_items=ShippingCost(currency="USD", cost=200),
)


def _new(workspace_root: Path, design: str) -> None:
    """`new` against one blueprint, one provider, one colour in two sizes --
    enough to walk it end to end without a network. The shipping rates are there
    because the pricing-plan picker's "create new" flow always asks for them, and
    the fake raises on an unfixtured key rather than degrading, unlike the real
    fail-soft cost/FX fetches."""
    offer = (GILDAN_TEE.id, 29)
    catalog = FakeCatalogClient(
        [GILDAN_TEE],
        {GILDAN_TEE.id: [PrintProvider(id=29, title="Monster Digital")]},
        {offer: VariantSet(variants=VARIANTS)},
        {offer: ShippingRates(profiles=(SHIPPING,))},
    )
    run_new(Workspace.discover(root_override=workspace_root), catalog, design, "tshirt")


def _listing(workspace_root: Path, design: str) -> Listing:
    path = workspace_root / "listings" / design / "listing.yaml"
    return Listing.load(path, currency="NOK")


@pytest.fixture(autouse=True)
def _no_live_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    """The "create new pricing plan" flow always calls the undocumented cost
    endpoint and a live FX API -- neither may run in a test. Both are
    fail-soft by design, so stubbing them to "no data" still produces a
    usable (all-zero-price) plan, matching the flow's own guarantees."""
    monkeypatch.setattr(unofficial_variant_costs, "fetch_variant_costs", lambda *a, **k: {})
    monkeypatch.setattr(fx_rate, "fetch_usd_to", lambda *a, **k: None)


NEW_WIZARD: dict[str, object] = {
    "Garment": "Gildan",
    "Print provider": "Monster Digital",
    "Mockup template set": "flat-lay-01",
    "Pricing plan": "create a new",
    "Pricing plan name": "launch-low",
}
"""Answers to every question `new` asks on its main path, keyed by what it
asked rather than by when.

Not listed, because it is not on that path: `Design`, asked only when no
design name was given. A test that wants it adds its own key. Light-vs-dark
artwork tone is never asked by `new` at all -- it is a hand-edit to the
generated garment profile (docs/features/multi-placement-rendering-20260903/spec.md).

The two pricing keys look ambiguous and are not: a fragment that is the whole
question wins outright, and otherwise the longest match does, so "Pricing plan
name:" takes the second and the bare "Pricing plan" picker takes the first.
See ``tests/support/scripted.py``.
"""


def _ordinal(rows: list[str], wanted: str) -> str:
    """``wanted``'s answer in the plain-input backend: its 1-based position.

    Derived rather than written down. A literal ``"2"`` means `flat-lay-01`
    only while it happens to be second in the fixture workspace's template
    list; add a template and every later reply shifts by one, so the run
    answers questions it was never meant to and fails somewhere that has
    nothing to do with the cause.
    """
    return str(rows.index(wanted) + 1)


def test_new_runs_end_to_end_through_the_plain_input_backend(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The one test that drives `new` through a prompt *backend*.

    Everything below answers `prompts.choose`/`text`/`confirm` directly, which
    is the seam for what `new` decides and writes. This one goes the whole way
    down: no fzf, no prompt_toolkit, so every question is a numbered list read
    off `input()` -- the path every cygwin session takes, and the reason the
    fallback exists at all. Answers are positions here because positions are
    genuinely that backend's interface.
    """
    workspace = Workspace.discover(root_override=workspace_root)
    typed = replies(
        [
            "1",  # Garment -- the fake catalog offers exactly one
            "1",  # Print provider -- likewise
            _ordinal(workspace.template_names(), "flat-lay-01"),
            "1",  # Pricing plan -- none on disk, so row 1 is "create a new"
            "launch-low",  # ...and its name
        ]
    )
    # This machine, minus fzf and prompt_toolkit: `new` never passes a host.
    plain = prompts.PromptHost(
        commands=ScriptedCliHost(), prompt_toolkit=lambda: False, read_line=typed
    )
    monkeypatch.setattr(prompts, "LOCAL_PROMPT_HOST", plain)

    _new(workspace_root, "brand-new-design")

    listing = workspace_root / "listings" / "brand-new-design" / "listing.yaml"
    assert listing.is_file()
    written = yaml.safe_load(listing.read_text(encoding="utf-8"))
    assert written["design"] == {"default": "designs/brand-new-design.png"}
    # Every colour starts off, so the colour-matrix flat-lay-01 has no colour to photograph.
    assert (written["colors"], written["media"]) == ([], [])
    assert "starts with every colour off" in capsys.readouterr().out
    assert (workspace_root / "garment-profiles" / "gildan-5000.yaml").is_file()
    assert (workspace_root / "pricing-plans" / "launch-low.yaml").is_file()


def test_new_prices_a_listing_for_a_single_kind_template(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch, scripted: Callable[..., Scripted]
) -> None:
    """A `single`-kind template has one output and no colour to name.
    `new` used to write one `{template, colour}` entry per colour regardless of
    kind, which is not a listing the renderer accepts. With costs to work from,
    the pricing plan it creates carries a real price and is the one the listing
    names."""
    monkeypatch.setattr(
        unofficial_variant_costs, "fetch_variant_costs", lambda *a, **k: {1: 1000, 2: 1000}
    )
    fixed_rate = FxRate(rate=Decimal(10), source="test", fetched_at=datetime.now(UTC))
    monkeypatch.setattr(fx_rate, "fetch_usd_to", lambda *a, **k: fixed_rate)
    template = workspace_root / "mockup-templates" / "lifestyle-01" / "template.yaml"
    template.parent.mkdir()
    template.write_text(SINGLE_KIND_TEMPLATE, encoding="utf-8")
    scripted(NEW_WIZARD | {"Mockup template set": "lifestyle-01"})

    _new(workspace_root, "single-kind-design")

    listing = _listing(workspace_root, "single-kind-design")
    assert listing.colors == []
    assert [(entry.template, entry.colour) for entry in listing.media] == [("lifestyle-01", None)]
    assert listing.pricing_plan == "pricing-plans/launch-low.yaml"
    workspace = Workspace.discover(root_override=workspace_root)
    plan = workspace.load_pricing_plan(workspace_root / listing.pricing_plan)
    assert plan.garment_profile == "gildan-5000"
    assert set(plan.prices) == {"S", "M"}
    assert Money.parse("0 NOK") not in plan.prices.values()


def test_new_offers_an_existing_compatible_pricing_plan(
    workspace_root: Path, scripted: Callable[..., Scripted]
) -> None:
    """A plan already on disk for this garment profile is picked straight
    from the list -- the wizard only needs to create one when none exist."""
    existing = workspace_root / "pricing-plans" / "existing.yaml"
    existing.parent.mkdir()
    existing.write_text(
        "garment_profile: gildan-5000\nprices:\n  S: 100 NOK\n  M: 100 NOK\n", encoding="utf-8"
    )
    script = scripted({**NEW_WIZARD, "Pricing plan": "existing"})

    _new(workspace_root, "reuses-a-plan")

    listing = _listing(workspace_root, "reuses-a-plan")
    assert listing.pricing_plan == "pricing-plans/existing.yaml"
    assert list(existing.parent.iterdir()) == [existing], "nothing new was written"
    # It was offered as a *compatible* plan, marked and sorted above the
    # create-new row -- which is what makes reusing it the obvious answer.
    assert script.rows_for("Pricing plan")[0].endswith("existing")
    assert "Pricing plan name:" not in script.asked, "it never reached the create-new branch"


@pytest.mark.parametrize("question", ["Garment", "Pricing plan"])
def test_cancelling_a_picker_stops_new(
    workspace_root: Path, scripted: Callable[..., Scripted], question: str
) -> None:
    scripted({**NEW_WIZARD, question: None})

    with pytest.raises(prompts.Cancelled):
        _new(workspace_root, "cancelled")

    assert not (workspace_root / "listings" / "cancelled").exists()


SINGLE_KIND_TEMPLATE = """kind: single
colour: white
bounding_box:
- x: 10.0
  y: 10.0
- x: 90.0
  y: 10.0
- x: 90.0
  y: 90.0
- x: 10.0
  y: 90.0
renderer:
  type: photo-warp
  config: {}
"""
