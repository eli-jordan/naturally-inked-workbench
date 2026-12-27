"""Calibrating a mockup template, called directly -- no ``TestClient``
(module-structure plan, PR 7).

What the rail lists and why a template is not calibrated yet, the kind a
folder of photos is given (and the colour slugs its filenames become,
ADR-0004), ``template.yaml`` read and saved, and the scene a preview
composites from saved or unsaved geometry. Status codes, the encoded preview
and the decode cache are the calibrator API tests' business.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml
from PIL import Image

from etsy_listings.core.application.mockup_templates import (
    CalibrationSave,
    PositionedListing,
    PreviewGeometry,
    assign_kind,
    colour_report,
    compose_preview,
    list_templates,
    positioned_listings,
    read_config,
    save_calibration,
    saved_preview,
    scaled,
    template_photo,
    unsaved_preview,
)
from etsy_listings.core.config.slug import SlugCollisionError
from etsy_listings.core.errors import ConflictError, MissingError, RefusedError
from etsy_listings.core.render.config import (
    DisplaceConfig,
    MultipleTemplate,
    Point,
    PreparationRequiredError,
    RenderConfig,
    ShadeConfig,
    SingleTemplate,
)
from etsy_listings.core.render.io import load_design, load_template_base
from etsy_listings.core.workspace.calibration import CalibrationStore
from etsy_listings.core.workspace.template_state import TemplateConfigMissingError
from etsy_listings.core.workspace.template_swatch import template_swatch
from etsy_listings.core.workspace.workspace import InvalidNameError, Workspace

from tests.support.marigold import marigold_template

BOX = (Point(x=0, y=0), Point(x=100, y=0), Point(x=100, y=100), Point(x=0, y=100))
CHART = "colour-chart-01"
FLAT = "flat-lay-01"


def _folder(workspace: Workspace, name: str, *filenames: str) -> Path:
    """A template as one comes into being: a folder of photos."""
    directory = workspace.root / "mockup-templates" / name
    directory.mkdir(parents=True, exist_ok=True)
    for filename in filenames:
        Image.new("RGB", (64, 80), (200, 60, 60)).save(directory / filename)
    return directory


def _photos(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.glob("*.png"))


def _design(workspace: Workspace):
    return lambda: workspace.design_file("take-a-hike")


def _saved_chart(workspace: Workspace) -> MultipleTemplate:
    config = read_config(workspace, CHART).config
    assert isinstance(config, MultipleTemplate)
    return config


def _overview(workspace: Workspace, name: str):
    return {t.name: t for t in list_templates(workspace)}[name]


class TestOverview:
    def test_a_calibrated_colour_matrix_lists_its_colours_photos_and_true_size(
        self, workspace: Workspace
    ) -> None:
        flat = _overview(workspace, FLAT)
        assert (flat.kind, flat.calibrated, flat.status_reason) == ("colour-matrix", True, None)
        assert flat.colours == ["black", "blue-jean", "ivory", "moss"]
        first = flat.photos[0]
        assert (first.colour, first.file) == ("black", "mockup-templates/flat-lay-01/black.png")
        assert (flat.width, flat.height) == (480, 576)

        photo = workspace.template_dir(FLAT) / "moss.png"
        photo.rename(photo.with_name("folded-hat-moss.png"))
        assert "folded-hat-moss" in _overview(workspace, FLAT).colours, (
            "a photo that kept an older template's name is listed by all of it"
        )

    def test_a_fixed_scene_has_one_uncoloured_photo(self, workspace: Workspace) -> None:
        chart = _overview(workspace, CHART)
        assert [(p.colour, p.file) for p in chart.photos] == [
            (None, "mockup-templates/colour-chart-01/scene.png")
        ]
        assert chart.colours == ["black", "moss"]

    def test_a_folder_with_no_config_needs_a_kind(self, workspace: Workspace) -> None:
        _folder(workspace, "fresh")
        fresh = _overview(workspace, "fresh")
        assert (fresh.kind, fresh.has_config, fresh.calibrated) == (None, False, False)
        assert fresh.status_reason == "no kind set"
        assert (fresh.width, fresh.height) == (None, None)

    @pytest.mark.parametrize(
        ("colours", "reason"),
        [
            ([], "no boxes"),
            (["", "moss"], "1 box has no colour"),
            (["", " "], "2 boxes have no colour"),
        ],
    )
    def test_an_unfinished_multiple_says_what_is_missing(
        self, workspace: Workspace, colours: list[str], reason: str
    ) -> None:
        config = _saved_chart(workspace)
        placements = [
            p.model_copy(update={"colour": c})
            for p, c in zip(config.placements, colours, strict=False)
        ]
        CalibrationStore(workspace).write_config(
            CHART, config.model_copy(update={"placements": placements})
        )
        assert _overview(workspace, CHART).status_reason == reason

    def test_an_unreadable_photo_leaves_the_template_listable(self, workspace: Workspace) -> None:
        broken = _folder(workspace, "broken")
        (broken / "scene.png").write_bytes(b"not a png")
        assert _overview(workspace, "broken").width is None


class TestAssignKind:
    @pytest.mark.parametrize(
        ("kind", "photos", "renamed"),
        [
            # The case-only rename goes via a staging name (Windows is case-blind).
            (
                "colour-matrix",
                ["Heather Grey.png", "Forest.png"],
                ["forest.png", "heather-grey.png"],
            ),
            ("single", ["some-shot.png"], ["scene.png"]),
            ("multiple", ["chart.png"], ["scene.png"]),
        ],
    )
    def test_a_kind_names_the_photos_and_starts_a_config(
        self, workspace: Workspace, kind: str, photos: list[str], renamed: list[str]
    ) -> None:
        directory = _folder(workspace, "messy", *photos)
        config = assign_kind(workspace, "messy", kind)
        assert config.kind == kind
        if isinstance(config, MultipleTemplate):
            assert config.placements == []
        else:
            assert len(config.bounding_box) == 4
        assert _photos(directory) == renamed
        assert read_config(workspace, "messy").config == config

    def test_exceptions_yaml_decides_the_slug(self, workspace: Workspace) -> None:
        exceptions = workspace.root / "exceptions.yaml"
        exceptions.write_text("Heather Grey: hthr-gry\n", encoding="utf-8")
        directory = _folder(workspace, "messy", "Heather Grey.png")
        assert [r.colour for r in colour_report(workspace, "messy")] == ["hthr-gry"]
        assign_kind(workspace, "messy", "colour-matrix")
        assert _photos(directory) == ["hthr-gry.png"]

    @pytest.mark.parametrize(
        ("kind", "photos", "error", "message"),
        [
            (
                "colour-matrix",
                ["Heather Grey.png", "Heather-Grey.png"],
                SlugCollisionError,
                "heather-grey",
            ),
            ("single", ["a.png", "b.png"], RefusedError, "single kind expects one photo, found 2"),
            ("single", [], RefusedError, "no photos in 'messy'"),
        ],
    )
    def test_photos_a_kind_cannot_take_are_refused_and_nothing_moves(
        self, workspace: Workspace, kind: str, photos: list[str], error: type, message: str
    ) -> None:
        directory = _folder(workspace, "messy", *photos)
        with pytest.raises(error, match=message):
            assign_kind(workspace, "messy", kind)
        assert _photos(directory) == photos
        assert not workspace.template_config_file("messy").exists()

    def test_a_configured_template_keeps_its_kind(self, workspace: Workspace) -> None:
        before = workspace.template_config_file(FLAT).read_bytes()
        change = CalibrationSave(
            config=SingleTemplate(renderer={"type": "photo-warp"}, bounding_box=BOX),
            expected_revision="any",
            request_id="kind",
        )
        with pytest.raises(ConflictError, match="delete it to change kind"):
            assign_kind(workspace, FLAT, "single")
        with pytest.raises(RefusedError, match="Template kind cannot be changed"):
            save_calibration(workspace, FLAT, change)
        assert workspace.template_config_file(FLAT).read_bytes() == before

    def test_an_unknown_template_and_an_unusable_name_are_refused(
        self, workspace: Workspace
    ) -> None:
        with pytest.raises(MissingError, match="no template 'nope'"):
            assign_kind(workspace, "nope", "single")
        with pytest.raises(InvalidNameError):
            assign_kind(workspace, "bad:name", "single")


class TestColourReport:
    def test_reports_each_photo_and_flags_a_filename_that_is_not_a_slug(
        self, workspace: Workspace
    ) -> None:
        photo = _folder(workspace, FLAT, "Heather Grey.png") / "Heather Grey.png"
        rows = {r.filename: (r.colour, r.clean) for r in colour_report(workspace, FLAT)}
        assert rows["black.png"] == ("black", True)
        assert rows["Heather Grey.png"] == ("heather-grey", False)
        assert photo.is_file(), "reporting only"

    def test_a_scene_is_not_a_colour(self, workspace: Workspace) -> None:
        assert all(r.filename != "scene.png" for r in colour_report(workspace, CHART))


class TestConfig:
    def test_a_saved_config_reads_back_with_when_it_was_written(self, workspace: Workspace) -> None:
        moved = read_config(workspace, FLAT).config.model_copy(update={"bounding_box": BOX})
        CalibrationStore(workspace).write_config(FLAT, moved)
        again = read_config(workspace, FLAT)
        assert again.config == moved
        written = workspace.template_config_file(FLAT).stat().st_mtime
        assert again.modified_at.timestamp() == pytest.approx(written)

    def test_a_folder_with_no_config_is_absent_not_broken(self, workspace: Workspace) -> None:
        _folder(workspace, "fresh", "black.png")
        with pytest.raises(TemplateConfigMissingError, match=r"no template.yaml for 'fresh'"):
            read_config(workspace, "fresh")
        with pytest.raises(TemplateConfigMissingError):
            saved_preview(workspace, "fresh", colour=None, design=lambda _colour: None)


class TestPreviewScene:
    def test_without_an_explicit_renderer_an_unprepared_marigold_template_is_refused(
        self, workspace_root: Path
    ) -> None:
        workspace = marigold_template(workspace_root)
        geometry = PreviewGeometry(kind="single", boxes=(BOX,))
        with pytest.raises(PreparationRequiredError, match="Marigold maps are required"):
            unsaved_preview(workspace, "shirt", geometry, design=_design(workspace))

    def test_unsaved_geometry_becomes_one_layer_per_box(self, workspace: Workspace) -> None:
        shade = ShadeConfig(enabled=False)
        geometry = PreviewGeometry(kind="multiple", boxes=(BOX, BOX), shade=shade)
        scene = unsaved_preview(workspace, CHART, geometry, design=_design(workspace))
        assert [layer.shade for layer in scene.layers] == [shade, shade]
        assert scene.photo.path == workspace.template_scene_image(CHART)

    def test_a_preview_is_refused_for_its_kind_then_its_design_then_its_photo(
        self, workspace: Workspace
    ) -> None:
        """The order the calibrator's route has always refused in."""
        asked: list[str] = []

        def unknown() -> Path:
            asked.append("design")
            raise LookupError("unknown test design")

        geometry = PreviewGeometry(kind="colour-matrix", colour="nope", boxes=(BOX,))
        with pytest.raises(RefusedError, match="expected a multiple preview body"):
            unsaved_preview(workspace, CHART, geometry, design=unknown)
        assert asked == []
        with pytest.raises(LookupError, match="unknown test design"):
            unsaved_preview(workspace, FLAT, geometry, design=unknown)
        with pytest.raises(MissingError, match="no mockup photo for colour 'nope'"):
            unsaved_preview(workspace, FLAT, geometry, design=_design(workspace))

    def test_saved_geometry_is_the_render_stages_with_each_colours_own_file(
        self, workspace: Workspace
    ) -> None:
        """A ``multiple`` scene's placements each name a colour, and a layer
        resolving to nothing is kept, bare, rather than dropped -- so the
        designs stay paired with the layers they print on (A35). A colour the
        template has no photo for is ignored."""
        config = _saved_chart(workspace)
        colours = [p.colour for p in config.placements]
        asked: list[str | None] = []
        design = workspace.design_file("take-a-hike")

        def per_colour(colour: str | None) -> Path | None:
            asked.append(colour)
            return design if colour == colours[0] else None

        scene = saved_preview(workspace, CHART, colour="black", design=per_colour)

        assert list(scene.layers) == [config.render_config_for(p) for p in config.placements]
        assert scene.photo.path.name == "scene.png"
        assert asked == colours
        assert list(scene.designs) == [design, *[None] * (len(colours) - 1)]

    def test_scaling_moves_the_box_and_the_displacement_with_the_canvas(self) -> None:
        cfg = RenderConfig(bounding_box=BOX, displace=DisplaceConfig(enabled=True, strength=0.8))
        smaller = scaled(cfg, 0.25)
        assert smaller.displace.strength == pytest.approx(0.2)
        assert smaller.bounding_box[2].x == pytest.approx(25)
        assert scaled(cfg, 1.0) is cfg
        # A box valid at true size survives a preview too small to hold it.
        assert scaled(cfg, 0.005).bounding_box[2].x == pytest.approx(0.5)

    def test_compose_paints_the_design_inside_the_scaled_box_and_reads_maps_only_when_asked(
        self, workspace: Workspace
    ) -> None:
        design = _design(workspace)
        scene = saved_preview(workspace, CHART, colour=None, design=lambda _colour: design())
        base = load_template_base(scene.photo.path)
        half = np.ascontiguousarray(base[::2, ::2])
        no_maps = tuple(
            layer.model_copy(update={"shade": ShadeConfig(enabled=False)}) for layer in scene.layers
        )
        image = compose_preview(
            replace(scene, layers=no_maps),
            base=half,
            scale=0.5,
            design=load_design,
            maps=SimpleNamespace(),  # Reading either map from it would fail.
        )
        assert image.size == (half.shape[1], half.shape[0])
        painted = np.asarray(image.convert("RGB"), dtype=np.int16)
        changed = np.abs(painted - half.astype(np.int16)).sum(axis=2) > 24
        _rows, cols = np.nonzero(changed)
        # The first placement starts at x=134 on the 960px photo: 67 at half.
        assert cols.min() >= 60


class TestPhotosAndSwatch:
    def test_a_colours_own_photo_or_the_templates_preview_photo(self, workspace: Workspace) -> None:
        assert template_photo(workspace, FLAT, "ivory").name == "ivory.png"
        assert template_photo(workspace, CHART, None).name == "scene.png"

    def test_no_photo_is_refused_naming_what_was_asked_for(self, workspace: Workspace) -> None:
        _folder(workspace, "empty")
        with pytest.raises(MissingError, match=r"no photo for 'empty'$"):
            template_photo(workspace, "empty", None)
        missing = "no photo for 'flat-lay-01' colour 'nope'"
        with pytest.raises(MissingError, match=missing):
            template_photo(workspace, FLAT, "nope")
        with pytest.raises(MissingError, match=missing):
            template_swatch(workspace, FLAT, "nope", photo=load_template_base)
        with pytest.raises(MissingError, match="is not a colour-matrix template"):
            template_swatch(workspace, CHART, "black", photo=load_template_base)

    def test_a_swatch_is_the_median_shade_inside_the_saved_box(self, workspace: Workspace) -> None:
        read: list[str] = []

        def photo(path: Path):
            read.append(path.name)
            return load_template_base(path)

        hex_colour = template_swatch(workspace, FLAT, "black", photo=photo)
        assert hex_colour.startswith("#")
        assert len(hex_colour) == 7
        assert read == ["black.png"]


# ------------------------------------------------- listings holding positions

_POSITION = {
    "bounding_box": [{"x": 0, "y": 0}, {"x": 9, "y": 0}, {"x": 9, "y": 9}, {"x": 0, "y": 9}]
}


def _positioned(workspace: Workspace, name: str, positions: object, **extra: object) -> None:
    """A copy of the fixture listing holding ``positions``, as the editor writes them."""
    document = yaml.safe_load(workspace.listing_file("take-a-hike").read_text(encoding="utf-8"))
    document.update(template_positions=positions, **extra)
    path = workspace.listing_file(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")


def test_positioned_listings_name_each_listing_and_its_placements(workspace):
    """Spec, *Recalibration*: the calibrator lists the listings holding positions
    for the template it saves -- one box, or the placements of a multiple chart."""
    first, second = "fixture-placement-1", "fixture-placement-2"
    charted = {CHART: {"placements": {second: _POSITION, first: _POSITION}}, FLAT: _POSITION}
    _positioned(workspace, "boxed", {FLAT: _POSITION})
    _positioned(workspace, "charted", charted)
    _positioned(workspace, "elsewhere", {CHART: {"placements": {"x": _POSITION}}})
    _positioned(workspace, "gone", {FLAT: _POSITION}, lifecycle="deleted")

    assert positioned_listings(workspace, FLAT) == [
        PositionedListing(listing="boxed", placements=()),
        PositionedListing(listing="charted", placements=()),
    ]
    assert positioned_listings(workspace, CHART) == [
        PositionedListing(listing="charted", placements=(first, second)),
        PositionedListing(listing="elsewhere", placements=("x",)),
    ]


def test_positioned_listings_read_only_what_they_can_and_write_nothing(workspace):
    """A listing the editor would refuse elsewhere still names its positions; one
    that cannot be read at all is not the calibrator's to report."""

    def files():
        listings = workspace.root / "listings"
        return {path: path.read_bytes() for path in listings.rglob("*") if path.is_file()}

    _positioned(workspace, "boxed", {FLAT: _POSITION}, garment_profile=None)
    broken = workspace.listing_file("broken")
    broken.parent.mkdir(parents=True)
    broken.write_text("template_positions: [unclosed", encoding="utf-8")
    before = files()

    boxed = PositionedListing(listing="boxed", placements=())
    assert positioned_listings(workspace, FLAT) == [boxed]
    assert positioned_listings(workspace, CHART) == []
    assert files() == before
    with pytest.raises(MissingError, match="no template"):
        positioned_listings(workspace, "no-such-template")
