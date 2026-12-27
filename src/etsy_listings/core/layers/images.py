"""A listing's layered images (technical design, *Render stage*, *Validation*): whether each can
be drawn, why not, and the drawing.

Python never evaluates a reference (technical design, *Principle*): the worker's ``issues``
answer says which pictures and fonts the resolved layers use and what they resolve to. That
answer is cached in ``.cache/layers/issues/<hash>.json``, keyed by everything it reads, so an
unchanged listing validates and plans without starting Node.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache, partial
from pathlib import Path
from typing import Any, Final

from PIL import Image

from etsy_listings.core.config.layers import ComponentCopy, LayerFile, layer_ref
from etsy_listings.core.config.listing import Listing
from etsy_listings.core.config.media import LayeredEntry, layered_entries
from etsy_listings.core.errors import UserFacingError
from etsy_listings.core.layers import stickers
from etsy_listings.core.layers.components import ComponentMissingError, read_component
from etsy_listings.core.layers.context import SavedListing, entry_context, find_entry
from etsy_listings.core.layers.files import GalleryImage, LayerFiles, UnreadableLayersError
from etsy_listings.core.layers.fonts import font_file
from etsy_listings.core.layers.pictures import picture_file
from etsy_listings.core.layers.renderer import (
    FontFile,
    Inspection,
    LayerScene,
    RenderJob,
    shared_renderer,
)
from etsy_listings.core.workspace.atomic import read_bytes_retrying, write_json_atomic
from etsy_listings.core.workspace.file_version import file_sha256
from etsy_listings.core.workspace.listing_documents import duplicate_field_names
from etsy_listings.core.workspace.template_swatch import swatches
from etsy_listings.core.workspace.workspace import Workspace

LAYERS_REVISION: Final = 1
"""Part of every layer hash and inspection key: bump it when what Python sends the renderer
changes shape, so every layered image re-renders once."""


def digest(document: object) -> str:
    """A sha256 over canonical JSON, without a prefix: it names cache files."""
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BrokenLayers:
    """The image has layers, and its bare scene must not pass for them."""

    problems: tuple[str, ...]
    """Why, as whole messages (``Image N: …``); any one blocks deploy (P7)."""


@dataclass(frozen=True)
class DrawableLayers:
    position: int
    """The entry's gallery position, counted from 1, which every message names."""
    layer_file: Path
    scene: LayerScene
    resolved: list[dict[str, Any]]
    """The core's resolved nodes."""
    assets: Mapping[str, Path]
    """Each picture the resolved layers draw, mapped to its file."""
    fonts: tuple[FontFile, ...]

    def files(self) -> tuple[Path, ...]:
        """The workspace files it draws. A bundled sticker ships with the app, outside the
        workspace."""
        pictures = (p for src, p in self.assets.items() if not src.startswith(stickers.PREFIX))
        return (self.layer_file, *pictures, *(font.file for font in self.fonts))

    def drawn(self) -> dict[str, object]:
        """What the image shows besides its scene, as its files are now: equal answers draw the
        same pixels. The resolved nodes are all the core draws, so they stand for the layers, the
        components and the context: a hidden layer or an unused answer changes nothing."""
        return {
            "resolved": self.resolved,
            "assets": {src: _file_hash(path) for src, path in self.assets.items()},
            "fonts": {f"{f.family}|{f.weight}": _file_hash(f.file) for f in self.fonts},
            **_drawn_by(),
        }

    def draw(self, base: Path, target: Path) -> None:
        """Writes the layers over the picture ``base``, whole or not at all. Layers are placed
        in the full-size scene's pixels, so ``base`` is that size. Raises
        :class:`~etsy_listings.core.layers.renderer.LayerRenderError`."""
        with Image.open(base) as picture:
            job = RenderJob(picture.size, base, self.scene, self.assets, self.fonts)
        target.parent.mkdir(parents=True, exist_ok=True)
        shared_renderer().render(job, target)


ImageLayers = BrokenLayers | DrawableLayers | None
"""``None`` for an image that is its bare scene."""


def _file_hash(path: Path) -> str:
    return f"sha256:{file_sha256(path)}"


def _drawn_by() -> dict[str, object]:
    return {"renderer": shared_renderer().identity(), "revision": LAYERS_REVISION}


def _inspect(workspace: Workspace, scene: LayerScene) -> Inspection:
    """The worker's ``issues`` answer for ``scene``, from the cache when it has it."""
    path = workspace.layer_issues_file(digest({"scene": scene.request(), **_drawn_by()}))
    try:
        return Inspection.of(json.loads(read_bytes_retrying(path)))
    except (FileNotFoundError, ValueError):
        answer = shared_renderer().inspect(scene)
        write_json_atomic(path, answer)
        return Inspection.of(answer)


_LONGEST_NAME = 40


def _sentences(found: Inspection, missing: dict[str, list[str]]) -> Iterator[str]:
    """One sentence per problem, however many layers have it, errors before missing values."""
    problems: dict[str, list[str]] = {}
    for issue in sorted(found.issues, key=lambda issue: str(issue["level"])):
        problems.setdefault(issue["message"], []).append(issue.get("node", ""))
    for message, layers in (problems | missing).items():
        names = [found.names[layer] for layer in dict.fromkeys(layers) if layer in found.names]
        yield f"{message}{_in_layers(names)}."


def _in_layers(names: list[str]) -> str:
    """`` (layer “Caption”)``, with a long text's name cut short."""
    flat = dict.fromkeys(" ".join(name.split()) for name in names)
    quoted = [f"“{n if len(n) <= _LONGEST_NAME else n[:_LONGEST_NAME] + '…'}”" for n in flat]
    if len(quoted) > 1:
        return f" (layers {', '.join(quoted[:-1])} and {quoted[-1]})"
    return f" (layer {quoted[0]})" if quoted else ""


class _CannotDrawError(Exception):
    """Its ``args`` are sentences, without the ``Image N: `` every message starts with."""


@contextmanager
def _noting(missing: dict[str, list[str]], layers: list[str]) -> Iterator[None]:
    """Notes why a file ``layers`` draw is missing, and carries on."""
    try:
        yield
    except UserFacingError as exc:
        missing[str(exc)] = layers


class LayeredImages:
    """One listing's images and their layers, opened once: ``listing.yaml``, each layer file and
    each graphic component are read at most once, when first needed. A listing without layers
    never starts Node, and neither do layers already inspected.

    ``config`` is the saved listing, when the caller has loaded it."""

    def __init__(self, workspace: Workspace, listing: str, config: Listing | None = None) -> None:
        self._workspace = workspace
        self._listing = listing
        self._saved = SavedListing(workspace, listing, config)
        self._component = cache(partial(read_component, workspace))
        self._colour_hex = swatches(workspace)
        self.image = cache(self._open)
        """The :data:`ImageLayers` of the image with an entry id."""

    def problems(self) -> list[str]:
        """Everything about the layers and the fields they read that blocks deploy (P7)."""
        images = [self.image(entry.id) for _, entry in layered_entries(self._saved.config.media)]
        found = [p for image in images if isinstance(image, BrokenLayers) for p in image.problems]
        duplicates = (
            duplicate_field_names(self._saved.source[1]) if self._saved.config.fields else ()
        )
        return found + [
            f"Listing field {name} is written twice in listing.yaml; give each field its own name."
            for name in duplicates
        ]

    def _open(self, entry_id: str) -> ImageLayers:
        position, entry = find_entry(self._listing, self._saved.config, entry_id)
        if entry.layers is None:
            return None
        try:
            return self._drawable(position, entry)
        except _CannotDrawError as exc:
            return BrokenLayers(tuple(f"Image {position}: {problem}" for problem in exc.args))

    def _drawable(self, position: int, entry: LayeredEntry) -> DrawableLayers:
        self._check_path(position, entry)
        path = self._workspace.layer_file(self._listing, entry.id)
        try:
            layers = LayerFiles(self._workspace).named(GalleryImage(self._listing, entry.id))
        except UnreadableLayersError as exc:
            problem = f"its layer file {entry.layers} can't be read: {exc.reason}."
            raise _CannotDrawError(problem) from exc
        scene = LayerScene(
            layers=[layer.model_dump(mode="json") for layer in layers.layers],
            components=self._components(layers),
            context=entry_context(self._saved, entry, self._colour_hex),
        )
        try:
            found = _inspect(self._workspace, scene)
        except UserFacingError as exc:
            raise _CannotDrawError(str(exc)) from exc
        assets: dict[str, Path] = {}
        fonts: list[FontFile] = []
        missing: dict[str, list[str]] = {}
        for src in found.srcs:
            with _noting(missing, found.drawing("src", src)):
                assets[src] = picture_file(self._workspace, src, self._listing)
        for family, weight in found.fonts:
            with _noting(missing, found.drawing("fontFamily", family)):
                file = font_file(self._workspace, family, weight)
                fonts.append(FontFile(family, weight, file))
        if problems := list(_sentences(found, missing)):
            raise _CannotDrawError(*problems)
        return DrawableLayers(position, path, scene, found.resolved, assets, tuple(fonts))

    def _check_path(self, position: int, entry: LayeredEntry) -> None:
        own = layer_ref(entry.id)
        if entry.layers == own:
            return
        problems = [f"its layers must be in {own}, not {entry.layers}."]
        entries = layered_entries(self._saved.config.media)
        first = next(at for at, other in entries if other.layers == entry.layers)
        if first != position:
            problems.append(f"shares its layer file with image {first}; each image needs its own.")
        raise _CannotDrawError(*problems)

    def _components(self, layers: LayerFile) -> list[dict[str, Any]]:
        """Every component the layers use, by id."""
        used = dict.fromkeys(c.component for c in layers.layers if isinstance(c, ComponentCopy))
        found: dict[str, dict[str, Any]] = {}
        problems: list[str] = []
        for component in used:
            try:
                found[component] = self._component(component).value.model_dump(mode="json")
            except ComponentMissingError:
                problems.append(f"uses the graphic component {component}, which doesn't exist.")
            except UserFacingError as exc:
                problems.append(str(exc))
        if problems:
            raise _CannotDrawError(*problems)
        return [found[component] for component in sorted(found)]
