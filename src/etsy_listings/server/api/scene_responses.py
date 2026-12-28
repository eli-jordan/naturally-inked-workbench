"""A finished scene as an HTTP response, shared by the calibrator's and the
listing editors' preview routes. A rendered scene's ETag is its identity."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from typing import Literal

from fastapi.responses import Response
from PIL import Image

from etsy_listings.core.application.layer_previews import BaseScene, layered_scene
from etsy_listings.core.application.scene_previews import (
    FullScene,
    RenderedScene,
    SceneFrame,
    SceneLayers,
    ScenePicture,
    full_scene,
)
from etsy_listings.core.layers.images import BrokenLayers, DrawableLayers
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.imagecache import EDITOR_MAX_EDGE, PREVIEW_IMAGES
from etsy_listings.server.api.pictures import (
    WEBP,
    Caching,
    drawing,
    encode_webp,
    file_key,
    keep,
    kept,
    picture_response,
)

PreviewScale = Literal["editor", "full"]
"""How big a preview to render.

Two named sizes, not a pixel count from the client. ``full`` is the photo's
own resolution -- what ``apply`` will write, and what the Preview tab shows
when you have stopped adjusting and started judging. ``editor`` is the
downscale the canvas drags against, capped at
:data:`~etsy_listings.server.api.imagecache.EDITOR_MAX_EDGE`.

Naming the sizes rather than accepting an ``?max_edge=`` keeps the number the
server's business: each distinct base size grows its own pair of cached
derived maps in the template's ``_renderer/derived/``, so a client free to ask for any
width would quietly fill that directory with one pair per window size.
"""
ScenePreviewScale = Literal["tile", "editor", "full"]
"""Preview sizes for listing scenes.

``tile`` is a 360px gallery reel thumbnail (~15 KiB WebP); ``editor`` is the 900px
working preview (~90 KiB WebP); ``full`` is the lossless PNG ``apply`` writes.
"""

SCENE_PREVIEWS = "scene-previews"
"""The cache folder small copies of scenes are kept in."""
TILE_MAX_EDGE = 360
TILE_WEBP_QUALITY = 82


@dataclass(frozen=True)
class PreviewQuery:
    colour: str | None = None
    scale: ScenePreviewScale = "full"


@dataclass(frozen=True)
class ScenePreviewQuery:
    """A listing scene's preview query. ``v`` is a cache-buster the editor
    sends -- a signature of the saved design -- and is otherwise ignored."""

    colour: str | None = None
    scale: ScenePreviewScale = "full"
    v: str | None = None
    entry: str | None = None
    layers: bool = False
    """With ``entry``: draw that entry's layers over its scene."""


FRAME_WEBP_QUALITY = 88
FRAME_WEBP_METHOD = 1
"""Encoder effort, 0 (fastest) to 6. Low on purpose for uncached interactive
frames: this runs inside the frame budget of a drag, and the few percent of file
size a higher setting saves costs more milliseconds than the transfer does over
loopback."""

_ShrunkScale = Literal["tile", "editor"]


def _webp_name(identity: str, scale: _ShrunkScale) -> str:
    return f"{identity.removeprefix('sha256:')}{'.tile' if scale == 'tile' else ''}.webp"


def _cached_shrunk(identity: str, scale: _ShrunkScale, cache_dir: Path | None) -> bytes | None:
    hit = kept(_webp_name(identity, scale), cache_dir)
    if hit is None and scale == "tile":
        hit = _tile_from_editor(identity, cache_dir)
    return hit


def _tile_from_editor(identity: str, cache_dir: Path | None) -> bytes | None:
    editor = kept(_webp_name(identity, "editor"), cache_dir)
    if editor is None:
        return None
    with drawing(identity, cache_dir):
        tile = kept(_webp_name(identity, "tile"), cache_dir)
        if tile is None:
            image = _opened(editor).convert("RGB")
            image.thumbnail((TILE_MAX_EDGE, TILE_MAX_EDGE))
            tile = encode_webp(image, quality=TILE_WEBP_QUALITY)
            keep(_webp_name(identity, "tile"), tile, cache_dir)
        return tile


def _opened(picture: bytes) -> Image.Image:
    return Image.open(BytesIO(picture))


def _encode_shrunk_webp(
    identity: str, image: Image.Image, cache_dir: Path | None, *, scale: _ShrunkScale
) -> bytes:
    small = image.convert("RGB")
    small.thumbnail((EDITOR_MAX_EDGE, EDITOR_MAX_EDGE))
    editor = encode_webp(small)
    small.thumbnail((TILE_MAX_EDGE, TILE_MAX_EDGE))
    tile = encode_webp(small, quality=TILE_WEBP_QUALITY)
    # The tile first: a request that finds only the editor frame makes a softer tile from it.
    keep(_webp_name(identity, "tile"), tile, cache_dir)
    keep(_webp_name(identity, "editor"), editor, cache_dir)
    return tile if scale == "tile" else editor


def _shrunk_webp(
    identity: str,
    draw: Callable[[], Image.Image],
    cache_dir: Path | None,
    *,
    scale: _ShrunkScale,
) -> bytes:
    """``draw``'s picture, encoded at both sizes at once so the lightbox is ready after the
    gallery's tiles."""
    hit = _cached_shrunk(identity, scale, cache_dir)
    if hit is not None:
        return hit
    with drawing(identity, cache_dir):
        hit = _cached_shrunk(identity, scale, cache_dir)
        return hit or _encode_shrunk_webp(identity, draw(), cache_dir, scale=scale)


def warm_rendered_webp(scene: RenderedScene, cache_dir: Path | None) -> None:
    with suppress(OSError):
        _shrunk_webp(scene.render_identity, lambda: _opened(scene.png), cache_dir, scale="tile")


def _shrunk_response(
    identity: str,
    draw: Callable[[], Image.Image],
    scale: _ShrunkScale,
    caching: Caching,
    headers: dict[str, str] | None = None,
) -> Response:
    return picture_response(
        f"{identity}/{scale}",
        WEBP,
        lambda: _shrunk_webp(identity, draw, caching.cache_dir, scale=scale),
        caching,
        headers,
    )


def full_size_response(
    identity: str,
    png: Callable[[], bytes],
    scale: ScenePreviewScale,
    caching: Caching,
    headers: dict[str, str] | None = None,
) -> Response:
    """A full-size PNG, or a WebP shrunk from it. ``png`` is called only when neither the
    browser nor the cache holds what was asked for."""
    if scale == "full":
        return picture_response(identity, "image/png", png, caching, headers)
    return _shrunk_response(identity, lambda: _opened(png()), scale, caching, headers)


def png_file_response(
    path: Path, caching: Caching, *, scale: ScenePreviewScale = "full", identity: str | None = None
) -> Response:
    """An already-rendered PNG on disk. Without an ``identity`` its file version names it."""
    return full_size_response(identity or file_key(path), path.read_bytes, scale, caching)


def layered_response(
    workspace: Workspace,
    layers: BrokenLayers | DrawableLayers,
    base: BaseScene,
    scale: ScenePreviewScale,
    caching: Caching,
) -> Response:
    layered = layered_scene(workspace, layers, base)
    named = {"X-Render-Identity": layered.identity}
    return full_size_response(layered.identity, layered.png, scale, caching, named)


def scene_response(picture: ScenePicture) -> Response:
    """A frame is looked at once and thrown away, so it is encoded with the cheap codec. A full
    scene is the output being approved, so it is the PNG ``apply`` writes."""
    if isinstance(picture, SceneFrame):
        webp = encode_webp(picture.image, quality=FRAME_WEBP_QUALITY, method=FRAME_WEBP_METHOD)
        interactive = {"Cache-Control": "no-store", "X-Preview-Quality": "interactive"}
        return Response(webp, media_type=WEBP, headers=interactive if picture.interactive else None)
    return full_size_response(
        picture.render_identity, lambda: picture.png, "full", Caching(), _scene_headers(picture)
    )


def _scene_headers(scene: RenderedScene | FullScene) -> dict[str, str]:
    named = {
        "X-Render-Identity": scene.render_identity,
        "X-Map-Generation": scene.generation_id,
        "X-Calibration-Revision": scene.config_revision,
    }
    return {name: value for name, value in named.items() if value is not None}


def serve_saved_scene(
    workspace: Workspace,
    template: str,
    layers: SceneLayers,
    caching: Caching,
    *,
    scale: ScenePreviewScale = "full",
) -> Response:
    scene = full_scene(workspace, template, layers, images=PREVIEW_IMAGES, remembered=True)
    return serve_scene(scene, scale, caching)


def serve_scene(scene: FullScene, scale: ScenePreviewScale, caching: Caching) -> Response:
    """A shrunk scene whose full size isn't drawn yet is drawn small, under its own identity.
    That picture is served for as long as it is kept, or if it is approximate, until the full
    size is drawn."""
    editor = scene.editor
    if scale == "full" or editor is None or _is_shrunk(scene, scale, caching):
        return _full_scene_response(scene, scale, caching)
    identity = None if editor.approximate and scene.cached else editor.identity()
    if identity is None:
        return _full_scene_response(scene, scale, caching)
    if editor.approximate:
        caching = replace(caching, immutable=False)
    held = caching.if_none_match == f'"{identity}/{scale}"'
    if scene.cached and not held and _cached_shrunk(identity, scale, caching.cache_dir) is None:
        return _full_scene_response(scene, scale, caching)
    return _shrunk_response(
        identity, lambda: editor.frame().image, scale, caching, {"X-Render-Identity": identity}
    )


def _is_shrunk(scene: FullScene, scale: _ShrunkScale, caching: Caching) -> bool:
    known = scene.render_identity
    return known is not None and _cached_shrunk(known, scale, caching.cache_dir) is not None


def _full_scene_response(scene: FullScene, scale: ScenePreviewScale, caching: Caching) -> Response:
    if not scene.cached and (scale == "full" or not _is_shrunk(scene, scale, caching)):
        scene.render()
    return full_size_response(scene.identity(), scene.png, scale, caching, _scene_headers(scene))
