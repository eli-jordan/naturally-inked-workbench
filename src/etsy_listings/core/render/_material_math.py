from __future__ import annotations

from typing import Any, cast

import cv2
import numpy as np
from numpy.typing import NDArray

Float = NDArray[np.float32]
Pixels = NDArray[np.uint8]

# The sRGB transfer function's linear segment ends here, in encoded and in
# linear terms (IEC 61966-2-1).
_SRGB_ENCODED_KNEE = 0.04045
_SRGB_LINEAR_KNEE = 0.0031308
_DEGENERATE_HOMOGRAPHY = 1e-8
_BAKE_TILE_ROWS = 128


def sample(field: Float, xy: Float, border: int = cv2.BORDER_REPLICATE) -> Float:
    return cast(
        Float,
        cv2.remap(field, xy[..., 0], xy[..., 1], interpolation=cv2.INTER_LINEAR, borderMode=border),
    )


def _linear_bytes() -> Float:
    encoded = np.arange(256, dtype=np.float32) / 255
    table = np.where(
        encoded <= _SRGB_ENCODED_KNEE, encoded / 12.92, ((encoded + 0.055) / 1.055) ** 2.4
    )
    table.setflags(write=False)
    return table


_LINEAR_BYTE_TABLE = _linear_bytes()


def linear(rgb: Pixels) -> Float:
    return _LINEAR_BYTE_TABLE[rgb]


def display(rgb: Float) -> Pixels:
    values = np.clip(rgb, 0, 1)
    encoded = np.where(
        values <= _SRGB_LINEAR_KNEE, values * 12.92, 1.055 * values ** (1 / 2.4) - 0.055
    )
    return np.round(encoded * 255).astype(np.uint8)


def edges(mesh: int) -> tuple[NDArray[Any], NDArray[Any]]:
    """The start and end vertices of every mesh edge, both cell diagonals included."""
    ids = np.arange(mesh * mesh).reshape(mesh, mesh)
    starts = (ids[:, :-1], ids[:-1, :], ids[:-1, :-1], ids[:-1, 1:])
    ends = (ids[:, 1:], ids[1:, :], ids[1:, 1:], ids[1:, :-1])
    return np.concatenate([*map(np.ravel, starts)]), np.concatenate([*map(np.ravel, ends)])


def signed_areas(uv: Float) -> Float:
    a, b, c, d = uv[:-1, :-1], uv[:-1, 1:], uv[1:, :-1], uv[1:, 1:]

    def cross(x: Float, y: Float) -> Float:
        return x[..., 0] * y[..., 1] - x[..., 1] * y[..., 0]

    return np.stack([cross(b - a, c - a), cross(c - d, b - d)])


def bake_grid(
    mesh: int, box: Float, size: tuple[int, int], origin: tuple[int, int]
) -> tuple[Float, Float]:
    """Each photo pixel's position on ``box``'s unit grid, interpolated over the diagonal
    triangles of its ``mesh``, and whether it is inside the box."""
    width, height = size
    left, top = origin
    vertices = np.arange(mesh, dtype=np.float32) / (mesh - 1)
    square = np.array([[0, 0], [255, 0], [255, 255], [0, 255]], np.float32)
    along_x, along_y, constant = cv2.getPerspectiveTransform(box, square).T[..., None, None]
    material = np.empty((height, width, 2), np.float32)
    visibility = np.empty((height, width), np.float32)
    # Row tiles bound the float64 triangle temporaries' memory.
    for start in range(0, height, _BAKE_TILE_ROWS):
        rows = slice(start, min(start + _BAKE_TILE_ROWS, height))
        yy, xx = np.mgrid[top + rows.start : top + rows.stop, left : left + width].astype(
            np.float32
        )
        *projected, scale = along_x * xx + along_y * yy + constant
        scale[np.abs(scale) < _DEGENERATE_HOMOGRAPHY] = np.nan
        position = np.stack(projected) / scale / 255
        visibility[rows] = ((position >= 0) & (position <= 1)).all(axis=0)
        cells = np.clip(np.nan_to_num(position), 0, 1) * (mesh - 1)
        near = np.minimum(cells.astype(int), mesh - 2)
        inside = cells - near
        low, high = vertices[near], vertices[near + 1]
        upper_left = low + inside * (high - low)
        lower_right = high + (1 - inside) * (low - high)
        material[rows] = np.moveaxis(
            np.where(inside.sum(axis=0) <= 1, upper_left, lower_right), 0, -1
        )
    return material, visibility
