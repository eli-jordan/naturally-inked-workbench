"""Prepared rendering through the listing engine, with durable synthetic maps."""

import pytest
from PIL import Image

from etsy_listings.core.application.listing_template_library import (
    DraftOrigin,
    create_listing_template,
)
from etsy_listings.core.application.scene_previews import DISK_IMAGES, SceneLayers, saved_scene
from etsy_listings.core.config.listing_validation import CheckInputs, check_listing
from etsy_listings.core.engine import (
    StageBlockedError,
    apply_listings,
    build_plan,
    execute,
    plan_listings,
)
from etsy_listings.core.engine.stages.render import PreparedRender, RenderStage
from etsy_listings.core.preparation import scenes
from etsy_listings.core.preparation.artifacts import Artifacts, Provenance, PublishOptions
from etsy_listings.core.render import (
    MaterialLayer,
    Point,
    PreparationRequiredError,
    encode_png,
    load_design,
    load_template_base,
    render_marigold_scene,
)
from etsy_listings.core.workspace import WorkspaceFacts
from etsy_listings.core.workspace.calibration import CalibrationStore
from etsy_listings.core.workspace.listing_documents import ListingDocuments
from etsy_listings.core.workspace.template_state import template_state
from etsy_listings.core.workspace.trees import remove_tree

from tests.support.builders import FIXTURE_LISTING, a_context, a_lock, edit_garment_profile
from tests.support.marigold import marigold_template, material_maps
from tests.support.pipeline import a_deployable_context, real_stages

STAGE = RenderStage()


class Shown:
    """The fixture listing showing one Marigold template, ``shirt``, through its render stage."""

    def __init__(self, root, kind="single", **listing):
        self.workspace = marigold_template(root, kind)
        media = {"media": [{"template": "shirt"}]}
        ListingDocuments(self.workspace).edit(
            FIXTURE_LISTING, lambda document: {**document, **media, **listing}
        )
        self.ctx = a_context(root)

    @property
    def config(self):
        return template_state(self.workspace, "shirt").require()

    @property
    def output(self):
        return self.workspace.render_file(FIXTURE_LISTING, "shirt", None)

    def recalibrate(self, **changes):
        config = self.config.model_copy(update=changes)
        CalibrationStore(self.workspace).write_config("shirt", config)

    def move_box(self):
        self.recalibrate(bounding_box=(Point(x=13, y=12), *self.config.bounding_box[1:]))

    def publish(self, maps=None, **options):
        """Publish ``maps`` per placement, plain ones by default."""
        artifacts = Artifacts(self.workspace)
        ids = [p.id for p in getattr(self.config, "placements", ())] or [None]
        inputs = artifacts.saved_inputs("shirt", evidence=dict.fromkeys(ids, "a" * 64))
        return artifacts.publish(
            "shirt",
            inputs,
            maps or {placement: material_maps((64, 64)) for placement in ids},
            current_inputs=lambda: inputs,
            options=PublishOptions(**options),
        )

    def desired(self):
        return STAGE.desired(self.ctx, FIXTURE_LISTING, None)

    def _planned(self, lock):
        return build_plan(self.ctx, FIXTURE_LISTING, lock or a_lock(), (STAGE,))

    def plan(self, lock=None):
        return self._planned(lock).plan.stage_plans[0]

    def apply(self, lock=None):
        return execute(self.ctx, self._planned(lock), lock or a_lock())

    def authored(self, design):
        """The scene the editor draws with ``design`` on every layer."""
        layers = SceneLayers(None, lambda _colour: design)
        return saved_scene(self.workspace, "shirt", layers, size="full", images=DISK_IMAGES)


@pytest.fixture
def prepared(workspace_root):
    shown = Shown(workspace_root)
    shown.publish()
    return shown


def test_missing_maps_refuse_the_check_the_plan_and_the_preview_alike(workspace_root):
    shown = Shown(workspace_root)
    refusal = shown.plan().blocked
    assert refusal == "Prepare the template first"

    listing = shown.workspace.load_listing(FIXTURE_LISTING)
    facts = WorkspaceFacts.gather(shown.workspace)
    issues = check_listing(
        listing,
        CheckInputs(
            garment_profile=facts.garment_profile(listing.garment_profile),
            garment_profile_names=facts.garment_profile_names,
            templates=facts.templates,
        ),
        design_paths={},
    )
    assert refusal in [issue.message for issue in issues]
    with pytest.raises(PreparationRequiredError) as error:
        shown.authored(shown.workspace.design_file("take-a-hike"))
    assert str(error.value) == refusal


def test_unprepared_reference_can_be_saved_as_reusable_listing_template(workspace_root):
    workspace = Shown(workspace_root).workspace
    origin = DraftOrigin(listing=FIXTURE_LISTING)
    assert create_listing_template(workspace, "ready-for-artwork", origin).saved
    assert workspace.load_listing_template("ready-for-artwork").media[0].template == "shirt"


def test_a_render_stays_current_through_changes_that_paint_nothing_new(prepared):
    assert prepared.plan().blocked is None
    first = prepared.apply()
    assert prepared.output.is_file()
    assert not prepared.plan(first).will_run
    assert prepared.apply(first).input_hash() == first.input_hash()

    provenance = Provenance(engine_version="compatible-new", installation_id="tomorrow")
    prepared.publish(provenance=provenance)
    assert not prepared.plan(first).will_run

    remove_tree(prepared.workspace.cache())
    restored = prepared.apply(first)
    assert restored.applied["render"] == first.applied["render"]
    assert restored.outputs == first.outputs

    template = prepared.workspace.template_config_file("shirt")
    template.write_text(
        "# formatting only\n" + template.read_text(encoding="utf-8"), encoding="utf-8"
    )
    design = prepared.workspace.design_file("take-a-hike")
    design.write_bytes(design.read_bytes() + b"ignored png trailer")
    assert not prepared.plan(first).will_run


def test_numerical_map_content_and_appearance_change_render_identity(prepared):
    original = prepared.desired()
    lock = prepared.apply()
    maps = material_maps((64, 64))
    maps.visibility[:, :32] = 0
    prepared.publish({None: maps})
    changed = prepared.desired()
    assert original.works[0].current_hash != changed.works[0].current_hash
    assert prepared.plan(lock).will_run

    renderer = prepared.config.renderer
    appearance = renderer.config.appearance.model_copy(update={"lighting_strength": 0.0})
    config = renderer.config.model_copy(update={"appearance": appearance})
    prepared.recalibrate(renderer=renderer.model_copy(update={"config": config}))
    painted = prepared.desired()
    assert changed.works[0].current_hash != painted.works[0].current_hash


def test_matching_preview_promotes_exact_bytes_without_composition(prepared, monkeypatch):
    desired = prepared.desired()
    work = desired.works[0]
    authoring = prepared.authored(work.layers[0].design)
    assert authoring.render_identity == work.current_hash
    STAGE.preview(prepared.ctx, desired, None)
    preview = prepared.workspace.preview_file(
        FIXTURE_LISTING, "shirt", None, authoring.render_identity.removeprefix("sha256:")
    )
    assert preview.read_bytes() == authoring.png

    def unexpected_render(*args, **kwargs):
        raise AssertionError("matching preview must be promoted")

    monkeypatch.setattr(scenes, "render_marigold_scene", unexpected_render)
    STAGE.apply(prepared.ctx, desired)
    assert prepared.output.read_bytes() == authoring.png


@pytest.mark.parametrize(("change", "message"), [("design", "changed"), ("box", "out of date")])
def test_a_preview_is_not_promoted_once_its_scene_has_changed(prepared, change, message):
    desired = prepared.desired()
    STAGE.preview(prepared.ctx, desired, None)
    if change == "design":
        Image.new("RGBA", (64, 64), "red").save(desired.works[0].layers[0].design)
    else:
        prepared.move_box()
    with pytest.raises(StageBlockedError, match=message):
        STAGE.apply(prepared.ctx, desired)
    assert not prepared.output.exists()


def test_stale_geometry_blocks_every_required_scene_with_shared_refusal(prepared):
    prepared.move_box()
    refusal = prepared.plan().blocked
    facts = WorkspaceFacts.gather(prepared.workspace)
    assert refusal == facts.templates["shirt"].preparation_error
    assert "out of date" in refusal


def test_one_missing_multiple_archive_blocks_the_whole_listing(workspace_root):
    shown = Shown(workspace_root, "multiple")
    generation = shown.publish().generation_id
    shown.workspace.template_map_file("shirt", generation, "right-shirt").unlink()
    refusal = shown.plan().blocked
    assert "prepare" in refusal.lower()
    facts = WorkspaceFacts.gather(shown.workspace)
    assert refusal == facts.templates["shirt"].preparation_error
    assert not shown.output.exists()


def test_multiple_placements_resolve_actual_artwork_and_preserve_paint_order(workspace_root):
    # A35: a placement's artwork is the file its colour resolves to.
    shown = Shown(
        workspace_root,
        "multiple",
        colors=["black", "ivory"],
        design={
            "default": "designs/take-a-hike.png",
            "black": "designs/red.png",
            "ivory": "designs/blue.png",
        },
    )
    red, blue = (workspace_root / "designs" / f"{name}.png" for name in ("red", "blue"))
    Image.new("RGBA", (16, 16), "red").save(red)
    Image.new("RGBA", (16, 16), "blue").save(blue)
    placements = [
        placement.model_copy(update={"colour": colour})
        for placement, colour in zip(shown.config.placements, ["black", "ivory"], strict=True)
    ]
    shown.recalibrate(placements=placements)
    left, right = material_maps((64, 64)), material_maps((64, 64))
    right.visibility[:, :32] = 0
    shown.publish({"left-shirt": left, "right-shirt": right})

    work = shown.desired().works[0]
    assert work.current_hash != shown.authored(red).render_identity
    first = shown.apply()
    expected = render_marigold_scene(
        load_template_base(work.base_image),
        [
            MaterialLayer(load_design(red), left, "left-shirt"),
            MaterialLayer(load_design(blue), right, "right-shirt"),
        ],
        appearance=shown.config.renderer.config.appearance,
    )
    assert shown.output.read_bytes() == encode_png(expected, compression=1)

    shown.recalibrate(placements=placements[::-1])
    reversed_plan = shown.plan(first)
    assert reversed_plan.will_run
    assert reversed_plan.blocked is None


def test_shared_colour_scenes_use_each_target_photo_without_inference(workspace_root):
    colours = ["navy", "ivory"]
    # Every colour a listing sells needs a tone in its garment profile (A35).
    dark = dict.fromkeys(["black", "blue-jean", "moss", "navy"], "dark")
    edit_garment_profile(workspace_root, "comfort-colors-1717", colors={**dark, "ivory": "light"})
    media = [{"template": "shirt", "colour": colour} for colour in colours]
    shown = Shown(workspace_root, "colour-matrix", colors=colours, media=media)
    maps = material_maps((64, 64))
    shown.publish({None: maps})
    works = shown.desired().works
    shown.apply()
    for work in works:
        assert isinstance(work.render, PreparedRender)
        expected = render_marigold_scene(
            load_template_base(work.base_image),
            [MaterialLayer(load_design(work.layers[0].design), maps)],
            appearance=work.render.appearance,
        )
        assert work.output.read_bytes() == encode_png(expected, compression=1)
    first, second = works
    assert first.render.identity != second.render.identity


def test_full_pipeline_repeat_apply_is_idle_and_render_recovery_does_not_reupload(workspace_root):
    ctx = a_deployable_context(workspace_root)
    shown = Shown(workspace_root)
    shown.publish()

    def due():
        planned = plan_listings(ctx, [FIXTURE_LISTING], real_stages()).outcomes[0].planned.plan
        return [stage.stage for stage in planned.stage_plans if stage.will_run]

    def writes_after_apply():
        outcome = apply_listings(ctx, [FIXTURE_LISTING], real_stages()).outcomes[0]
        assert outcome.ok, outcome.error
        printify, etsy = ctx.printify, ctx.etsy
        made = (printify.uploads, printify.created, printify.updated, printify.published)
        return [len(calls) for calls in (*made, etsy.uploads, etsy.updated)]

    first = writes_after_apply()
    assert due() == []
    assert writes_after_apply() == first
    remove_tree(shown.output.parent)
    assert due() == ["render", "etsy_media"]
    assert writes_after_apply()[:5] == first[:5]
