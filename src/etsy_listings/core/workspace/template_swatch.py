"""The garment's shade on a colour-matrix template's photo, sampled where the design prints."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from contextlib import suppress
from functools import cache
from pathlib import Path
from typing import NamedTuple

from etsy_listings.core.bounded_cache import BoundedCache
from etsy_listings.core.errors import MissingError, UserFacingError
from etsy_listings.core.parallel import map_concurrently
from etsy_listings.core.render.config import BoundingBox, ColourMatrixTemplate
from etsy_listings.core.render.io import load_template_base
from etsy_listings.core.render.swatch import sample_swatch
from etsy_listings.core.render.types import RGB
from etsy_listings.core.workspace.derived import Derived
from etsy_listings.core.workspace.file_version import file_version
from etsy_listings.core.workspace.template_state import template_state
from etsy_listings.core.workspace.workspace import Workspace

ColourHex = Callable[[str, str], str | None]
"""``(template, colour)`` → the garment's shade on that template's photo, or ``None``."""

_HEX = re.compile("#.{6}")
_SWATCH_CACHE: BoundedCache[_SwatchKey, str] = BoundedCache(4096)


def _load_swatches(workspace: Workspace, keys: list[_SwatchKey]) -> dict[_SwatchKey, str]:
    by_path = {key.path_key: key for key in keys}
    saved = Derived.of(workspace, "swatch").get_many({k.path_key: k.file_stamp for k in keys})
    found = {by_path[p]: hex_ for p, hex_ in saved.items() if _HEX.fullmatch(hex_)}
    for key, shade in found.items():
        _SWATCH_CACHE.put(key, shade)
    return found


def _colour_matrix(workspace: Workspace, name: str) -> ColourMatrixTemplate:
    config = template_state(workspace, name).require()
    if not isinstance(config, ColourMatrixTemplate):
        raise MissingError(f"{name!r} is not a colour-matrix template")
    return config


class _SwatchKey(NamedTuple):
    path_key: str
    version: tuple[int | str, ...]
    box: tuple[tuple[float, float], ...]

    @classmethod
    def of(cls, path: Path, config: ColourMatrixTemplate) -> _SwatchKey:
        resolved = path.resolve()
        box = tuple((p.x, p.y) for p in config.bounding_box)
        return cls(str(resolved).casefold(), file_version(resolved), box)

    @property
    def file_stamp(self) -> str:
        return repr((self.version, self.box))


def template_swatch(
    workspace: Workspace,
    name: str,
    colour: str,
    *,
    photo: Callable[[Path], RGB] = load_template_base,
) -> str:
    """The shade, memoised in memory and in ``cache.db`` when ``photo`` is the real loader."""
    config = _colour_matrix(workspace, name)
    scene = workspace.scene_photo(name, colour)
    if not scene.path.is_file():
        raise MissingError(f"no photo for {name!r} colour {colour!r}")
    if photo is not load_template_base:
        return _sample_hex(photo(scene.path), config.bounding_box)
    key = _SwatchKey.of(scene.path, config)
    cached = _SWATCH_CACHE.get(key) or _load_swatches(workspace, [key]).get(key)
    if cached is not None:
        return cached
    shade = _sample_hex(photo(scene.path), config.bounding_box)
    _keep(workspace, {key: shade})
    return shade


def _keep(workspace: Workspace, shades: Mapping[_SwatchKey, str]) -> None:
    rows = [(key.path_key, key.file_stamp, shade) for key, shade in shades.items()]
    Derived.of(workspace, "swatch").put_many(rows)
    for key, shade in shades.items():
        _SWATCH_CACHE.put(key, shade)


def template_swatches(
    workspace: Workspace, name: str, colours: Collection[str] | None = None
) -> dict[str, str]:
    """Each colour's shade (every photo's when ``colours`` is ``None``), reading the template
    and listing its photos once and the persisted shades in one query; photos never sampled are
    sampled side by side and saved in one write. A colour without a readable photo is left
    out."""
    config = _colour_matrix(workspace, name)
    keys: dict[str, tuple[Path, _SwatchKey]] = {}
    for colour, path in workspace.template_base_images(name, colours).items():
        with suppress(OSError):
            keys[colour] = (path, _SwatchKey.of(path, config))
    found = {colour: _SWATCH_CACHE.get(key) for colour, (_, key) in keys.items()}
    missing = [key for colour, (_, key) in keys.items() if found[colour] is None]
    saved = _load_swatches(workspace, missing)
    found |= {colour: saved[key] for colour, (_, key) in keys.items() if key in saved}
    unsampled = [(colour, path, key) for colour, (path, key) in keys.items() if not found[colour]]
    found |= _sample_and_save(workspace, unsampled, config)
    return {colour: hex_colour for colour, hex_colour in found.items() if hex_colour is not None}


def _sample_and_save(
    workspace: Workspace,
    unsampled: list[tuple[str, Path, _SwatchKey]],
    config: ColourMatrixTemplate,
) -> dict[str, str]:
    def sample(item: tuple[str, Path, _SwatchKey]) -> str | None:
        try:
            return _sample_hex(load_template_base(item[1]), config.bounding_box)
        except (OSError, ValueError):
            return None

    shades = map_concurrently(sample, unsampled, name="template-swatch")
    sampled = {
        (colour, key): shade
        for (colour, _, key), shade in zip(unsampled, shades, strict=True)
        if shade is not None
    }
    _keep(workspace, {key: shade for (_, key), shade in sampled.items()})
    return {colour: shade for (colour, _), shade in sampled.items()}


def _sample_hex(rgb: RGB, box: BoundingBox) -> str:
    red, green, blue = sample_swatch(rgb, box)
    return f"#{red:02x}{green:02x}{blue:02x}"


def swatches(workspace: Workspace, photo: Callable[[Path], RGB] = load_template_base) -> ColourHex:
    """Remembers each shade, and answers ``None`` for a template or photo without one."""

    @cache
    def colour_hex(template: str, colour: str) -> str | None:
        try:
            return template_swatch(workspace, template, colour, photo=photo)
        except (UserFacingError, OSError):
            return None

    return colour_hex
