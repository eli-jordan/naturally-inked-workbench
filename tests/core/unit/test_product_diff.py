"""The product stage's three-way comparison, asked directly."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from etsy_listings.core.clients.printify.models import (
    PlacedImage,
    Placeholder,
    PrintAreaSpec,
    Product,
    ProductVariant,
)
from etsy_listings.core.config.money import Money
from etsy_listings.core.config.printify_placement import PrintifyPlacement
from etsy_listings.core.engine.change import (
    Change,
    Drift,
    FieldChange,
    ListChange,
    PriceChange,
    Verdict,
)
from etsy_listings.core.engine.stages.product_diff import compare
from etsy_listings.core.engine.stages.product_document import (
    ArtworkGroup,
    PricedVariant,
    PrintifyProductDesired,
)

BLACK_M = PricedVariant(id=1, colour_slug="black", size="M", price=34900)
BLACK_M_DEARER = PricedVariant(id=1, colour_slug="black", size="M", price=39900)
BLACK_S = PricedVariant(id=2, colour_slug="black", size="S", price=34900)
WHITE_M = PricedVariant(id=3, colour_slug="white", size="M", price=34900)


def _group(design_hash: str = "sha256:abc", *colours: str) -> ArtworkGroup:
    return ArtworkGroup(
        colours=colours or ("black",),
        design=Path("default.png"),
        design_hash=design_hash,
    )


def _desired(*variants: PricedVariant, **overrides: object) -> PrintifyProductDesired:
    fields: dict[str, object] = {
        "title": "Take A Hike Tee",
        "description": "A retro sunset.",
        "blueprint_id": 706,
        "print_provider_id": 29,
        "position": "front",
        "variants": variants or (BLACK_M, BLACK_S),
        "groups": (_group(),),
        "currency": "NOK",
    }
    fields.update(overrides)
    return PrintifyProductDesired(**fields)  # type: ignore[arg-type]


def _live(desired: PrintifyProductDesired, **overrides: object) -> Product:
    """A live product that matches ``desired`` unless told otherwise."""
    fields: dict[str, object] = {
        "id": "abc123",
        "title": desired.title,
        "description": desired.description,
        "visible": False,
        "variants": _enabled(*desired.variants),
    }
    fields.update(overrides)
    return Product(**fields)  # type: ignore[arg-type]


def _enabled(*variants: PricedVariant) -> tuple[ProductVariant, ...]:
    return tuple(ProductVariant(id=v.id, price=v.price, is_enabled=True) for v in variants)


@pytest.mark.parametrize(("applied", "said"), [(False, "created"), (True, "gone")])
def test_a_product_that_is_not_there_is_created(*, applied: bool, said: str) -> None:
    desired = _desired()

    comparison = compare(desired, desired.applied() if applied else None, None)

    assert comparison.will_run
    assert said in (comparison.reason or "")
    assert comparison.drift == ()
    assert comparison.actions[0].description.startswith("create a Printify product")
    assert comparison.actions[0].inputs == ("default.png",)


def _assert_no_work(comparison: Verdict) -> None:
    assert not comparison.will_run
    assert comparison.reason is None
    assert comparison.changes == ()
    assert comparison.drift == ()


# `publish` sets `visible: true` on a live listing's product.
@pytest.mark.parametrize("live", [{}, {"visible": True}], ids=["identical", "visible"])
def test_an_unchanged_product_runs_for_no_reason_at_all(live: dict[str, object]) -> None:
    desired = _desired()

    _assert_no_work(compare(desired, desired.applied(), _live(desired, **live)))


def test_reordering_the_listings_colours_is_no_work() -> None:
    """Print areas are matched by design hash (ADR-0053), never by position."""
    on_light, on_dark = _group("sha256:abc"), _group("sha256:def")
    was = _desired(groups=(on_light, on_dark))
    desired = _desired(groups=(on_dark, on_light))

    _assert_no_work(compare(desired, was.applied(), _live(desired)))


def _repriced(before: int, after: int) -> PriceChange:
    return PriceChange(
        size="M",
        color="black",
        before=Money(Decimal(before), "NOK"),
        after=Money(Decimal(after), "NOK"),
    )


@pytest.mark.parametrize(
    ("was", "desired", "changes"),
    [
        pytest.param(
            _desired(description="Original."),
            _desired(description="Edited."),
            (FieldChange(path="description", before="Original.", after="Edited."),),
            id="description",
        ),
        pytest.param(
            _desired(BLACK_M), _desired(BLACK_M_DEARER), (_repriced(349, 399),), id="price"
        ),
        pytest.param(
            _desired(BLACK_M),
            _desired(BLACK_M, BLACK_S),
            (
                FieldChange(path="variants", before=1, after=2),
                FieldChange(path="print_areas.abc", before="sha256:abc", after="sha256:abc"),
            ),
            id="size-added-in-a-colour-already-sold",
        ),
        pytest.param(
            _desired(BLACK_M),
            _desired(BLACK_M, WHITE_M),
            (
                ListChange(path="colors", added=("white",), removed=()),
                FieldChange(path="variants", before=1, after=2),
            ),
            id="colour-added",
        ),
        pytest.param(
            _desired(BLACK_M, WHITE_M),
            _desired(BLACK_M),
            (
                ListChange(path="colors", added=(), removed=("white",)),
                FieldChange(path="variants", before=2, after=1),
            ),
            id="colour-removed",
        ),
        pytest.param(
            _desired(groups=(_group("sha256:0123456789abcdef"),)),
            _desired(groups=(_group("sha256:fedcba9876543210"),)),
            (
                FieldChange(
                    path="print_areas.fedcba987654", before=None, after="sha256:fedcba9876543210"
                ),
                FieldChange(
                    path="print_areas.0123456789ab", before="sha256:0123456789abcdef", after=None
                ),
            ),
            id="new-file-in-place-of-an-old-one",
        ),
        pytest.param(
            _desired(BLACK_M, WHITE_M, groups=(_group("sha256:abc", "black"),)),
            _desired(WHITE_M, BLACK_M, groups=(_group("sha256:abc", "black", "white"),)),
            (FieldChange(path="print_areas.abc", before="sha256:abc", after="sha256:abc"),),
            id="file-prints-on-another-colour",
        ),
        pytest.param(
            _desired(groups=(_group("sha256:abc"), _group("sha256:def"))),
            _desired(groups=(_group("sha256:abc"),)),
            (FieldChange(path="print_areas.def", before="sha256:def", after=None),),
            id="file-no-longer-prints",
        ),
    ],
)
def test_an_edit_not_yet_applied_is_a_change_and_never_drift(
    was: PrintifyProductDesired, desired: PrintifyProductDesired, changes: tuple[Change, ...]
) -> None:
    comparison = compare(desired, was.applied(), _live(was))

    assert comparison.will_run
    assert comparison.changes == changes
    assert comparison.drift == ()
    assert comparison.actions[0].description.startswith("update a Printify product")


@pytest.mark.parametrize(
    ("live", "drift"),
    [
        (
            {"title": "Edited in Printify"},
            Drift(path="title", last_applied="Take A Hike Tee", live="Edited in Printify"),
        ),
        *(
            (
                {"variants": _enabled(*variants)},
                Drift(path="variants", last_applied="2 enabled", live=f"2 enabled ({said})"),
            )
            for variants, said in [
                ((BLACK_M_DEARER, BLACK_S), "1 price changed"),
                ((BLACK_M, WHITE_M), "selection changed"),
                ((BLACK_M_DEARER, WHITE_M), "selection changed and 1 price changed"),
            ]
        ),
    ],
    ids=["title", "price", "selection", "selection-and-price"],
)
def test_an_edit_in_printify_is_drift_named_for_what_moved(
    live: dict[str, object], drift: Drift
) -> None:
    desired = _desired()

    assert compare(desired, desired.applied(), _live(desired, **live)).drift == (drift,)


def test_a_discontinued_cell_is_reported_never_fatal() -> None:
    desired = _desired(missing=(("black", "XXXL"),))

    actions = compare(desired, None, None).actions

    assert any("black/XXXL" in action.description for action in actions)


PINNED = PrintifyPlacement(x=0.5, y=0.35, scale=0.8)
MOVED = PrintifyPlacement(x=0.5, y=0.42, scale=0.9)


def _placed_live(desired: PrintifyProductDesired, placement: PrintifyPlacement) -> Product:
    image = PlacedImage(
        id="upload-1", x=placement.x, y=placement.y, scale=placement.scale, angle=placement.angle
    )
    area = PrintAreaSpec(
        variant_ids=tuple(v.id for v in desired.variants),
        placeholders=(Placeholder(position="front", images=(image,)),),
    )
    return _live(desired, print_areas=(area,))


def _pinned(placement: PrintifyPlacement | None = PINNED) -> tuple[ArtworkGroup, ...]:
    group = ArtworkGroup(
        colours=("black",),
        design=Path("default.png"),
        design_hash="sha256:abc",
        placement=placement,
        placement_keys=("default",) if placement else (),
    )
    return (group,)


@pytest.mark.parametrize(
    ("was", "pin", "live"),
    [
        (None, None, MOVED),
        (None, MOVED, MOVED),
        (PINNED, PINNED, PrintifyPlacement(x=PINNED.x + 1e-7, y=PINNED.y, scale=PINNED.scale)),
    ],
    ids=["unpinned-and-moved", "pinned-where-it-already-is", "float-noise"],
)
def test_a_placement_that_already_suits_the_listing_needs_no_work(
    was: PrintifyPlacement | None, pin: PrintifyPlacement | None, live: PrintifyPlacement
) -> None:
    desired = _desired(groups=_pinned(pin))

    comparison = compare(
        desired, _desired(groups=_pinned(was)).applied(), _placed_live(desired, live)
    )

    _assert_no_work(comparison)


def test_a_pinned_design_moved_in_printify_is_drift_that_apply_moves_back() -> None:
    desired = _desired(groups=_pinned())

    comparison = compare(desired, desired.applied(), _placed_live(desired, MOVED))

    assert comparison.will_run
    assert comparison.changes == (
        FieldChange(path="placement.default", before=MOVED.label(), after=PINNED.label()),
    )
    assert comparison.drift == (
        Drift(
            path="placement.default",
            last_applied=PINNED.model_dump(),
            live=MOVED.model_dump(),
            last_applied_label=PINNED.label(),
            live_label=MOVED.label(),
        ),
    )


def test_a_pin_edited_in_the_listing_is_a_change_not_drift() -> None:
    before = _desired(groups=_pinned(MOVED))
    desired = _desired(groups=_pinned())

    comparison = compare(desired, before.applied(), _placed_live(desired, MOVED))

    assert comparison.will_run
    assert [change.path for change in comparison.changes] == ["placement.default"]
    assert comparison.drift == ()
