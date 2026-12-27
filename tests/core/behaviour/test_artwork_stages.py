"""Artwork resolution through the stages (ADR-0053): what the render and Printify
stages do with a listing's ``design:`` map.

Both stages ask `config/artwork.py`, and both key an artwork group by the
resolved file's *content hash* -- so a reshaped map that prints the same file
on every garment plans nothing, and a configuration that cannot resolve is a
``Blocked`` stage, never a ``ValueError`` that ends a ``--all`` batch.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image

from etsy_listings.core.clients.printify.fakes import FakePrintifyClient
from etsy_listings.core.clients.printify.models import ProductSpec, Shop
from etsy_listings.core.engine.run import plan_listings
from etsy_listings.core.engine.stages import STAGES
from etsy_listings.core.engine.stages.etsy_media import EtsyMediaStage
from etsy_listings.core.engine.stages.printify_product import PrintifyProductStage
from etsy_listings.core.engine.stages.render import RenderStage
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.builders import (
    a_context,
    a_lock,
    copy_listing,
    edit_garment_profile,
    edit_listing,
    set_etsy_shop_id,
)
from tests.support.pipeline import (
    DESIGN,
    ETSY_LISTING_ID,
    ETSY_SHOP_ID,
    PRINT_AREA,
    SHOP_ID,
    SIZES,
    a_catalog,
    an_etsy_shop,
    printify_ready,
)
from tests.support.pipeline import GARMENT_PROFILE as PROFILE
from tests.support.scenes import expected_scene
from tests.support.stages import StageRun

TONES = {"black": "dark", "blue-jean": "dark", "ivory": "light", "moss": "dark"}
PAIR = {"on-light": DESIGN, "on-dark": DESIGN}
BLACK_SCENE = {"template": "flat-lay-01", "colour": "black"}
BOX = [
    {"x": 10.0, "y": 10.0},
    {"x": 90.0, "y": 10.0},
    {"x": 90.0, "y": 90.0},
    {"x": 10.0, "y": 90.0},
]


@pytest.fixture
def printify() -> FakePrintifyClient:
    return FakePrintifyClient([Shop(id=SHOP_ID, title="My new store")])


@pytest.fixture
def rendering(workspace_root: Path) -> StageRun:
    return StageRun(a_context(workspace_root), [RenderStage()])


@pytest.fixture
def both(workspace_root: Path, printify: FakePrintifyClient) -> StageRun:
    """The render and the Printify stage together."""
    ctx = a_context(printify_ready(workspace_root), catalog=a_catalog(), printify=printify)
    return StageRun(ctx, [RenderStage(), PrintifyProductStage()])


@pytest.fixture
def product(both: StageRun) -> StageRun:
    both.stages = [PrintifyProductStage()]
    return both


def _will_run(run: StageRun) -> list[bool]:
    return [stage_plan.will_run for stage_plan in run.planned().plan.stage_plans]


def _another_design(root: Path, name: str) -> str:
    """A file of its own: the fixture's picture, but not the fixture's bytes."""
    ref = f"designs/{name}.png"
    (root / ref).write_bytes((root / DESIGN).read_bytes() + b"\x00")
    return ref


def _same_design(root: Path, name: str) -> str:
    ref = f"designs/{name}.png"
    shutil.copy(root / DESIGN, root / ref)
    return ref


def _write_template(root: Path, name: str, **document: object) -> None:
    directory = root / "mockup-templates" / name
    directory.mkdir(parents=True)
    (directory / "template.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    shutil.copy(root / "mockup-templates" / "flat-lay-01" / "black.png", directory / "scene.png")


def _colourless_scene(root: Path) -> None:
    renderer = {"type": "photo-warp", "config": {}}
    _write_template(root, "lifestyle-01", kind="single", bounding_box=BOX, renderer=renderer)


# ------------------------------------------------- the same bytes, another map


@pytest.mark.parametrize(
    "reshape",
    [
        lambda root: PAIR,
        lambda root: {"default": _same_design(root, "renamed")},
        lambda root: {"default": DESIGN, "moss": _same_design(root, "moss-copy")},
    ],
    ids=["a-pair-holding-one-file-twice", "renamed-file", "own-design-duplicating-the-base"],
)
def test_a_map_that_prints_the_same_bytes_plans_nothing(
    workspace_root: Path, both: StageRun, reshape
) -> None:
    both.apply()

    both.edit(design=reshape(workspace_root))

    assert _will_run(both) == [False, False]


def test_the_first_plan_after_upgrade_re_renders_the_same_bytes_and_uploads_nothing(
    workspace_root: Path,
) -> None:
    """ADR-0053 changes every render ``input_hash`` once: the recipe now names a
    layer's design by content hash, not by its ``design:`` key. The renders
    come out byte-identical, so the ``outputs`` axis is unchanged and Etsy
    receives nothing. The pre-upgrade hash is stood in for by any other value
    -- what matters is that the stage re-runs."""
    set_etsy_shop_id(workspace_root, ETSY_SHOP_ID)
    etsy = an_etsy_shop(listed=True)
    run = StageRun(
        a_context(workspace_root, etsy=etsy),
        [RenderStage(), EtsyMediaStage()],
        a_lock(remote={"etsy_listing_id": ETSY_LISTING_ID}),
    )
    outputs = run.apply().outputs
    uploads = len(etsy.uploads)

    run.lock.applied["render"]["input_hash"] = "sha256:written-before-a35"
    assert _will_run(run) == [True, False]

    assert run.apply().outputs == outputs
    assert len(etsy.uploads) == uploads
    assert _will_run(run) == [False, False]


def test_a_print_area_recorded_before_a35_needs_no_update(product: StageRun) -> None:
    """A lockfile written before ADR-0053 keyed each print area by its artwork
    name; the design hash and variant ids it holds are unchanged, so the
    product is left alone."""
    applied = product.apply().applied["printify_product"]
    applied["print_areas"] = [{"artwork": "default", **area} for area in applied["print_areas"]]

    assert product.plan().will_run is False


# ---------------------------------------------------------------- refusals


def _unclassified(colour: str):
    left = {c: tone for c, tone in TONES.items() if c != colour}
    return lambda root: edit_garment_profile(root, PROFILE, colors=left)


def _pair_with_a_colourless_scene(root: Path) -> None:
    _colourless_scene(root)
    edit_listing(root, design=PAIR, media=[BLACK_SCENE, {"template": "lifestyle-01"}])


def _pair_with_a_placement_yet_to_be_coloured(root: Path) -> None:
    """A calibrator placement not yet given a colour is not a colour any
    garment profile classifies."""
    placements = [{"colour": colour, "bounding_box": BOX} for colour in ("black", "")]
    _write_template(root, "chart-02", kind="multiple", placements=placements)
    edit_listing(root, design=PAIR, media=[BLACK_SCENE, {"template": "chart-02"}])


@pytest.mark.parametrize(
    ("arrange", "said"),
    [
        (_unclassified("moss"), ["Moss isn't marked light or dark", PROFILE]),
        (
            lambda root: edit_listing(root, design={"on-light": None, "on-dark": DESIGN}),
            ["Ivory is a light shirt"],
        ),
        (
            _pair_with_a_colourless_scene,
            ["'lifestyle-01' doesn't say which shirt colour it shows"],
        ),
        (_pair_with_a_placement_yet_to_be_coloured, ["chart-02"]),
        (
            lambda root: edit_listing(root, design={"default": "designs/not-there.png"}),
            ["designs/not-there.png"],
        ),
    ],
    ids=[
        "unclassified-colour",
        "needed-slot-empty",
        "colourless-scene",
        "colourless-placement",
        "missing-file",
    ],
)
def test_artwork_that_cannot_resolve_blocks_render(
    workspace_root: Path, rendering: StageRun, arrange, said: list[str]
) -> None:
    arrange(workspace_root)

    blocked = rendering.plan().blocked

    assert blocked is not None
    assert [phrase for phrase in said if phrase not in blocked] == []


def test_an_unclassified_colour_blocks_the_product(workspace_root: Path, product: StageRun) -> None:
    _unclassified("ivory")(workspace_root)

    assert "Ivory isn't marked light or dark" in (product.plan().blocked or "")


def test_an_unresolvable_listing_does_not_stop_the_batch(workspace_root: Path) -> None:
    """PRD 16: a refusal is a blocked stage on its own listing, and ``--all``
    carries on to the next one."""
    copy_listing(workspace_root, "paired", design={"on-light": None, "on-dark": DESIGN})
    ctx = a_context(workspace_root, printify=FakePrintifyClient([]))

    outcomes = plan_listings(ctx, ["paired", LISTING], STAGES).outcomes

    assert [outcome.ok for outcome in outcomes] == [True, True]
    paired, fixture = (
        next(sp for sp in outcome.planned.plan.stage_plans if sp.stage == "render")
        for outcome in outcomes
        if outcome.planned is not None
    )
    assert paired.blocked is not None
    assert fixture.will_run is True


# --------------------------------------------------- which file goes where


def test_a_colourless_single_scene_prints_default_in_single_mode(
    workspace_root: Path, rendering: StageRun
) -> None:
    _colourless_scene(workspace_root)
    rendering.edit(media=[{"template": "lifestyle-01"}])

    assert rendering.plan().blocked is None
    assert rendering.plan().will_run is True


def test_multiple_scene_layers_print_each_colours_own_file(
    workspace_root: Path, rendering: StageRun
) -> None:
    """Each placement resolves by the colour it depicts, so a chart showing
    black and moss reads both files when moss has its own design."""
    moss = _another_design(workspace_root, "moss-special")
    rendering.edit(
        design={"default": DESIGN, "moss": moss},
        media=[BLACK_SCENE, {"template": "colour-chart-01"}],
    )

    actions = rendering.plan().actions

    chart = next(a for a in actions if a.description == "render colour-chart-01")
    assert chart.inputs[:2] == (DESIGN, moss)


def _ids(*colours: str) -> list[int]:
    """The variant ids of every size of ``colours``."""
    order = list(TONES)
    return [1000 + order.index(c) * 10 + size for c in colours for size in range(len(SIZES))]


def _areas(root: Path, spec: ProductSpec) -> dict[str, list[int]]:
    """Each print area's variants under the design file it prints. The fake's
    upload ids are content-addressed, which is the real API's rule."""
    refs = {
        hashlib.sha256(path.read_bytes()).hexdigest()[:24]: f"designs/{path.name}"
        for path in (root / "designs").iterdir()
        if path.is_file()
    }
    return {
        refs[area.placeholders[0].images[0].id]: sorted(area.variant_ids)
        for area in spec.print_areas
    }


def test_two_files_are_two_print_areas_with_their_own_variants(
    workspace_root: Path, product: StageRun, printify: FakePrintifyClient
) -> None:
    light_ink = _another_design(workspace_root, "light-ink")
    product.edit(design={"on-light": DESIGN, "on-dark": light_ink})

    product.apply()

    [created] = printify.created
    assert len(printify.uploads) == 2
    assert len(created.print_areas) == 2
    assert _areas(workspace_root, created) == {
        DESIGN: _ids("ivory"),
        light_ink: _ids("black", "blue-jean", "moss"),
    }


def test_two_names_for_one_file_are_one_print_area(
    workspace_root: Path, product: StageRun, printify: FakePrintifyClient
) -> None:
    """Groups are keyed by content, not by ref: identical bytes under two
    names print as one area, and no print area shares an image with another."""
    product.edit(design={"on-light": DESIGN, "on-dark": _same_design(workspace_root, "same")})

    product.apply()

    [created] = printify.created
    [area] = created.print_areas
    assert sorted(area.variant_ids) == _ids(*TONES)


def test_an_own_design_with_a_new_file_re_renders_and_adds_one_print_area(
    workspace_root: Path, both: StageRun, printify: FakePrintifyClient
) -> None:
    """Giving moss its own file moves moss's variants into a print area of
    their own, and leaves every other colour's area as it was."""
    both.apply()
    moss = _another_design(workspace_root, "moss-special")
    both.edit(design={"default": DESIGN, "moss": moss})

    render, printify_product = both.planned().plan.stage_plans
    assert render.will_run is True
    assert render.reason == "design or template changed"
    assert printify_product.will_run is True
    both.apply()

    [updated] = printify.updated
    assert _areas(workspace_root, updated) == {
        DESIGN: _ids("black", "blue-jean", "ivory"),
        moss: _ids("moss"),
    }


# ------------------------------------------------------- previews = print

RED, GREEN, BLUE = "designs/red.png", "designs/green.png", "designs/blue.png"
INKS = {RED: (200, 30, 30), GREEN: (30, 200, 30), BLUE: (30, 30, 200)}


@pytest.mark.parametrize(
    ("design", "moss_is", "printed"),
    [
        # Moss marked light, so the black-and-moss chart shows both base files at once.
        (
            {"on-light": RED, "on-dark": BLUE},
            "light",
            {"black": BLUE, "blue-jean": BLUE, "ivory": RED, "moss": RED},
        ),
        (
            {"on-light": BLUE, "on-dark": BLUE, "moss": GREEN},
            "dark",
            {"black": BLUE, "blue-jean": BLUE, "ivory": BLUE, "moss": GREEN},
        ),
    ],
    ids=["base-slots", "a-colours-own-design"],
)
def test_every_listing_images_layer_shows_the_file_printify_prints_on_that_colour(
    workspace_root: Path,
    product: StageRun,
    printify: FakePrintifyClient,
    design: dict[str, str],
    *,
    moss_is: str,
    printed: dict[str, str],
) -> None:
    edit_garment_profile(workspace_root, PROFILE, colors={**TONES, "moss": moss_is})
    for ref, rgb in INKS.items():
        Image.new("RGBA", PRINT_AREA, (*rgb, 255)).save(workspace_root / ref)
    scenes = [{"template": "flat-lay-01", "colour": colour} for colour in TONES]
    product.edit(design=design, media=[*scenes, {"template": "colour-chart-01"}])

    product.apply()

    assert _areas(workspace_root, printify.created[0]) == {
        ref: _ids(*(colour for colour in TONES if printed[colour] == ref))
        for ref in set(printed.values())
    }
    client = TestClient(create_app(Workspace.discover(root_override=workspace_root)))

    def shown(**params: str) -> bytes:
        response = client.get(f"/api/listings/{LISTING}/scene-preview", params=params)
        assert response.status_code == 200, response.text
        return response.content

    for colour, ref in printed.items():
        assert shown(template="flat-lay-01", colour=colour) == expected_scene(
            workspace_root, "flat-lay-01", colour, {colour: ref}
        )
    assert shown(template="colour-chart-01") == expected_scene(
        workspace_root,
        "colour-chart-01",
        None,
        {"black": printed["black"], "moss": printed["moss"]},
    )


def test_a_partial_pair_that_every_colour_resolves_plans_with_the_warning(
    workspace_root: Path, both: StageRun
) -> None:
    """Acceptance 7: only dark colours are sold, so the empty light slot is
    needed by nobody. Nothing is blocked, and the editor warns that one base
    slot is all the listing uses."""
    dark = ["black", "blue-jean", "moss"]
    both.edit(
        design={"on-light": None, "on-dark": DESIGN},
        colors=dark,
        media=[{"template": "flat-lay-01", "colour": colour} for colour in dark],
    )

    client = TestClient(create_app(Workspace.discover(root_override=workspace_root)))
    issues = client.get(f"/api/listings/{LISTING}").json()["issues"]

    assert [p.blocked for p in both.planned().plan.stage_plans] == [None, None]
    assert _will_run(both) == [True, True]
    assert [(i["severity"], i["message"]) for i in issues if i["where"].startswith("Artwork")] == [
        (
            "warn",
            "Only the design for dark shirts is in use — no light shirt you sell needs the "
            "design for light shirts",
        )
    ]
