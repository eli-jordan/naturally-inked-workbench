"""The backdrop a list draws a design on: light behind a dark design, dark behind a light one."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from PIL import Image

from etsy_listings.core.ai.viewable import mean_luminance
from etsy_listings.core.bounded_cache import BoundedCache
from etsy_listings.core.workspace.derived import Derived, path_stamp
from etsy_listings.core.workspace.workspace import Workspace

Backdrop = Literal["light", "dark"]

LIGHT_BELOW = 0.42 * 255
"""Mean luminance of a design's visible pixels under which it reads better on a light
backdrop."""

SAMPLE_EDGE = 32
"""The design is measured from a copy this many px square."""

_BY_FILE: BoundedCache[tuple[str, str], Backdrop] = BoundedCache(4096)
"""Spares a list from reading every saved answer on every request."""

_SAVED: dict[str, Backdrop] = {"light": "light", "dark": "dark"}

_MEASURING: set[tuple[str, str]] = set()
_MEASURER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="design-backdrop")
"""A design is measured once, off the request: a print file can be 100M pixels, and a
shop's first list would otherwise wait on every one of them."""


def design_backdrop(workspace: Workspace, path: Path) -> Backdrop | None:
    """``None`` until the design has been measured (it is queued now), and for a file that
    cannot be read as an image."""
    try:
        key = path_stamp(path)
    except OSError:
        return None
    cached = _BY_FILE.get(key) or _SAVED.get(Derived.of(workspace, "backdrop").get(*key) or "")
    if cached is not None:
        _BY_FILE.put(key, cached)
    elif key not in _MEASURING:
        _MEASURING.add(key)
        _MEASURER.submit(_measure, workspace, path.resolve(), key)
    return cached


def _measure(workspace: Workspace, path: Path, key: tuple[str, str]) -> None:
    try:
        backdrop = measure_backdrop(path)
        if workspace.root.is_dir():
            Derived.of(workspace, "backdrop").put(key[0], backdrop, key[1])
        _BY_FILE.put(key, backdrop)
    except (OSError, ValueError):
        pass  # not an image: it stays without a backdrop until the file changes
    finally:
        _MEASURING.discard(key)


def wait_for_measuring() -> None:
    """Returns once every design queued so far has been measured (for tests)."""
    _MEASURER.submit(lambda: None).result()


def measure_backdrop(path: Path) -> Backdrop:
    with Image.open(path) as image:
        small = image.convert("RGBA").resize((SAMPLE_EDGE, SAMPLE_EDGE))
    luma = mean_luminance(small)
    return "light" if luma is not None and luma < LIGHT_BELOW else "dark"
