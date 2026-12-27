"""The create-mockup-template-cc1717 skill's `patch_checks` and `patch_problems`: whether a
clean-up patch's grain matches the fabric around it."""

from __future__ import annotations

from types import ModuleType

import numpy as np
import pytest

from tests.support.scripts import SKILLS, load_script


@pytest.fixture(scope="module")
def recolour() -> ModuleType:
    return load_script(SKILLS / "create-mockup-template-cc1717/recolour.py")


def noisy(size: int, sigma: float, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    grain = rng.normal(0, sigma, (size, size, 1))
    return np.clip(120 + grain, 0, 255).repeat(3, axis=2).astype(np.uint8)


@pytest.mark.parametrize(
    ("around", "inside", "edges", "fails"),
    [
        (6, 6, False, False),
        (2, 2, True, False),  # hard edges beside the patch
        (6, None, False, True),  # too smooth
        (3, 12, False, True),  # too grainy
    ],
)
def test_only_a_patch_whose_grain_differs_from_its_surroundings_fails(
    recolour: ModuleType, *, around: float, inside: float | None, edges: bool, fails: bool
) -> None:
    size = recolour.SIZE
    original = noisy(size, around)
    for row in range(1405, 1430, 6) if edges else ():
        original[row : row + 3, 500:1500] = 255
    patch = np.zeros((size, size), bool)
    patch[600:1400, 600:1400] = True
    generated = np.uint8(120) if inside is None else noisy(size, inside, 2)
    cleaned = np.where(patch[..., None], generated, original)

    checks = recolour.patch_checks(original, cleaned, cleaned, patch)

    problems = recolour.patch_problems(0, checks)
    assert any("x the surr" in problem for problem in problems) == fails
