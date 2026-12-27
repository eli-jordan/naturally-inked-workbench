from __future__ import annotations

import hashlib
import io
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from etsy_listings.core.render.types import RGB, FloatMap
from etsy_listings.core.workspace.atomic import read_bytes_retrying, write_bytes_atomic

_log = logging.getLogger(__name__)

_FLAT_RANGE = 1e-6
_BLUR_SIZE = 15


def _grey(photo: RGB) -> FloatMap:
    return np.asarray(cv2.cvtColor(photo, cv2.COLOR_RGB2GRAY), np.float32) / 255.0


def _full_range(field: FloatMap) -> FloatMap:
    lo, hi = float(field.min()), float(field.max())
    if hi - lo < _FLAT_RANGE:
        return np.full_like(field, 0.5)
    return (field - lo) / (hi - lo)


def luminance_map(photo: RGB) -> FloatMap:
    return _full_range(_grey(photo))


def height_map(photo: RGB) -> FloatMap:
    blurred = cv2.GaussianBlur(
        _grey(photo), (_BLUR_SIZE, _BLUR_SIZE), sigmaX=0, borderType=cv2.BORDER_REPLICATE
    )
    return _full_range(np.asarray(blurred, np.float32))


@dataclass(frozen=True)
class DerivedMaps:
    """A photo's maps, each made or read from ``directory`` only when asked for."""

    directory: Path
    colour: str
    photo: RGB

    def luminance(self) -> FloatMap:
        return self.kept("luminance", luminance_map)

    def height(self) -> FloatMap:
        return self.kept("height", height_map, str(_BLUR_SIZE))

    def kept(self, kind: str, compute: Callable[[RGB], FloatMap], revision: str = "") -> FloatMap:
        digest = hashlib.sha256(self.photo.tobytes())
        digest.update(f"{kind}{revision}".encode())
        path = self.directory / f"{self.colour}-{kind}-{digest.hexdigest()[:16]}.npy"
        try:
            kept: FloatMap = np.load(io.BytesIO(read_bytes_retrying(path)))
        except FileNotFoundError:
            pass
        except (EOFError, ValueError) as exc:
            _log.warning("%s is cut short; making it again: %s", path, exc)
        else:
            return kept
        result = compute(self.photo)
        stored = io.BytesIO()
        np.save(stored, result)
        try:
            # Never the template's own folder: one renamed while a map was made would come
            # back under its old name.
            self.directory.parent.mkdir(exist_ok=True)
            self.directory.mkdir(exist_ok=True)
            write_bytes_atomic(path, stored.getvalue())
        except FileNotFoundError:
            _log.info("%s isn't kept: its template was renamed or deleted", path)
        return result
