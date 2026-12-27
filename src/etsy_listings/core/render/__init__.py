"""Turning a design and a blank mockup photo into a composite: arrays and frozen
config in, an image out, with no I/O outside :mod:`~etsy_listings.core.render.io`
and :mod:`~etsy_listings.core.render.maps`.

Withheld: ``positions`` and ``maps``, imported directly."""

from etsy_listings.core.render.config import (
    AnyRenderer,
    AnyTemplate,
    BoundingBox,
    ColourMatrixTemplate,
    DisplaceConfig,
    LayerBoxes,
    MarigoldAppearance,
    MarigoldConfig,
    MarigoldInference,
    MarigoldRenderer,
    MultipleTemplate,
    PhotoWarpConfig,
    PhotoWarpRenderer,
    Placement,
    PlacementId,
    Point,
    PreparationRequiredError,
    RenderConfig,
    Renderer,
    ShadeConfig,
    SingleTemplate,
    TemplateConfig,
    dump_template_config,
    load_template_config,
    scene_colours,
    scene_layers,
)
from etsy_listings.core.render.io import (
    DesignValidationError,
    encode_png,
    load_design,
    load_template_base,
)
from etsy_listings.core.render.material import (
    MaterialLayer,
    MaterialMaps,
    prepare_material_artwork,
    render_marigold_scene,
)
from etsy_listings.core.render.pipeline import Layer, render_scene
from etsy_listings.core.render.swatch import sample_swatch
from etsy_listings.core.render.types import RGB, RGBA, FloatMap

__all__ = [
    "RGB",
    "RGBA",
    "AnyRenderer",
    "AnyTemplate",
    "BoundingBox",
    "ColourMatrixTemplate",
    "DesignValidationError",
    "DisplaceConfig",
    "FloatMap",
    "Layer",
    "LayerBoxes",
    "MarigoldAppearance",
    "MarigoldConfig",
    "MarigoldInference",
    "MarigoldRenderer",
    "MaterialLayer",
    "MaterialMaps",
    "MultipleTemplate",
    "PhotoWarpConfig",
    "PhotoWarpRenderer",
    "Placement",
    "PlacementId",
    "Point",
    "PreparationRequiredError",
    "RenderConfig",
    "Renderer",
    "ShadeConfig",
    "SingleTemplate",
    "TemplateConfig",
    "dump_template_config",
    "encode_png",
    "load_design",
    "load_template_base",
    "load_template_config",
    "prepare_material_artwork",
    "render_marigold_scene",
    "render_scene",
    "sample_swatch",
    "scene_colours",
    "scene_layers",
]
"""MaterialMaps carries an explicit photo origin and optional reference size for
compact preparation maps. The pure renderer returns the complete reference photo.

The public identity module provides decoded artwork and prepared scene
identities for CPU preview promotion; it imports no orchestration code.

The individual passes (``warp``/``displace``/``shade``/``export_many``) are
deliberately absent: they are the *inside* of ``render_scene``, goldened
per-pass so a pixel change can be attributed, and composing them in some other
order elsewhere is exactly what ADR-0012 exists to prevent. Import
``render.passes`` directly if you are testing one."""
