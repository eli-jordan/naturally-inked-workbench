"""A gallery entry's layers drawn over its scene, for ``scene-preview?layers=1`` (technical
design, *API*): the picture every screen but the image editor shows."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from etsy_listings.core.config.media import CanvasShape
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.layers.canvas import blank_png, canvas_identity
from etsy_listings.core.layers.images import BrokenLayers, DrawableLayers, digest
from etsy_listings.core.layers.renderer import LayerRenderError
from etsy_listings.core.preparation.scene_cache import SceneCache
from etsy_listings.core.workspace import Workspace


class LayersNotDrawnError(RefusedError):
    """The layers have problems, or the renderer failed. The bare scene isn't answered in their
    place: the page shows it itself, and says so."""


@dataclass(frozen=True)
class LayeredScene:
    """What :func:`layered_scene` found. ``identity`` is known before anything is drawn, and
    the drawn picture is kept under it beside the scenes."""

    identity: str
    _cache: SceneCache = field(repr=False)
    _draw: Callable[[], bytes] = field(repr=False)

    def png(self) -> bytes:
        """The full-size picture, drawn only if it isn't kept already."""
        return self._cache.get_or_compose(self.identity, self._draw)


class BaseScene(Protocol):
    """The picture layers are drawn over, named before it is drawn when it can be."""

    def identity(self) -> str: ...

    def png(self) -> bytes: ...


@dataclass(frozen=True)
class BlankCanvas:
    shape: CanvasShape

    def identity(self) -> str:
        return canvas_identity(self.shape)

    def png(self) -> bytes:
        return blank_png(self.shape)


def layered_scene(
    workspace: Workspace, layers: BrokenLayers | DrawableLayers, base: BaseScene
) -> LayeredScene:
    """An image that can't be drawn is refused before its scene is made."""
    if isinstance(layers, BrokenLayers):
        raise LayersNotDrawnError(" ".join(layers.problems))
    drawn = layers.drawn()
    return LayeredScene(
        identity=f"sha256:{digest({'scene': base.identity(), **drawn})}",
        _cache=SceneCache(workspace),
        _draw=lambda: _draw(base.png(), layers, drawn),
    )


def _draw(scene: bytes, layers: DrawableLayers, drawn: dict[str, object]) -> bytes:
    with tempfile.TemporaryDirectory(prefix="layer-preview-") as folder:
        base, out = Path(folder) / "scene.png", Path(folder) / "layers.png"
        base.write_bytes(scene)
        try:
            layers.draw(base, out)
        except LayerRenderError as exc:
            raise LayersNotDrawnError(str(exc)) from exc
        # Node read the pictures and fonts after they were hashed: one replaced in between would
        # be kept under the old one's identity.
        if layers.drawn() != drawn:
            raise LayersNotDrawnError(
                "A picture or font in these layers changed while they were drawn. Load it again."
            )
        return out.read_bytes()
