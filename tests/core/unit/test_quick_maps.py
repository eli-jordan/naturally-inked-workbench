"""`quick_maps`: a page asking for many small pictures at once neither fits the same position
twice nor runs every fit together."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from etsy_listings.core.application.preparation import previews
from etsy_listings.core.render import MaterialMaps

ASKED = 8


def _some_maps() -> MaterialMaps:
    plane = np.zeros((2, 2), np.float32)
    colour = np.zeros((2, 2, 3), np.float32)
    return MaterialMaps(
        material=np.zeros((2, 2, 2), np.float32),
        visibility=plane,
        estimated=colour,
        photographic=colour,
        texture=plane,
        residual=colour,
        patch_ids=np.zeros((2, 2), np.int32),
    )


class _Fits:
    """Holds each fit briefly, so the others asked for with it overlap it if they can."""

    def __init__(self) -> None:
        self.started = 0
        self.together = 0
        self._running = 0
        self._lock = threading.Lock()

    def __call__(self) -> MaterialMaps:
        with self._lock:
            self.started += 1
            self._running += 1
            self.together = max(self.together, self._running)
        threading.Event().wait(0.02)
        with self._lock:
            self._running -= 1
        return _some_maps()


@pytest.fixture(autouse=True)
def nothing_kept() -> Iterator[None]:
    previews._MAP_CACHE.clear()
    yield
    previews._MAP_CACHE.clear()


def _ask_together(keys: list[str], fits: _Fits) -> list[MaterialMaps]:
    ready = threading.Barrier(len(keys))

    def ask(key: str) -> MaterialMaps:
        ready.wait(10)
        return previews.quick_maps(key, fits)

    with ThreadPoolExecutor(len(keys)) as pool:
        return list(pool.map(ask, keys))


def test_pictures_that_share_a_position_share_its_fit() -> None:
    fits = _Fits()

    answers = _ask_together(["same"] * ASKED, fits)

    assert fits.started == 1
    assert all(answer is answers[0] for answer in answers)


def test_different_positions_are_fitted_a_few_at_a_time() -> None:
    fits = _Fits()

    _ask_together([str(n) for n in range(ASKED)], fits)

    assert fits.started == ASKED
    assert fits.together == previews.MAX_CONCURRENT_QUICK_FITS
