import hashlib
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Literal, Protocol, Self

from PIL import Image

from etsy_listings.core.application.mockup_templates import (
    LayerDesign,
    PreviewGeometry,
    PreviewScene,
    compose_preview,
    require_template,
    saved_preview,
    unsaved_preview,
)
from etsy_listings.core.application.preparation.draft_rules import (
    EditorDraft,
    check_prepared_geometry,
    prepared_renderer,
)
from etsy_listings.core.application.preparation.previews import (
    EDITOR_ARTWORK_EDGE,
    QUICK_ARTWORK_EDGE,
    ApproximateLayer,
    approximate_scene,
    editor_preview,
)
from etsy_listings.core.bounded_cache import BoundedCache
from etsy_listings.core.errors import MissingError, UserFacingError
from etsy_listings.core.preparation.artifacts import (
    ArtifactError,
    Artifacts,
    Manifest,
    PreparationInputs,
)
from etsy_listings.core.preparation.position_fits import (
    FitRequest,
    PositionFit,
    PositionFits,
    positioned_quads,
    scene_map_content,
    template_boxes,
)
from etsy_listings.core.preparation.predictions import PredictionError
from etsy_listings.core.preparation.readiness import check_colour_photo_sizes
from etsy_listings.core.preparation.scene_cache import (
    PIXEL_DIGESTS,
    RememberedDigests,
    SceneCache,
)
from etsy_listings.core.preparation.scenes import Composition, PreparedLayer, lease_scene
from etsy_listings.core.render import (
    AnyTemplate,
    ColourMatrixTemplate,
    LayerBoxes,
    MarigoldRenderer,
    MultipleTemplate,
    PreparationRequiredError,
    encode_png,
    load_design,
    load_template_base,
    load_template_config,
    prepare_material_artwork,
    scene_colours,
)
from etsy_listings.core.render.config import BoundingBox, MarigoldAppearance
from etsy_listings.core.render.identity import (
    PHOTO_WARP_PNG_COMPRESSION,
    photo_warp_scene_identity,
    prepared_scene_identity,
)
from etsy_listings.core.render.maps import DerivedMaps
from etsy_listings.core.render.types import RGB, RGBA, FloatMap
from etsy_listings.core.telemetry import timed
from etsy_listings.core.workspace import Workspace
from etsy_listings.core.workspace.calibration import Calibration, CalibrationStore, MaskEdit
from etsy_listings.core.workspace.file_version import file_version, image_size, tree_version

SceneSize = Literal["editor", "full"]
"""How big a picture to answer. ``full`` is the photo's own resolution, what
``apply`` writes; ``editor`` is whatever the decoder's canvas makes of it, for
a canvas being dragged against. A Marigold scene already saved has one size."""


@dataclass(frozen=True)
class RenderedScene:
    png: bytes
    """The composed scene, encoded as the render stage writes it."""
    render_identity: str
    generation_id: str | None = None
    """Kept for promotion."""
    config_revision: str | None = None
    remembered: bool = False
    """Found under a digest from :class:`RememberedDigests`, not one this
    process computed: likely right, but not yet checked."""


@dataclass(frozen=True)
class SceneFrame:
    image: Image.Image
    interactive: bool = False
    """A Marigold draft's approximate composite, not the render it predicts."""


ScenePicture = RenderedScene | SceneFrame


@dataclass(frozen=True)
class EditorCanvas:
    """``scale`` is the decoded size as a fraction of the photo's true size."""

    base: RGB
    scale: float
    maps: DerivedMaps


class SceneImages(Protocol):
    def photo(self, path: Path) -> RGB: ...

    def design(self, path: Path) -> RGBA: ...

    def canvas(self, scene: PreviewScene) -> EditorCanvas: ...

    def artwork(self, path: Path, max_edge: int) -> tuple[RGBA, FloatMap]:
        """A design as a Marigold frame prints it, with its linear samples. It may be shrunk to
        ``max_edge``."""
        ...


class _DiskImages:
    def photo(self, path: Path) -> RGB:
        return load_template_base(path)

    def design(self, path: Path) -> RGBA:
        return load_design(path)

    def canvas(self, scene: PreviewScene) -> EditorCanvas:
        base = load_template_base(scene.photo.path)
        return EditorCanvas(base, 1.0, DerivedMaps(scene.derived_dir, scene.photo.map_key, base))

    def artwork(
        self,
        path: Path,
        max_edge: int,  # noqa: ARG002 -- the protocol lets it shrink; this one never does
    ) -> tuple[RGBA, FloatMap]:
        design = load_design(path)
        return design, prepare_material_artwork(design)


DISK_IMAGES: SceneImages = _DiskImages()


@dataclass(frozen=True)
class SceneLayers:
    colour: str | None
    design: LayerDesign
    boxes: LayerBoxes = field(default_factory=dict)


@dataclass(frozen=True)
class SceneDraft:
    """``document`` is the whole template as drawn: a drag may pass through
    a shape no ``template.yaml`` could hold, which only Marigold refuses."""

    geometry: PreviewGeometry
    document: Mapping[str, object]
    revision: str
    mask_edits: list[MaskEdit]
    design: Callable[[], Path]


class QuickScene(Protocol):
    """The scene drawn small, for a tile or canvas wanted before the full size is drawn."""

    approximate: ClassVar[bool]
    """Not what shrinking the full size gives, so it is shown only until that is drawn."""

    def frame(self) -> SceneFrame: ...

    def identity(self) -> str | None:
        """By file versions, for a frame wanted before the full scene's pixels are known.
        ``None`` when it can't be drawn small."""
        ...


@dataclass(frozen=True)
class EditorScene:
    """A photo-warp scene at the decoder's canvas size."""

    approximate: ClassVar[bool] = False

    scene: PreviewScene
    images: SceneImages

    def frame(self) -> SceneFrame:
        canvas = self.images.canvas(self.scene)
        return SceneFrame(
            compose_preview(
                self.scene,
                base=canvas.base,
                scale=canvas.scale,
                design=self.images.design,
                maps=canvas.maps,
            )
        )

    def identity(self) -> str | None:
        scene = self.scene
        try:
            photo_stamp = file_version(scene.photo.path)
            layer_parts = [
                [cfg.canonical_json(), str(path.resolve()).casefold(), list(file_version(path))]
                for cfg, path in zip(scene.layers, scene.designs, strict=True)
                if path is not None
            ]
        except OSError:
            return None
        payload = {
            "kind": "photo-warp-preview-v1",
            "photo": [str(scene.photo.path.resolve()).casefold(), list(photo_stamp)],
            "layers": layer_parts,
        }
        digest = hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()
        return f"sha256:{digest}"


Decoded = tuple[RGB, str, dict[Path, tuple[RGBA, str]]]
"""The photo and its digest, and each design with its own."""


@dataclass
class FullScene:
    """One full-size scene: the files it is drawn from, and its identity once their pixels are
    known. Nothing is decoded until :meth:`render` misses the cache."""

    workspace: Workspace
    photo: Path
    designs: list[Path]
    """As painted, one per layer."""
    images: SceneImages
    identify: Callable[[str, list[str]], str | None]
    """From the photo's digest and each design's; ``None`` while a position fit is unknown."""
    draw: Callable[[Decoded], tuple[str, bytes]]
    editor: QuickScene | None = None
    generation_id: str | None = None
    config_revision: str | None = None
    render_identity: str | None = field(default=None, init=False)
    remembered: bool = field(default=False, init=False)
    """:attr:`render_identity` came from :class:`RememberedDigests`: likely right, but not
    yet checked."""

    def look_up(self, *, remembered: bool) -> Self:
        """The identity from digests this process computed, else ``remembered`` ones."""
        store = RememberedDigests(self.workspace) if remembered else None
        self.remembered = False

        def digest(kind: str, path: Path) -> str | None:
            found = PIXEL_DIGESTS.digest(kind, path)
            if found is None and store is not None:
                found = store.recall(kind, path)
                self.remembered = self.remembered or found is not None
            return found

        photo = digest("photo", self.photo)
        designs = [d for path in self.designs if (d := digest("design", path)) is not None]
        known = photo is not None and len(designs) == len(self.designs)
        self.render_identity = self.identify(photo, designs) if known and photo else None
        return self

    @property
    def cached(self) -> bool:
        identity = self.render_identity
        return identity is not None and SceneCache(self.workspace).has(identity)

    def identity(self) -> str:
        """Drawn first when its files' pixels aren't known yet."""
        return self.render_identity or self.render().render_identity

    def png(self) -> bytes:
        return self.render().png

    def render(self) -> RenderedScene:
        png = self._kept()
        if png is None:
            self.render_identity, png = self.draw(self._decoded())
            self.remembered = False
        assert self.render_identity is not None
        return RenderedScene(
            png, self.render_identity, self.generation_id, self.config_revision, self.remembered
        )

    def was_wrong(self) -> bool:
        """Decodes the scene's files, which corrects the remembered digests, so a wrong answer
        is given once."""
        if self.render_identity is None or not self.remembered:
            return False
        shown = self.render_identity
        self._decoded()
        return self.look_up(remembered=False).render_identity != shown

    def _kept(self) -> bytes | None:
        identity = self.render_identity
        return None if identity is None else SceneCache(self.workspace).read(identity)

    def _decoded(self) -> Decoded:
        if not self.photo.is_file():
            raise MissingError("Selected target photo is missing")
        photo, digest = PIXEL_DIGESTS.decode_photo(self.photo, self.images.photo)
        designs = {
            path: PIXEL_DIGESTS.decode_design(path, self.images.design)
            for path in dict.fromkeys(self.designs)
        }
        store = RememberedDigests(self.workspace)
        store.remember("photo", self.photo)
        for path in designs:
            store.remember("design", path)
        return photo, digest, designs


def full_scene(
    workspace: Workspace, name: str, layers: SceneLayers, *, images: SceneImages, remembered: bool
) -> FullScene:
    """``remembered``: may answer from digests kept from before a restart, so only previews and
    what draws them ahead ask; nothing that renders or deploys does."""
    return _scene(workspace, name, layers, images).look_up(remembered=remembered)


def saved_scene(
    workspace: Workspace,
    name: str,
    layers: SceneLayers,
    *,
    size: SceneSize,
    images: SceneImages,
) -> ScenePicture:
    return _sized(_scene(workspace, name, layers, images), size)


def _scene(workspace: Workspace, name: str, layers: SceneLayers, images: SceneImages) -> FullScene:
    require_template(workspace, name)
    config = CalibrationStore(workspace).state(name).require()
    if isinstance(config.renderer, MarigoldRenderer):
        return _prepared(workspace, name, None, layers, images)
    scene = saved_preview(
        workspace, name, colour=layers.colour, design=layers.design, boxes=layers.boxes
    )
    return _photo_warp(workspace, scene, images)


def _sized(scene: FullScene, size: SceneSize) -> ScenePicture:
    if size == "editor" and scene.editor is not None:
        return scene.editor.frame()
    return scene.look_up(remembered=False).render()


def layer_artwork(
    workspace: Workspace, name: str, layers: SceneLayers, placement: str | None
) -> Path | None:
    require_template(workspace, name)
    config = CalibrationStore(workspace).state(name).require()
    for depicted, layer in scene_colours(config, layers.colour):
        if layer == placement:
            return layers.design(depicted)
    return None


def draft_scene(
    workspace: Workspace,
    name: str,
    draft: SceneDraft,
    *,
    size: SceneSize,
    images: SceneImages,
) -> ScenePicture:
    if not isinstance(draft.geometry.renderer, MarigoldRenderer):
        scene = unsaved_preview(workspace, name, draft.geometry, design=draft.design)
        return _sized(_photo_warp(workspace, scene, images), size)
    config = load_template_config(dict(draft.document))
    if size == "editor":
        return _editor_frame(workspace, name, draft, config, images)
    if draft.mask_edits:
        raise PreparationRequiredError("Save draft mask edits before full preview")
    layers = SceneLayers(draft.geometry.colour, lambda _colour: draft.design())
    return _sized(_prepared(workspace, name, config, layers, images), size)


def _editor_frame(
    workspace: Workspace, name: str, draft: SceneDraft, config: AnyTemplate, images: SceneImages
) -> SceneFrame:
    with _unusable_files_need_preparation(ArtifactError, PredictionError, OSError):
        image = editor_preview(
            workspace,
            name,
            EditorDraft(config, draft.revision, draft.mask_edits, draft.geometry.colour),
            base=images.photo,
            artwork=lambda: images.artwork(draft.design(), EDITOR_ARTWORK_EDGE),
        )
    return SceneFrame(image, interactive=True)


def _photo_warp(workspace: Workspace, scene: PreviewScene, images: SceneImages) -> FullScene:
    painted = [(cfg, path) for cfg, path in zip(scene.layers, scene.designs, strict=True) if path]

    def identify(photo_pixels: str, designs: list[str]) -> str:
        layers = [(cfg, digest) for (cfg, _), digest in zip(painted, designs, strict=True)]
        return photo_warp_scene_identity(photo_pixels=photo_pixels, layers=layers)

    def draw(decoded: Decoded) -> tuple[str, bytes]:
        photo, photo_pixels, designs = decoded

        @timed("photo_warp.render")
        def compose() -> bytes:
            image = compose_preview(
                scene,
                base=photo,
                scale=1.0,
                design=lambda path: designs[path][0],
                maps=DerivedMaps(scene.derived_dir, scene.photo.map_key, photo),
            )
            return encode_png(image, compression=PHOTO_WARP_PNG_COMPRESSION)

        identity = identify(photo_pixels, [designs[path][1] for _, path in painted])
        return identity, SceneCache(workspace).get_or_compose(identity, compose)

    return FullScene(
        workspace,
        scene.photo.path,
        [path for _, path in painted],
        images,
        identify,
        draw,
        editor=EditorScene(scene, images),
    )


_SKIP_DERIVED = frozenset({"derived"})


_Verified = tuple[Calibration, PreparationInputs, Manifest]
_VERIFIED_TEMPLATES: BoundedCache[tuple[object, ...], _Verified] = BoundedCache(128)


def _verified_template(workspace: Workspace, name: str) -> _Verified:
    def verify() -> _Verified:
        with CalibrationStore(workspace).lock(name):
            saved = CalibrationStore(workspace).read(name)
            checked = _verify_prepared_locked(workspace, name, saved.config, Artifacts(workspace))
        return saved, *checked

    try:
        stamps = (
            tree_version(workspace.template_dir(name), skip_dirs=_SKIP_DERIVED),
            file_version(workspace.template_config_file(name)),
            file_version(workspace.template_map_current(name)),
        )
    except OSError:
        return verify()
    key = (str(workspace.root).casefold(), name, *stamps)
    return _VERIFIED_TEMPLATES.get_or_compute(key, verify)


def _verify_prepared_locked(
    workspace: Workspace,
    name: str,
    saved_config: AnyTemplate,
    artifacts: Artifacts,
) -> tuple[PreparationInputs, Manifest]:
    if isinstance(saved_config, MultipleTemplate) and not saved_config.placements:
        raise PreparationRequiredError("Add a placement before preparing the template")
    try:
        inputs = artifacts.saved_inputs(name)
    except (UserFacingError, ValueError, OSError) as exc:
        raise PreparationRequiredError(str(exc)) from exc
    try:
        manifest = artifacts.inspect(name, inputs)
    except ArtifactError as exc:
        readiness = artifacts.readiness(name, inputs)
        raise PreparationRequiredError(readiness.message or str(exc)) from exc
    with _unusable_files_need_preparation(ArtifactError):
        check_colour_photo_sizes(workspace, name, saved_config, inputs)
    return inputs, manifest


def _check_photo(photo: Path, inputs: PreparationInputs, *, sized: bool) -> None:
    if not photo.is_file():
        raise MissingError("Selected target photo is missing")
    if sized and image_size(photo) != (inputs.photo.width, inputs.photo.height):
        raise PreparationRequiredError(
            "Shared colour photo dimensions differ from the main photo. "
            "Use matching photos or separate templates."
        )


def _stored_fits(
    workspace: Workspace, requests: Mapping[str | None, FitRequest]
) -> dict[str | None, PositionFit]:
    with _unusable_files_need_preparation(ArtifactError):
        found = {key: PositionFits(workspace).read(wanted) for key, wanted in requests.items()}
    return {key: fit for key, fit in found.items() if fit is not None}


@dataclass(frozen=True)
class PreparedEditorScene:
    """A Marigold scene at canvas size, each layer's maps fitted small to its own position."""

    approximate: ClassVar[bool] = True

    workspace: Workspace
    template: str
    inputs: PreparationInputs
    quads: Mapping[str | None, BoundingBox]
    photo: Path
    sources: Sequence[tuple[Path, str | None]]
    appearance: MarigoldAppearance
    images: SceneImages

    def frame(self) -> SceneFrame:
        with _unusable_files_need_preparation(ArtifactError, PredictionError, OSError):
            return SceneFrame(
                approximate_scene(
                    self.workspace,
                    self.images.photo(self.photo),
                    [
                        ApproximateLayer(request, *self.images.artwork(path, QUICK_ARTWORK_EDGE))
                        for path, request in self._layers()
                    ],
                    self.appearance,
                    base=self.images.photo,
                )
            )

    def identity(self) -> str | None:
        try:
            layers = [
                [request.key, str(path.resolve()).casefold(), list(file_version(path))]
                for path, request in self._layers()
            ]
            photo = [str(self.photo.resolve()).casefold(), list(file_version(self.photo))]
        except (ArtifactError, PredictionError, OSError):
            return None
        payload = {
            "kind": "marigold-preview-v1",
            "photo": photo,
            "layers": layers,
            "appearance": self.appearance.model_dump(mode="json"),
        }
        digest = hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()
        return f"sha256:{digest}"

    def _layers(self) -> list[tuple[Path, FitRequest]]:
        shown = {placement: self.quads[placement] for _, placement in self.sources}
        requests = PositionFits(self.workspace).requests(self.template, self.inputs, shown)
        return [(path, requests[placement]) for path, placement in self.sources]


def _prepared(
    workspace: Workspace,
    name: str,
    draft: AnyTemplate | None,
    painted: SceneLayers,
    images: SceneImages,
) -> FullScene:
    saved, inputs, manifest = _verified_template(workspace, name)
    config = draft if draft is not None else saved.config
    renderer = prepared_renderer(saved.config, config)
    check_prepared_geometry(config, renderer, inputs)
    depicted = painted.colour if isinstance(config, ColourMatrixTemplate) else None
    photo = workspace.scene_photo(name, depicted).path
    _check_photo(photo, inputs, sized=isinstance(config, ColourMatrixTemplate))
    sources = [
        (path, placement)
        for colour, placement in scene_colours(config, depicted)
        if (path := painted.design(colour)) is not None
    ]
    appearance = renderer.config.appearance
    positioned = positioned_quads(saved.config, painted.boxes)
    with _unusable_files_need_preparation(ArtifactError):
        requests = PositionFits(workspace).requests(name, inputs, positioned)

    def identify(photo_pixels: str, designs: list[str]) -> str | None:
        fits = _stored_fits(workspace, requests)
        if len(fits) != len(requests):
            return None
        return prepared_scene_identity(
            map_content=scene_map_content(manifest.content_digest, fits),
            placement_ids=[placement for _, placement in sources],
            artwork_digests=designs,
            photo_pixels=photo_pixels,
            appearance=appearance,
        )

    # Decoded without the template's lock held: lease_scene takes it again and refuses inputs
    # that changed meanwhile.
    def draw(decoded: Decoded) -> tuple[str, bytes]:
        base, photo_pixels, designs = decoded
        layers = [
            PreparedLayer(designs[path][0], placement, designs[path][1])
            for path, placement in sources
        ]
        composition = Composition(
            base, layers, appearance, photo_pixels=photo_pixels, boxes=painted.boxes
        )
        with (
            _unusable_files_need_preparation(ArtifactError),
            lease_scene(workspace, name, composition, expected=inputs) as scene,
        ):
            return scene.identity, scene.encoded(SceneCache(workspace))

    return FullScene(
        workspace,
        photo,
        [path for path, _ in sources],
        DISK_IMAGES,
        identify,
        draw,
        editor=PreparedEditorScene(
            workspace,
            name,
            inputs,
            {**template_boxes(saved.config), **positioned},
            photo,
            sources,
            appearance,
            images,
        ),
        generation_id=manifest.generation_id,
        config_revision=saved.revision,
    )


@contextmanager
def _unusable_files_need_preparation(*unusable: type[Exception]) -> Iterator[None]:
    """Prepared maps or evidence on disk that cannot be used are not a refusal
    of the request, but the same answer as preparation being needed."""
    try:
        yield
    except unusable as exc:
        raise PreparationRequiredError(str(exc)) from exc
