"""``core/pinterest/render.py``'s geometry (technical design, *Media and rendering*): the plain
mockup's square above its colour label on the print area, artwork alone's placement, the logo's
layer and the AI scene's intake check. Pure, so none of it needs the Node renderer."""

from __future__ import annotations

import pytest

from etsy_listings.core.pinterest.render import (
    Box,
    CropCutsPrintError,
    SceneRefusedError,
    above_label,
    artwork_box,
    check_scene,
    crop_window,
    logo_layer,
)

ABOVE_LABEL = (2048, 1843)


def _across(left: float, right: float) -> Box:
    return Box(left, 600, right, 1400)


def _down(top: float, bottom: float) -> Box:
    return Box(300, top, 700, bottom)


def test_a_mockup_s_label_band_is_its_bottom_10_percent() -> None:
    assert above_label((2048, 2048)) == ABOVE_LABEL


@pytest.mark.parametrize(
    ("size", "print_area", "square"),
    [
        # A square moves with its print area, as far as the photo goes.
        (ABOVE_LABEL, _across(824, 1224), Box(102, 0, 1945, 1843)),
        (ABOVE_LABEL, _across(700, 1000), Box(0, 0, 1843, 1843)),
        (ABOVE_LABEL, _across(900, 1200), Box(128, 0, 1971, 1843)),
        (ABOVE_LABEL, _across(1100, 1300), Box(205, 0, 2048, 1843)),
        ((1000, 2000), _down(200, 600), Box(0, 0, 1000, 1000)),
        ((1000, 2000), _down(800, 1200), Box(0, 500, 1000, 1500)),
        ((1000, 2000), _down(1300, 1700), Box(0, 1000, 1000, 2000)),
        # Without a known print area, the photo's middle.
        (ABOVE_LABEL, None, Box(102, 0, 1945, 1843)),
    ],
)
def test_a_photo_is_cropped_square_around_its_print(
    size: tuple[int, int], print_area: Box | None, square: Box
) -> None:
    assert crop_window(size, print_area) == square


def test_a_print_area_wider_than_the_square_or_in_the_label_band_cuts_the_print() -> None:
    with pytest.raises(CropCutsPrintError, match=r"the crop cuts the print.*square"):
        crop_window(ABOVE_LABEL, _across(100, 1950))
    with pytest.raises(CropCutsPrintError):
        crop_window(ABOVE_LABEL, Box(824, 600, 1224, 1900))


def test_a_wide_design_fills_70_percent_of_the_width_slightly_above_middle() -> None:
    box = artwork_box((3000, 1000))

    assert (box.left, box.right) == (150, 850)
    assert box.bottom - box.top == pytest.approx(700 / 3)
    assert (box.top + box.bottom) / 2 == 675


def test_a_tall_design_fills_60_percent_of_the_height() -> None:
    assert artwork_box((1000, 3000)) == Box(350, 225, 650, 1125)


def test_the_logo_is_120_px_40_px_from_the_top_left() -> None:
    layer = logo_layer("common-media/pinterest-logo.png")

    # Layers place an element by its centre (``describe.ts``): 40 + 120 / 2.
    assert {k: layer[k] for k in ("type", "src", "x", "y", "width", "height", "fit")} == {
        "type": "image",
        "src": "common-media/pinterest-logo.png",
        "x": 100,
        "y": 100,
        "width": 120,
        "height": 120,
        "fit": "contain",
    }


@pytest.mark.parametrize("size", [(2000, 3000), (2000, 3020), (1000, 1500), (1365, 2048)])
def test_a_2_by_3_scene_at_least_1000_px_wide_is_taken(size: tuple[int, int]) -> None:
    check_scene(size)


@pytest.mark.parametrize(
    ("size", "why"),
    [((2048, 2048), "2:3"), ((2000, 3070), "2:3"), ((900, 1350), "1000 px")],
)
def test_a_scene_off_2_by_3_or_too_small_is_refused(size: tuple[int, int], why: str) -> None:
    with pytest.raises(SceneRefusedError, match=why):
        check_scene(size)
