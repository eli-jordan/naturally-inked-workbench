"""The create-mockup-template-cc1717 skill's `edited_patches`: which of the generator's
changes a clean-up keeps, for a print with parts close to the fabric's colour."""

from __future__ import annotations

from collections.abc import Callable
from types import ModuleType

import cv2
import numpy as np
import pytest

from tests.support.scripts import SKILLS, load_script

FABRIC = (196, 24, 50)
WHITE_PRINT = (250, 250, 250)
# Under CLEAN_CHANGE on every channel against FABRIC, and close to its lightness.
FAINT_PRINT = (214, 44, 28)
STAR_PRINT = (130, 44, 44)
# A printed star takes the fabric's grain, so it keeps most of its lightness edges when
# removed and loses its colour edges, as the stars on a real photo measured: 0.72 and 0.31.
STAR_SHIFT = np.array((-60, 80, 0), np.int16)
GOLD = (226, 188, 140)
BLUSH = (214, 96, 40)  # flat orange, as on the B14 portrait's cheek
PRINT_BOX = (800, 1200, 800, 1200)  # top, bottom, left, right


@pytest.fixture(scope="module")
def recolour() -> ModuleType:
    return load_script(SKILLS / "create-mockup-template-cc1717/recolour.py")


def fabric(size: int, seed: int, sigma: float = 2) -> np.ndarray:
    rng = np.random.default_rng(seed)
    grain = rng.normal(0, sigma, (size, size, 1))
    return np.clip(np.array(FABRIC, np.float32) + grain, 0, 255).astype(np.uint8)


def with_print(pixels: np.ndarray) -> np.ndarray:
    """Fine stripes, because a real print is mostly edges."""
    top, bottom, left, right = PRINT_BOX
    printed = pixels.copy()
    for row in range(top, bottom, 24):
        printed[row : row + 12, left:right] = WHITE_PRINT
    return printed


def bulb(size: int, centre: tuple[int, int]) -> np.ndarray:
    mask = np.zeros((size, size), np.uint8)
    cv2.ellipse(mask, centre, (20, 30), 0, 0, 360, 1, -1)
    return mask > 0


def with_gap(pixels: np.ndarray, plain: np.ndarray) -> np.ndarray:
    """The print with a plain gap in it, for an item the print's hull surrounds."""
    printed = with_print(pixels)
    printed[900:1100, 900:1100] = plain[900:1100, 900:1100]
    return printed


def engrave(pixels: np.ndarray, item: np.ndarray, phase: int) -> None:
    """Fine stripes across the item, the way a pendant has engraving."""
    rows = np.arange(pixels.shape[0])[:, None]
    stripes = ((rows + phase) // 4) % 2 == 0
    pixels[item & stripes] = STAR_PRINT
    pixels[item & ~stripes] = GOLD


Patch = Callable[[np.ndarray, np.ndarray], np.ndarray]


@pytest.fixture
def patch_of(recolour: ModuleType) -> Patch:
    """The one patch a clean-up keeps."""

    def only(original: np.ndarray, generated: np.ndarray) -> np.ndarray:
        [patch] = recolour.edited_patches(original, generated)
        return patch

    return only


def test_a_faint_print_item_beyond_the_patch_is_removed_when_near(
    recolour: ModuleType, patch_of: Patch
) -> None:
    size = recolour.SIZE
    near, far = bulb(size, (1000, 1290)), bulb(size, (1000, 1700))
    original = with_print(fabric(size, 1))
    original[near | far] = FAINT_PRINT

    patch = patch_of(original, fabric(size, 2))

    assert patch[near].all()
    assert not patch[far].any()


def test_a_redrawn_faint_item_stays_out_of_the_patch(recolour: ModuleType, patch_of: Patch) -> None:
    size = recolour.SIZE
    item = bulb(size, (1000, 1290))
    original = with_print(fabric(size, 1))
    original[item] = FAINT_PRINT
    generated = fabric(size, 2)
    generated[bulb(size, (1006, 1294))] = FAINT_PRINT

    assert not patch_of(original, generated)[item].all()


def test_a_faint_item_does_not_extend_the_reach_of_the_patch(
    recolour: ModuleType, patch_of: Patch
) -> None:
    size = recolour.SIZE
    near, beyond = bulb(size, (1000, 1290)), bulb(size, (1000, 1395))
    original = with_print(fabric(size, 1))
    original[near | beyond] = FAINT_PRINT

    patch = patch_of(original, fabric(size, 2))

    assert patch[near].all()
    assert not patch[beyond].any()


@pytest.mark.parametrize("flat", [False, True], ids=["grainy", "flat"])
def test_a_small_print_item_inside_the_patch_is_removed(
    recolour: ModuleType, patch_of: Patch, *, flat: bool
) -> None:
    """A flat patch of colour, such as a portrait's cheek blush, has hardly any edges
    inside it, so the fabric grain left in its place keeps them all; it is still a
    removal, because the generator turned it into the fabric around it."""
    size = recolour.SIZE
    item = bulb(size, (1000, 1000))
    plain = fabric(size, 1, sigma=8)
    original = with_gap(plain, plain)
    starred = np.clip(plain[item] + STAR_SHIFT, 0, 255).astype(np.uint8)
    original[item] = BLUSH if flat else starred

    assert patch_of(original, fabric(size, 2, sigma=8))[item].all()


def test_a_redrawn_item_inside_the_patch_keeps_the_original(
    recolour: ModuleType, patch_of: Patch
) -> None:
    size = recolour.SIZE
    item = bulb(size, (1000, 1000))
    plain = fabric(size, 1, sigma=8)
    original = with_gap(plain, plain)
    engrave(original, item, 0)
    generated = fabric(size, 2, sigma=8)
    engrave(generated, item, 4)

    assert not patch_of(original, generated)[item].any()
