"""The layer editor migration: entry ids preserve deployed stock images, the seed components are
written where missing, and the guitar pet listing's hand-made images become layered mockups."""

from __future__ import annotations

import json
import math
import shutil
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml
from PIL import Image, ImageChops

from etsy_listings.core.clients.etsy.fakes import FakeEtsyListingClient
from etsy_listings.core.engine.apply import execute
from etsy_listings.core.engine.context import RunContext
from etsy_listings.core.engine.lock import Lockfile, StageApplyResult
from etsy_listings.core.engine.plan import build_plan
from etsy_listings.core.engine.stages.etsy_media import IMAGE_IDS_KEY, EtsyMediaStage
from etsy_listings.core.engine.stages.render import RenderStage
from etsy_listings.core.layers.components import list_components, read_component
from etsy_listings.core.layers.files import GalleryImage, LayerFiles
from etsy_listings.core.layers.fonts import using_font_client
from etsy_listings.core.layers.renderer import LayerRenderer, using_renderer
from etsy_listings.core.layers.seeds import POLAROID, seed_components, write_seed
from etsy_listings.core.workspace import listing_documents
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.builders import (
    a_context,
    a_lock,
    copy_listing,
    edit_listing,
    listing_file,
    set_etsy_shop_id,
    write_sample,
)
from tests.support.google_fonts import PACIFICO, FakeGoogleFonts
from tests.support.scripts import load_script

SCRIPT = Path(__file__).parent.parent / "scripts" / "migrate_layer_editor.py"
STAGES = [RenderStage(), EtsyMediaStage()]
ETSY_LISTING_ID = 4572550919
SHOP_ID = 12345678
IDS = ["flat-lay-01-black", "flat-lay-01-blue-jean", "flat-lay-01-ivory", "flat-lay-01-moss"]


@pytest.fixture(scope="module")
def script() -> ModuleType:
    return load_script(SCRIPT)


@pytest.fixture
def migrate(
    script: ModuleType, workspace_root: Path, capsys: pytest.CaptureFixture[str]
) -> Migrate:
    def run(*args: str) -> str:
        capsys.readouterr()
        script.main([str(workspace_root), *args])
        return capsys.readouterr().out

    return run


Migrate = Callable[..., str]
"""Runs the script on a workspace and returns what it said."""


@pytest.fixture
def ctx(workspace_root: Path) -> RunContext:
    set_etsy_shop_id(workspace_root, SHOP_ID)
    edit_listing(workspace_root, etsy={"title": "", "variation_images": "flat-lay-01"})
    etsy = FakeEtsyListingClient()
    etsy.seed_listing(ETSY_LISTING_ID, shop_id=SHOP_ID)
    return a_context(workspace_root, etsy=etsy)


def _document(root: Path, listing: str = LISTING) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(listing_file(root, listing).read_text("utf-8"))
    return loaded


def _ids(root: Path, listing: str = LISTING) -> list[str | None]:
    return [e.get("id") if isinstance(e, dict) else None for e in _document(root, listing)["media"]]


def _without_ids(root: Path, listing: str = LISTING, **updates: Any) -> None:
    document = {**_document(root, listing), **updates}
    document["media"] = [
        {k: v for k, v in e.items() if k != "id"} if isinstance(e, dict) else e
        for e in document["media"]
    ]
    listing_file(root, listing).write_bytes(
        yaml.safe_dump(document, sort_keys=False).encode("utf-8")
    )


def _old_ref(entry_id: str) -> str:
    return entry_id.replace("flat-lay-01-", "flat-lay-01:")


def _deployed_before_ids(ctx: RunContext) -> Lockfile:
    lock = a_lock(remote={"etsy_listing_id": ETSY_LISTING_ID})
    deployed = execute(ctx, build_plan(ctx, LISTING, lock, STAGES), lock)
    applied = deployed.applied[EtsyMediaStage.name]
    old = deployed.fold(
        EtsyMediaStage.name,
        StageApplyResult(
            applied={
                **applied,
                "manifest": [{**e, "ref": _old_ref(e["ref"])} for e in applied["manifest"]],
                "variation_images": {
                    c: _old_ref(ref) for c, ref in applied["variation_images"].items()
                },
            },
            remote={
                IMAGE_IDS_KEY: {_old_ref(r): i for r, i in deployed.remote[IMAGE_IDS_KEY].items()}
            },
        ),
    )
    old.write(ctx.workspace.lock_file(LISTING))
    _without_ids(ctx.workspace.root)
    return deployed


def _lock(ctx: RunContext) -> Lockfile:
    lock = Lockfile.read(ctx.workspace.lock_file(LISTING))
    assert lock is not None
    return lock


def test_stock_migration_preserves_render_hash_scene_keys_and_deployed_manifest(
    migrate: Migrate, ctx: RunContext
) -> None:
    stage = RenderStage()
    before = stage.desired(ctx, LISTING, None)
    deployed = _deployed_before_ids(ctx)

    migrate()

    lock = _lock(ctx)
    assert lock.remote[IMAGE_IDS_KEY] == deployed.remote[IMAGE_IDS_KEY]
    assert lock.applied[EtsyMediaStage.name] == deployed.applied[EtsyMediaStage.name]
    assert set(lock.applied[EtsyMediaStage.name]["variation_images"].values()) == set(IDS)
    after = stage.desired(ctx, LISTING, lock)
    assert stage.review_hash(after) == stage.review_hash(before)
    assert [work.key for work in after.works] == [work.key for work in before.works]
    assert lock.applied[RenderStage.name] == deployed.applied[RenderStage.name]
    plans = build_plan(ctx, LISTING, lock, STAGES).plan.stage_plans
    assert not any(p.will_run for p in plans)


def test_every_mockup_entry_gets_an_id(migrate: Migrate, workspace_root: Path) -> None:
    copy_listing(workspace_root, "custom-pet", kind="custom", custom={"proofs": [{"model": "m"}]})
    _without_ids(
        workspace_root,
        "custom-pet",
        media=[
            {"template": "flat-lay-01", "colour": "black", "sample": {"id": "s1", "proof": "v1"}}
        ],
    )
    _without_ids(workspace_root, media=[*_document(workspace_root)["media"], "common-media/a.png"])

    migrate()

    assert _ids(workspace_root) == [*IDS, None]
    assert _document(workspace_root, "custom-pet")["media"] == [
        {
            "id": "flat-lay-01-black",
            "template": "flat-lay-01",
            "colour": "black",
            "sample": {"id": "s1", "proof": "v1"},
        }
    ]


def test_a_second_entry_on_the_same_template_and_colour_gets_a_new_id_and_uploads(
    migrate: Migrate, ctx: RunContext
) -> None:
    _deployed_before_ids(ctx)
    media = _document(ctx.workspace.root)["media"]
    _without_ids(ctx.workspace.root, media=[*media, media[0]])
    assert isinstance(ctx.etsy, FakeEtsyListingClient)
    uploads = len(ctx.etsy.uploads)

    migrate()

    assert _ids(ctx.workspace.root) == [*IDS, "flat-lay-01-black-2"]
    lock = _lock(ctx)
    execute(ctx, build_plan(ctx, LISTING, lock, STAGES), lock)
    assert len(ctx.etsy.uploads) == uploads + 1


@pytest.mark.parametrize(
    ("file", "data"),
    [
        ("listing.yaml", b"media: [\n"),
        ("listing.yaml", b"brief: \xff\n"),
        ("state.lock.json", b'{"remote": 1}'),
    ],
    ids=["broken-yaml", "not-utf-8", "broken-lockfile"],
)
def test_a_listing_that_cannot_be_read_is_left_alone_and_the_rest_migrate(
    migrate: Migrate, workspace_root: Path, file: str, data: bytes
) -> None:
    _without_ids(workspace_root)
    broken = copy_listing(workspace_root, "broken") / file
    broken.write_bytes(data)

    said = migrate()

    assert "broken: left alone: " in said
    assert f"{LISTING}: adding gallery ids" in said
    assert "graphic components: adding " in said
    assert broken.read_bytes() == data


def test_a_second_run_leaves_refs_alone_when_an_id_spells_another_old_ref(
    migrate: Migrate, workspace_root: Path
) -> None:
    """``flat-lay-01:black`` becomes ``flat-lay-01-black``, which is also the old ref of a
    colourless template of that name; that template's id is ``flat-lay-01-black-2``."""
    _without_ids(
        workspace_root,
        media=[{"template": "flat-lay-01", "colour": "black"}, {"template": "flat-lay-01-black"}],
    )
    manifest = [
        {"ref": "flat-lay-01:black", "hash": "sha256:a"},
        {"ref": "flat-lay-01-black", "hash": "sha256:b"},
    ]
    a_lock(
        applied={EtsyMediaStage.name: {"manifest": manifest, "variation_images": {}}},
        remote={IMAGE_IDS_KEY: {"flat-lay-01:black": 1, "flat-lay-01-black": 2}},
    ).write(Workspace.discover(root_override=workspace_root).lock_file(LISTING))

    migrate()
    migrate()

    lock = Lockfile.read(Workspace.discover(root_override=workspace_root).lock_file(LISTING))
    assert lock is not None
    assert lock.remote[IMAGE_IDS_KEY] == {"flat-lay-01-black": 1, "flat-lay-01-black-2": 2}


SEEDS = json.loads((SCRIPT.parents[1] / "src/ui/src/layers/core/seeds.json").read_bytes())


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _own_component(root: Path, name: str, data: bytes) -> Path:
    path = root / "graphic-components" / f"{name}.yaml"
    path.parent.mkdir()
    path.write_bytes(data)
    return path


def test_the_seed_components_read_back_as_the_editors_own(
    migrate: Migrate, workspace_root: Path
) -> None:
    said = migrate()

    assert f"{GUITAR}: no such listing" in said
    workspace = Workspace.discover(root_override=workspace_root)
    assert [summary.component.name for summary in list_components(workspace)] == [
        "Name tag",
        "Polaroid",
        "Polaroid · design",
        "Ribbon banner",
        "Round badge",
        "Speech bubble",
    ]
    for seed in SEEDS:
        read = read_component(workspace, seed["id"]).value
        assert read.model_dump(mode="json", exclude_none=True) == seed
    written = (workspace_root / "graphic-components" / "polaroid.yaml").read_bytes()
    assert yaml.safe_load(written)["variables"]["caption"] == {
        "label": "Caption",
        "kind": "text",
        "default": "your photo",
    }
    assert b"\r" not in written


def test_a_component_already_there_is_left_byte_for_byte(
    migrate: Migrate, workspace_root: Path
) -> None:
    before = b"# mine\nname: My ribbon\nsize: [100, 60]\nelements: []\n"
    mine = _own_component(workspace_root, "ribbon", before)

    said = migrate()

    assert mine.read_bytes() == before
    assert len(list(mine.parent.iterdir())) == len(SEEDS)
    assert "adding name-tag, polaroid, polaroid-design, round-badge, speech" in said


GUITAR = "custom-metal-guitar-pet"
OVERSIZE = "cc1717-woman-with-oversize-fit"
TATTOOS = "cc1717-man-with-tattoos-standing"
FENCE = "cc1717-hanging-on-fence"
TANK_PNG = "./gallery/tank-mustard-with-photo.png"
TACO_PNG = "./gallery/taco-ivory-with-photo.png"
SALEM_PNG = "./gallery/salem-butter-with-photo.png"
PNGS = [TANK_PNG, TACO_PNG, SALEM_PNG]
PHOTO = {"id": "q-photo", "type": "photo", "label": "Pet photo", "fills": "subject"}
PLAIN = {
    "id": f"{FENCE}-butter",
    "template": FENCE,
    "colour": "butter",
    "sample": {"id": "s4", "proof": "v2"},
}
KEPT = ["common-media/film.mp4", "common-media/size-guide.png", PLAIN]
GALLERY = [TANK_PNG, *KEPT, TACO_PNG, SALEM_PNG]
TANK, TACO, SALEM = f"{OVERSIZE}-mustard", f"{TATTOOS}-ivory", f"{FENCE}-butter-2"
MIGRATED = {1: TANK, 5: TACO, 6: SALEM}


SKY = (90, 160, 230)


def _mockup_template(root: Path, name: str, colours: list[str], width: int) -> None:
    """The fixture's flat lay, enlarged to a listing photo's size."""
    source = root / "mockup-templates" / "flat-lay-01"
    folder = root / "mockup-templates" / name
    folder.mkdir()
    document = yaml.safe_load((source / "template.yaml").read_bytes())
    with Image.open(source / "ivory.png") as photo:
        scale = width / photo.width
        larger = photo.resize((width, round(photo.height * scale)))
    for colour in colours:
        larger.save(folder / f"{colour}.png", compress_level=1)
    document["bounding_box"] = [
        {axis: value * scale for axis, value in corner.items()}
        for corner in document["bounding_box"]
    ]
    (folder / "template.yaml").write_bytes(yaml.safe_dump(document).encode())


def _pet_photo(path: Path) -> None:
    """Sky over grass, so a picture upside down or cut wrong shows."""
    photo = Image.new("RGB", (600, 800), SKY)
    photo.paste((60, 140, 60), (0, 500, 600, 800))
    photo.paste((120, 70, 30), (200, 200, 400, 600))
    photo.save(path)


def guitar_pet(root: Path, *, width: int = 2048) -> Path:
    """Adds a listing shaped like the seller's: hand-made pictures at positions 1, 5 and 6."""
    for template, colours in (
        (OVERSIZE, ["mustard"]),
        (TATTOOS, ["ivory"]),
        (FENCE, ["butter"]),
    ):
        _mockup_template(root, template, colours, width)
    folder = copy_listing(
        root,
        GUITAR,
        kind="custom",
        design={},
        colors=["butter", "ivory", "mustard"],
        custom={"brief": "A pet {subject} playing guitar.", "questions": [PHOTO]},
        media=GALLERY,
    )
    for name, colour in (("s2", (200, 40, 40)), ("s4", (40, 40, 200)), ("s5", (120, 20, 160))):
        sample = write_sample(
            root, name, proofs={"v2": ("2026-12-01T09:00:00Z", colour)}, listing=GUITAR
        )
        _pet_photo(sample / "pet.png")
        record = json.loads((sample / "sample.json").read_bytes())
        record["answers"] = {PHOTO["id"]: "pet.png"}
        (sample / "sample.json").write_bytes(json.dumps(record).encode())
    (folder / "gallery").mkdir()
    for ref in PNGS:
        (folder / ref).write_bytes(f"hand-made {ref}".encode())
    return folder


@pytest.fixture
def guitar(workspace_root: Path) -> Path:
    return guitar_pet(workspace_root)


def _media(root: Path) -> list[Any]:
    media: list[Any] = _document(root, GUITAR)["media"]
    return media


def _polaroid(root: Path, entry_id: str) -> dict[str, Any]:
    """The one layer the app reads for ``entry_id``."""
    workspace = Workspace.discover(root_override=root)
    saved = LayerFiles(workspace).read(GalleryImage(GUITAR, entry_id))
    (layer,) = saved.value.model_dump(mode="json")["layers"]
    found: dict[str, Any] = layer
    return found


def test_the_hand_made_images_become_mockups_with_a_polaroid_in_the_same_places(
    migrate: Migrate, ctx: RunContext, guitar: Path
) -> None:
    root = ctx.workspace.root
    _deployed_before_ids(ctx)
    _without_ids(root, GUITAR)
    before = _files(root)

    dry_run = migrate("--dry-run")

    assert _files(root) == before
    assert f"[dry run] {LISTING}: adding gallery ids" in dry_run
    assert "[dry run] graphic components: adding name-tag, polaroid" in dry_run

    migrate()

    media = _media(root)
    assert len(media) == len(GALLERY)
    assert media[1:4] == KEPT
    # A 580 x 700 card turned 6 degrees covers 650 x 757 px, and turned 5 degrees 639 x 748.
    # The photos are 2048 x 2458.
    for position, template, colour, sample, (x, y, rotation) in (
        (1, OVERSIZE, "mustard", "s2", (1653, 2010, 6)),
        (5, TATTOOS, "ivory", "s5", (1659, 444, -5)),
        (6, FENCE, "butter", "s4", (1659, 2014, 5)),
    ):
        entry_id = MIGRATED[position]
        assert f"image {position}" in dry_run
        assert entry_id in dry_run
        assert media[position - 1] == {
            "id": entry_id,
            "template": template,
            "colour": colour,
            "sample": {"id": sample, "proof": "v2"},
            "layers": f"./layers/{entry_id}.yaml",
        }
        assert _polaroid(root, entry_id) == {
            "id": "polaroid",
            "type": "component",
            "component": "polaroid",
            "x": x,
            "y": y,
            "rotation": rotation,
        }
    for ref in PNGS:
        assert (guitar / ref).read_bytes() == f"hand-made {ref}".encode()

    finished = _files(root)
    written = [listing_file(root), listing_file(root, GUITAR), ctx.workspace.lock_file(LISTING)]
    times = [path.stat().st_mtime_ns for path in written]

    again = migrate()

    assert _files(root) == finished
    assert [path.stat().st_mtime_ns for path in written] == times
    for ref in PNGS:
        assert f"{ref}: left alone: it is not in the gallery (already replaced" in again


def test_a_smaller_mockup_gets_a_smaller_polaroid(migrate: Migrate, workspace_root: Path) -> None:
    guitar_pet(workspace_root, width=1024)

    migrate()

    tank = _polaroid(workspace_root, TANK)
    assert (tank["x"], tank["y"], tank["scale"]) == (827, 1005, 0.5)


def _files_of_others(root: Path) -> dict[str, bytes]:
    changing = (f"listings/{GUITAR}/", "graphic-components/")
    return {path: data for path, data in _files(root).items() if not path.startswith(changing)}


def _render_identity(ctx: RunContext, listing: str) -> tuple[str, list[str]]:
    stage = RenderStage()
    desired = stage.desired(ctx, listing, None)
    return stage.review_hash(desired), [work.key for work in desired.works]


def test_other_listings_keep_their_files_and_render_identity(
    migrate: Migrate, ctx: RunContext, guitar: Path
) -> None:
    root = ctx.workspace.root
    other = copy_listing(root, "custom-cat", source=GUITAR)
    shutil.copytree(guitar / "samples", other / "samples")
    identities = [_render_identity(ctx, name) for name in (LISTING, "custom-cat")]
    files = _files_of_others(root)

    migrate()

    assert _files_of_others(root) == files
    assert [_render_identity(ctx, name) for name in (LISTING, "custom-cat")] == identities


def render_layered(ctx: RunContext, renderer: LayerRenderer) -> None:
    """Renders the guitar pet listing as a deploy does, with Google's fonts faked."""
    google = FakeGoogleFonts(files={("Gochi Hand", 400): PACIFICO.read_bytes()})
    with using_renderer(renderer), google.client() as client, using_font_client(client):
        lock = a_lock()
        execute(ctx, build_plan(ctx, GUITAR, lock, [RenderStage()]), lock)


def _drawn_over_the_scene(workspace: Workspace, entry_id: str) -> tuple[int, int, int, int]:
    """The box in which the layered image differs visibly from its bare mockup."""
    (entry,) = [
        e for e in _media(workspace.root) if isinstance(e, dict) and e.get("id") == entry_id
    ]
    sample = f"{entry['sample']['id']}-{entry['sample']['proof']}"
    scene_file = workspace.render_file(GUITAR, entry["template"], entry["colour"], sample)
    with (
        Image.open(workspace.layer_render_file(GUITAR, entry_id)) as layered,
        Image.open(scene_file) as scene,
    ):
        changed = ImageChops.difference(layered.convert("RGB"), scene.convert("RGB"))
    box = changed.convert("L").point(lambda level: 255 if level > 12 else 0).getbbox()
    assert box is not None
    return box


def _drawn_tilt(workspace: Workspace, entry_id: str) -> float:
    """The slope of the pet photo's top edge, in degrees; positive where the right side is lower,
    which is a card turned clockwise."""
    with Image.open(workspace.layer_render_file(GUITAR, entry_id)) as layered:
        flat = Image.new("RGB", layered.size, SKY)
        sky = ImageChops.difference(layered.convert("RGB"), flat).convert("L")
    sky = sky.point(lambda level: 255 if level == 0 else 0)
    box = sky.getbbox()
    assert box is not None
    left, _, right, _ = box
    quarter = (right - left) // 4
    tops = []
    for x in (left + quarter, right - quarter):
        column = sky.crop((x, 0, x + 1, sky.height)).getbbox()
        assert column is not None
        tops.append(column[1])
    return math.degrees(math.atan2(tops[1] - tops[0], right - left - 2 * quarter))


def _remove_taco(folder: Path) -> None:
    root = folder.parents[1]
    edit_listing(root, GUITAR, media=[e for e in GALLERY if e != TACO_PNG])


def _repeat_taco(folder: Path) -> None:
    edit_listing(folder.parents[1], GUITAR, media=[*GALLERY, TACO_PNG])


def _forget_the_photo(folder: Path) -> None:
    path = folder / "samples" / "s5" / "sample.json"
    path.write_bytes(json.dumps({**json.loads(path.read_bytes()), "answers": {}}).encode())


def _own_layer_file(folder: Path) -> None:
    (folder / "layers").mkdir()
    (folder / "layers" / f"{TACO}.yaml").write_bytes(b"layers: []\n")


@pytest.mark.parametrize(
    ("spoil", "reason"),
    [
        (_remove_taco, "is not in the gallery"),
        (_repeat_taco, "is in the gallery 2 times"),
        (lambda f: shutil.rmtree(f.parents[1] / "mockup-templates" / TATTOOS), TATTOOS),
        (
            lambda f: (f.parents[1] / "mockup-templates" / TATTOOS / "ivory.png").unlink(),
            "has no ivory photo",
        ),
        (lambda f: shutil.rmtree(f / "samples" / "s5"), "no sample s5"),
        (lambda f: (f / "samples/s5/proofs/v2.png").unlink(), "s5 has no proof v2"),
        (_forget_the_photo, "s5 has no photo"),
        (
            lambda f: edit_listing(f.parents[1], GUITAR, colors=["butter", "mustard"], media=PNGS),
            "colour 'ivory', which is not in colors",
        ),
        (_own_layer_file, f"layers/{TACO}.yaml already exists"),
    ],
    ids=[
        "gone",
        "twice",
        "template",
        "colour",
        "sample",
        "proof",
        "photo",
        "not-sold",
        "layer-file",
    ],
)
def test_an_image_that_isnt_as_expected_is_left_alone(
    migrate: Migrate, guitar: Path, spoil: Callable[[Path], object], reason: str
) -> None:
    workspace_root = guitar.parents[1]
    spoil(guitar)
    media = _media(workspace_root)
    layer_files = set(guitar.glob("layers/*"))

    said = migrate()

    (line,) = [line for line in said.splitlines() if TACO_PNG in line]
    assert "left alone" in line
    assert reason in line
    after = _media(workspace_root)
    assert [entry for entry in after if entry == TACO_PNG] == [e for e in media if e == TACO_PNG]
    layered = {guitar / e["layers"] for e in after if isinstance(e, dict) and "layers" in e}
    assert len(layered) == 2
    assert set(guitar.glob("layers/*")) - layer_files == layered


@pytest.mark.layers_node
def test_the_migrated_images_are_drawn_by_the_real_renderer(
    migrate: Migrate, ctx: RunContext, guitar: Path, layer_renderer: LayerRenderer
) -> None:
    migrate()

    render_layered(ctx, layer_renderer)

    for entry_id, top, tilt in ((TANK, False, 6), (TACO, True, -5), (SALEM, False, 5)):
        left, upper, right, lower = _drawn_over_the_scene(ctx.workspace, entry_id)
        # 70 px from the edges, less the card's soft shadow.
        assert 1325 - 30 <= left <= 1340
        assert 2048 - 72 <= right <= 2048 - 35
        near, far = (upper, lower) if top else (2458 - lower, 2458 - upper)
        assert 25 <= near <= 72
        assert 805 <= far <= 870
        assert _drawn_tilt(ctx.workspace, entry_id) == pytest.approx(tilt, abs=0.3)


@pytest.mark.parametrize(
    "mine",
    [b"name: Mine\nsize: [580, 700]\nelements: []\n", b"name: [\n"],
    ids=["other-variables", "unreadable"],
)
def test_a_polaroid_of_the_sellers_own_that_cannot_hold_the_photo_stops_every_image(
    migrate: Migrate, workspace_root: Path, guitar: Path, mine: bytes
) -> None:
    _own_component(workspace_root, "polaroid", mine)

    migrate()

    assert _media(workspace_root) == GALLERY
    assert not (guitar / "layers").exists()


def test_a_polaroid_the_seller_restyled_still_shows_the_photo_and_caption(
    migrate: Migrate, workspace_root: Path, guitar: Path
) -> None:
    path = workspace_root / "graphic-components" / "polaroid.yaml"
    write_seed(path, seed_components()[POLAROID])
    mine = yaml.safe_load(path.read_bytes())
    mine["variables"]["caption"]["default"] = "my pet"
    path.write_bytes(yaml.safe_dump(mine).encode())

    migrate()

    assert _polaroid(workspace_root, TANK)["values"] == {"caption": "your photo"}


def test_a_failed_write_leaves_that_image_as_it_was_and_a_later_run_finishes_it(
    migrate: Migrate, workspace_root: Path, guitar: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = listing_documents.write_yaml_atomic

    def refuse_taco(path: Path, document: Any, **kwargs: Any) -> None:
        if any(isinstance(e, dict) and e.get("id") == TACO for e in document["media"]):
            raise PermissionError("listing.yaml is open in another program")
        write(path, document, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(listing_documents, "write_yaml_atomic", refuse_taco)
        migrate()

    media = _media(workspace_root)
    assert media[4] == TACO_PNG
    assert media[5]["id"] == SALEM
    assert not (guitar / "layers" / f"{TACO}.yaml").exists()

    migrate()
    assert [_media(workspace_root)[p - 1]["id"] for p in MIGRATED] == list(MIGRATED.values())


def test_a_run_killed_between_its_two_writes_is_finished_by_the_next(
    migrate: Migrate, workspace_root: Path, guitar: Path
) -> None:
    listing = listing_file(workspace_root, GUITAR)
    before = listing.read_bytes()
    migrate()
    finished = _files(workspace_root)
    listing.write_bytes(before)

    migrate()

    assert _files(workspace_root) == finished
