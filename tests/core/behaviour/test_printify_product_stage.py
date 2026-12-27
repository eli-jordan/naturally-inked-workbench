"""The `printify_product` stage, against in-memory clients.

What is asserted is behaviour Printify actually has: the product comes back
carrying variants nobody asked for, an update merges rather than replaces, and
creating twice is not prevented by anything on the server. The fake models
those, so a stage that passes here is not passing because the fake was kind.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from etsy_listings.core.clients.printify.fakes import FakeCatalogClient, FakePrintifyClient
from etsy_listings.core.clients.printify.models import (
    PlacedImage,
    Product,
    ProductSpec,
    ProductVariant,
    Shop,
    VariantSet,
)
from etsy_listings.core.engine.change import PriceChange
from etsy_listings.core.engine.stages.printify_product import PrintifyProductStage
from etsy_listings.core.engine.stages.render import RenderStage

from tests.support.builders import (
    a_context,
    a_lock,
    edit_garment_profile,
    edit_listing,
    set_copy,
    write_design,
)
from tests.support.pipeline import (
    COLOURS,
    DESIGN,
    FULL_PRINT_AREA,
    GARMENT_PROFILE,
    SHOP_ID,
    SIZES,
    a_catalog,
    at_print_area,
    printify_ready,
    refer_to_common_copy,
    share_common_copy,
    variants,
)
from tests.support.stages import StageRun

PRODUCT = "fake-product-1"
HAND_ENABLED = 9001
"""A variant id the fixture never asks for, enabled on the live product by hand."""
TOO_SMALL = (120, 140)
"""Below the fixture print area at either scale -- what `write_design` is
asked for when a test wants the resolution refusal."""
PRICES_MINOR = {"S": 34900, "M": 34900, "L": 34900, "XL": 35900, "XXL": 36900, "XXXL": 37900}
"""``listing.yaml``'s ``prices:`` in NOK øre. Transcribed from the fixture, not
computed from it -- a helper that multiplied by 100 the way the code does would
agree with a broken conversion."""


@pytest.fixture
def printify() -> FakePrintifyClient:
    return FakePrintifyClient([Shop(id=SHOP_ID, title="My new store")])


@pytest.fixture
def catalog() -> FakeCatalogClient:
    return a_catalog()


@pytest.fixture
def root(workspace_root: Path) -> Path:
    """The fixture workspace with the passing value of every gate below."""
    return printify_ready(workspace_root)


@pytest.fixture
def product(root: Path, catalog: FakeCatalogClient, printify: FakePrintifyClient) -> StageRun:
    return StageRun(a_context(root, catalog=catalog, printify=printify), [PrintifyProductStage()])


@pytest.fixture
def created(product: StageRun) -> StageRun:
    """The same, after a first apply has created the product."""
    product.apply()
    return product


def _change_in_printify(printify: FakePrintifyClient, **fields: object) -> Product:
    live = printify.products[PRODUCT].model_copy(update=fields)
    printify.products[PRODUCT] = live
    return live


def _priced(spec: ProductSpec) -> dict[tuple[str, str], int]:
    options = {variant.id: variant.options for variant in variants().variants}
    return {
        (options[id_].color, options[id_].size): price
        for id_, price in spec.variants.items()
        if id_ in options
    }


# ------------------------------------------------------------------ creating


def test_a_first_plan_offers_to_create_and_needs_no_printify_client(
    root: Path, catalog: FakeCatalogClient
) -> None:
    """`plan` is read-only, and with no product id there is nothing even to
    read -- so it must not ask, or a fresh workspace needs a token to run a
    command that changes nothing."""
    offline = StageRun(a_context(root, catalog=catalog), [PrintifyProductStage()]).plan()

    assert offline.blocked is None
    assert offline.will_run
    assert "create" in (offline.reason or "").lower()


@pytest.mark.parametrize("already_created", [False, True])
def test_a_catalog_brand_rename_keeps_the_same_garment_and_product_plan(
    catalog: FakeCatalogClient,
    printify: FakePrintifyClient,
    monkeypatch: pytest.MonkeyPatch,
    product: StageRun,
    *,
    already_created: bool,
) -> None:
    if already_created:
        product.apply()
    renamed = [
        blueprint.model_copy(update={"brand": "Comfort Colors® Print on Demand"})
        for blueprint in catalog.blueprints()
    ]
    monkeypatch.setattr(catalog, "blueprints", lambda: renamed)

    stage_plan = product.plan()

    assert not stage_plan.blocked
    assert stage_plan.will_run is not already_created
    assert len(printify.created) == int(already_created)


def test_prices_reach_printify_as_minor_units_of_the_shop_currency(
    printify: FakePrintifyClient, created: StageRun
) -> None:
    """ADR-0019, ADR-0020: NOK goes to Printify verbatim. `349 NOK` is `34900`, not a
    converted USD figure -- no rate reaches `apply`, and none reaches a hash.

    Asserted for the whole matrix, because every size shares a price with at
    least one other and the failure worth catching is a price on the wrong size.
    """
    [spec] = printify.created

    assert len(spec.variants) == len(COLOURS) * len(SIZES)
    assert _priced(spec) == {
        (colour, size): PRICES_MINOR[size] for colour in COLOURS for size in SIZES
    }


def test_the_design_is_uploaded_once_and_placed_centred_on_the_profiles_placeholder(
    root: Path, printify: FakePrintifyClient, created: StageRun
) -> None:
    [area] = printify.created[0].print_areas
    [placeholder] = area.placeholders
    assert placeholder.position == "front"
    assert _placements(printify.created[0]) == {(0.5, 0.5, 1.0, 0)}

    set_copy(root, title="Take A Hike Tee v2", description="A retro sunset.")
    lock = created.apply()

    assert printify.updated[0].title == "Take A Hike Tee v2"
    assert len(printify.uploads) == 1, "same bytes, no second upload"
    assert list(lock.remote["printify_upload_ids"].values()) == list(printify.uploads)


def test_a_common_copy_ref_composes_into_the_product_description(
    root: Path, printify: FakePrintifyClient, product: StageRun
) -> None:
    whole_description = share_common_copy(root)

    product.apply()

    assert printify.created[0].description == whole_description


def test_only_a_full_resolution_design_passes_the_real_profiles_gate(
    root: Path, printify: FakePrintifyClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one run at real scale. The small fixture shrinks the profile; it does
    not loosen the gate, so the garment's own 4500x5400 still refuses its design."""
    catalog = a_catalog(FULL_PRINT_AREA)
    product = StageRun(
        a_context(root, catalog=catalog, printify=printify), [PrintifyProductStage()]
    )
    design = at_print_area(root, FULL_PRINT_AREA)
    full_size = design.read_bytes()

    write_design(root, (450, 540))
    assert "too small" in (product.plan().blocked or "")

    design.write_bytes(full_size)
    upload = Mock(wraps=printify.upload_image)
    monkeypatch.setattr(printify, "upload_image", upload)
    product.apply()

    upload.assert_called_once_with(design.name, full_size)
    assert len(printify.created) == 1


# ------------------------------------------------------------------ snapshot


def test_the_snapshot_names_every_desired_and_live_variant(product: StageRun) -> None:
    """ADR-0038: the before/after review needs the whole matrix, colour and size
    named, not the raw variant ids `apply` sends."""
    colours = ("black", "blue-jean", "ivory", "moss")
    matrix = {(c, s): f"{PRICES_MINOR[s] // 100} NOK" for c in colours for s in SIZES}

    first = product.plan().snapshot
    product.apply()
    second = product.plan().snapshot

    assert {(row.colour, row.size): str(row.price) for row in first.desired} == matrix
    assert len(first.desired) == len(matrix)
    assert first.live == (), "nothing has been created yet"
    assert second.live == second.desired == first.desired


def test_the_snapshot_skips_a_live_variant_the_current_resolution_dropped(
    created: StageRun,
) -> None:
    """A garment change is blocked, but dropping a *colour* is not
    -- so a live variant the current resolution no longer names is real, and
    the only thing to do with it is leave it off rather than guess a name."""
    _drop_moss(created)

    snapshot = created.plan().snapshot

    assert len(snapshot.desired) == 3 * len(SIZES)
    assert snapshot.live == snapshot.desired, "moss is still live but no longer named here"


# ------------------------------------------------------------- idempotency


def test_a_second_run_changes_nothing(printify: FakePrintifyClient, created: StageRun) -> None:
    first = created.lock
    stage_plan = created.plan()

    assert not stage_plan.will_run
    assert stage_plan.changes == ()

    second = created.apply()

    assert len(printify.created) == 1
    assert printify.updated == []
    assert first.input_hash() == second.input_hash()


# ----------------------------------------------------------------- updating


def test_a_price_change_is_reported_and_applied(
    printify: FakePrintifyClient, created: StageRun
) -> None:
    created.edit(prices={**dict.fromkeys(SIZES, "349 NOK"), "S": "399 NOK"})

    assert any(isinstance(change, PriceChange) for change in created.plan().changes)
    created.apply()

    assert _priced(printify.updated[0]) == {
        (colour, size): 39900 if size == "S" else 34900 for colour in COLOURS for size in SIZES
    }


def _drop_moss(product: StageRun) -> None:
    kept = ("black", "blue-jean", "ivory")
    product.edit(colors=[*kept], media=[{"template": "flat-lay-01", "colour": c} for c in kept])


def test_dropping_a_colour_disables_its_variants_explicitly(
    printify: FakePrintifyClient, created: StageRun
) -> None:
    """Omission means "no opinion" to Printify, not "off". A dropped colour
    that is merely left out of the payload keeps selling."""
    _drop_moss(created)

    created.apply()

    moss = {v.id for v in variants().variants if v.options.color == "Moss"}
    assert not moss & set(printify.products[PRODUCT].enabled_variants())


def test_an_update_reads_the_product_before_writing_it(
    printify: FakePrintifyClient, created: StageRun
) -> None:
    """The coverage rule makes the read mandatory: an update must retire every
    variant the product has *now*, which only a fresh read knows.

    So the live product changes between runs -- someone enables a variant by
    hand after a run has already read the product. A stage that reused that
    earlier read, or its own create response, would send an update that never
    mentions the hand-enabled variant, and it would keep selling."""
    created.apply()  # a no-op run that has read the product once already
    by_hand = ProductVariant(id=HAND_ENABLED, price=1, is_enabled=True)
    _change_in_printify(printify, variants=(*printify.products[PRODUCT].variants, by_hand))

    created.edit(prices=dict.fromkeys(SIZES, "359 NOK"))
    created.apply()

    assert len(printify.created) == 1, "it updated rather than created a second product"
    assert set(printify.updated[0].variants.values()) == {35900}
    after = {v.id: v.is_enabled for v in printify.products[PRODUCT].variants}
    assert after.get(HAND_ENABLED) is False, "the variant enabled since the last read is retired"


# --------------------------------------------------------------- the gates


@pytest.mark.parametrize(
    ("arrange", "said"),
    [
        # ADR-0043 moved the price-source refusal out of `Listing`, so an unpriced
        # listing is now a file on disk -- and this is where it has to stop. Without
        # the gate it would reach `resolved_price`, which raises `KeyError` rather
        # than refusing. A `KeyError` is not a `UserFacingError`, so one unpriced
        # listing would end a whole `--all` batch.
        (lambda root: edit_listing(root, prices={}, pricing_plan=None), "pricing plan"),
        (lambda root: set_copy(root, title="", description="A retro sunset."), "empty"),
        (
            lambda root: refer_to_common_copy(root, "common-copy/missing.md"),
            "common-copy/missing.md",
        ),
        (lambda root: write_design(root, TOO_SMALL), "too small"),
        # ADR-0053: ivory is a light shirt and the pair has no file for it.
        (
            lambda root: edit_listing(root, design={"on-light": None, "on-dark": DESIGN}),
            "Ivory is a light shirt",
        ),
        (
            lambda root: edit_listing(
                root,
                design={"default": DESIGN, "black": DESIGN},
                printify_placement={"default": PINNED, "black": {"x": 0.5, "y": 0.5, "scale": 1}},
            ),
            "printify_placement.default",
        ),
    ],
    ids=[
        "unpriced",
        "empty-title",
        "missing-common-copy",
        "undersized-design",
        "no-design-for-a-light-shirt",
        "one-file-placed-two-ways",
    ],
)
def test_a_gate_blocks_the_stage_and_sends_nothing(
    root: Path, printify: FakePrintifyClient, product: StageRun, arrange, said: str
) -> None:
    arrange(root)

    stage_plan = product.plan()
    product.apply()

    assert stage_plan.will_run is False
    assert said in (stage_plan.blocked or "")
    assert stage_plan.snapshot is None
    assert printify.created == []
    assert not printify.uploads


def test_a_changed_garment_blocks_the_stage(
    printify: FakePrintifyClient, created: StageRun
) -> None:
    """And blocks *before* anything is sent, since Printify would answer 200
    and change nothing."""
    created.lock.applied["printify_product"]["blueprint_id"] = 6

    stage_plan = created.plan()
    created.apply()

    assert stage_plan.will_run is False
    assert "different garment" in (stage_plan.blocked or "")
    assert printify.updated == []


def test_a_refusal_does_not_cost_the_other_stages_their_plan(root: Path, product: StageRun) -> None:
    """The reason a gate returns rather than raises: an undersized design must
    not cost the user the render stage's plan as well."""
    write_design(root, TOO_SMALL)
    product.stages = [RenderStage(), PrintifyProductStage()]

    render, printify_product = product.planned().plan.stage_plans

    assert render.will_run is True, "the local stage still reports its work"
    assert printify_product.blocked


def test_a_colour_the_catalog_does_not_offer_is_refused(root: Path, product: StageRun) -> None:
    # Classified, so the artwork gate (ADR-0053) lets it through to the catalog.
    edit_garment_profile(root, GARMENT_PROFILE, colors={"black": "dark", "chartreuse": "light"})
    product.edit(
        colors=["black", "chartreuse"], media=[{"template": "flat-lay-01", "colour": "black"}]
    )

    with pytest.raises(ValueError, match="chartreuse"):
        product.plan()


# ------------------------------------------------- the duplicate-create guard


def test_a_lost_lockfile_adopts_the_existing_product_rather_than_duplicating(
    printify: FakePrintifyClient, created: StageRun
) -> None:
    """ADR-0023. Create succeeded, the process died before the lockfile was
    written, and the next run has no id. Creating again would leave two
    products for one listing, and Printify prevents nothing."""
    assert created.lock.remote["printify_product_id"] == PRODUCT
    created.lock = a_lock()

    lock = created.apply()

    assert len(printify.created) == 1, "it found the product it had already made"
    assert lock.remote["printify_product_id"] == PRODUCT


def test_a_product_deleted_in_printify_is_created_again(
    printify: FakePrintifyClient, created: StageRun
) -> None:
    """The other direction: the lockfile names a product that is gone, which
    means create, not crash."""
    printify.products.clear()

    created.apply()

    assert len(printify.created) == 2


# ------------------------------------------------------- missing cells (46)


def test_a_discontinued_cell_is_reported_rather_than_fatal(
    catalog: FakeCatalogClient, product: StageRun
) -> None:
    """Printify dropped `Moss / XXXL`; the listing is not wrong for having asked,
    and the product is created without it."""
    catalog._variants_by_key[(706, 29)] = VariantSet(
        variants=tuple(
            v for v in variants().variants if (v.options.color, v.options.size) != ("Moss", "XXXL")
        )
    )

    described = [action.description for action in product.plan().actions]

    assert [d for d in described if d.startswith("skip ")] == [
        "skip 1 colour/size combination(s) this garment no longer offers: moss/XXXL"
    ]
    assert any(d.startswith("create ") for d in described)


# --------------------------------------------------------------- placement

PINNED = {"x": 0.5, "y": 0.35, "scale": 0.8, "angle": 12}
MOVED = PlacedImage(id="", x=0.5, y=0.42, scale=0.9)


def _move_in_printify(printify: FakePrintifyClient, to: PlacedImage) -> None:
    [area] = printify.products[PRODUCT].print_areas
    [placeholder] = area.placeholders
    [image] = placeholder.images
    moved = placeholder.model_copy(update={"images": (to.model_copy(update={"id": image.id}),)})
    _change_in_printify(printify, print_areas=(area.model_copy(update={"placeholders": (moved,)}),))


def _placements(spec: ProductSpec) -> set[tuple[float, float, float, float]]:
    images = [
        image
        for area in spec.print_areas
        for placeholder in area.placeholders
        for image in placeholder.images
    ]
    assert {type(image.angle) for image in images} == {int}, "Printify refuses even 0.0"
    return {(image.x, image.y, image.scale, image.angle) for image in images}


def test_an_unpinned_placement_made_in_printify_is_left_alone(
    root: Path, printify: FakePrintifyClient, created: StageRun
) -> None:
    _move_in_printify(printify, MOVED)
    assert not created.plan().will_run
    assert created.plan().drift == ()

    set_copy(root, title="Take A Hike Tee v2", description="A retro sunset.")
    created.apply()

    assert _placements(printify.updated[-1]) == {(0.5, 0.42, 0.9, 0)}


def test_a_pinned_placement_is_sent_and_put_back_when_moved_in_printify(
    printify: FakePrintifyClient, product: StageRun
) -> None:
    product.edit(printify_placement={"default": PINNED})
    product.apply()
    assert _placements(printify.created[0]) == {(0.5, 0.35, 0.8, 12)}
    _move_in_printify(printify, MOVED)

    [drift] = product.plan().drift
    assert drift.path == "placement.default"
    assert drift.live == {"x": 0.5, "y": 0.42, "scale": 0.9, "angle": 0}

    product.edit(printify_placement={"default": {"x": 0.5, "y": 0.42, "scale": 0.9}})
    assert not product.plan().will_run
    assert product.plan().drift == ()

    product.edit(printify_placement={"default": PINNED})
    product.apply()

    assert _placements(printify.updated[-1]) == {(0.5, 0.35, 0.8, 12)}
