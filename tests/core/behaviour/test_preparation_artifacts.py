from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from threading import Event

import numpy as np
import pytest
from PIL import Image

from etsy_listings.core.errors import UserFacingError
from etsy_listings.core.preparation import artifacts
from etsy_listings.core.preparation.artifacts import (
    ArtifactError,
    Artifacts,
    Manifest,
    PreparationInputs,
    Provenance,
    PublishOptions,
    StalePreparationError,
)
from etsy_listings.core.preparation.numerics import (
    Evidence,
    EvidenceIdentity,
    Placement,
    plan_crop,
    prepare,
)
from etsy_listings.core.render import MarigoldAppearance, MaterialLayer, render_marigold_scene
from etsy_listings.core.render.material import MaterialMaps
from etsy_listings.core.workspace import Workspace
from etsy_listings.core.workspace.calibration import (
    AutomaticMask,
    CalibrationStore,
    MaskPhotoMismatchError,
)
from etsy_listings.core.workspace.trees import remove_tree

from tests.support.marigold import (
    marigold_template,
    material_maps,
    preparation_inputs,
    rewrite_map_manifest,
)

INPUTS = preparation_inputs()
PAIR = preparation_inputs(("left", "right"))
ARRAYS = (
    "material",
    "visibility",
    "estimated",
    "photographic",
    "texture",
    "residual",
    "patch_ids",
)


@pytest.fixture
def store(ws: Workspace) -> Artifacts:
    return Artifacts(ws)


def _publish(
    store: Artifacts,
    inputs: PreparationInputs = INPUTS,
    maps: MaterialMaps | None = None,
    **options,
) -> Manifest:
    """Publish a generation of ``inputs`` with ``maps``, or plain ones, for every placement."""
    maps = maps or material_maps((inputs.photo.width, inputs.photo.height))
    return store.publish(
        "shirt",
        inputs,
        {placement.id: maps for placement in inputs.placements},
        current_inputs=lambda: inputs,
        options=PublishOptions(**options),
    )


def _archive(store: Artifacts, generation: Manifest):
    return store.workspace.template_map_file("shirt", generation.generation_id, None)


def test_a_generation_keeps_every_array_uncompressed_and_outlives_the_cache(
    store: Artifacts, workspace_root
) -> None:
    """Full-resolution edit maps must not pay DEFLATE CPU cost twice."""
    maps = material_maps()
    generation = _publish(store, maps=maps)
    assert store.readiness("shirt", INPUTS).state == "ready"
    with zipfile.ZipFile(_archive(store, generation)) as archive:
        assert all(member.compress_type == zipfile.ZIP_STORED for member in archive.infolist())
    with store.acquire("shirt", INPUTS) as acquired:
        assert acquired.manifest.generation_id == generation.generation_id
        assert acquired.manifest.content_digest == generation.content_digest
        for name in ARRAYS:
            loaded = getattr(acquired.maps[None], name)
            np.testing.assert_array_equal(loaded, getattr(maps, name))
            assert not loaded.flags.writeable
    fresh = Workspace.discover(root_override=workspace_root)
    assert not fresh.cache().exists()
    with Artifacts(fresh).acquire("shirt", INPUTS) as acquired:
        assert acquired.maps[None].size == (16, 16)


def test_cleanup_cannot_remove_a_generation_while_publication_is_validating(
    store: Artifacts,
) -> None:
    observed = []

    def checkpoint(phase):
        if phase == "validated":
            observed.extend(store.cleanup("shirt"))

    generation = _publish(store, checkpoint=checkpoint)
    assert observed == []
    assert store.readiness("shirt", INPUTS).state == "ready"
    assert generation.generation_id in store.workspace.template_map_generations("shirt")


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (lambda _: None, "invalid_artifact"),
        (lambda _: [], "invalid_artifact"),
        (lambda _: "wrong", "invalid_artifact"),
        (lambda document: {**document, "schema_version": 3}, "unsupported_schema"),
        (lambda document: {**document, "placements": []}, "invalid_artifact"),
        (
            lambda document: {
                **document,
                "placements": [{**document["placements"][0], "extent": [0, 0, 15, 16]}],
            },
            "invalid_artifact",
        ),
    ],
    ids=["none", "list", "text", "schema", "placement_set", "extent"],
)
def test_a_damaged_manifest_makes_the_whole_generation_out_of_date(
    store: Artifacts, damage, reason
) -> None:
    generation = _publish(store).generation_id
    manifest = store.workspace.template_map_manifest("shirt", generation)
    document = damage(json.loads(manifest.read_bytes()))
    rewrite_map_manifest(store.workspace, "shirt", generation, document)
    readiness = store.readiness("shirt", INPUTS)
    assert (readiness.state, readiness.reason) == ("out_of_date", reason)
    assert not readiness.can_render
    assert "prepare" in readiness.message.lower()


def _replace_material(store: Artifacts, material: bytes) -> None:
    """Publish a generation, then swap its ``material`` array for ``material``,
    leaving every checksum of the file itself right."""
    generation = _publish(store)
    archive = _archive(store, generation)
    with zipfile.ZipFile(archive) as old:
        members = {name: old.read(name) for name in old.namelist()}
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as new:
        for name, data in {**members, "material.npy": material}.items():
            new.writestr(name, data)
    manifest = store.workspace.template_map_manifest("shirt", generation.generation_id)
    document = json.loads(manifest.read_bytes())
    document["placements"][0]["checksum"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    rewrite_map_manifest(store.workspace, "shirt", generation.generation_id, document)


def test_changed_numbers_are_refused_even_under_the_archives_own_checksum(store: Artifacts) -> None:
    material = material_maps().material
    material[0, 0, 0] = 0.1
    data = io.BytesIO()
    np.save(data, material)
    _replace_material(store, data.getvalue())
    assert store.readiness("shirt", INPUTS).reason == "invalid_artifact"


def test_malicious_array_headers_are_rejected_before_numpy_can_allocate(
    store: Artifacts, monkeypatch
) -> None:
    malicious = io.BytesIO()
    np.lib.format.write_array_header_1_0(
        malicious, {"descr": "<f4", "fortran_order": False, "shape": (2**40, 2**40, 2)}
    )
    _replace_material(store, malicious.getvalue())

    def allocation_forbidden(*args, **kwargs):
        raise AssertionError("np.load must not see unsafe headers")

    monkeypatch.setattr(np, "load", allocation_forbidden)
    assert store.readiness("shirt", INPUTS).reason == "invalid_artifact"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"schema_version": 1}, "unsupported_schema"),
        ({"schema_version": 3}, "unsupported_schema"),
        ({"schema_version": True}, "unsupported_schema"),
        ({"schema_version": 2.0}, "unsupported_schema"),
        ({"schema_version": 3, "extra": 1}, "invalid_artifact"),
        ({"generation_id": 7}, "invalid_artifact"),
    ],
)
def test_a_current_pointer_refuses_its_schema_apart_from_its_shape(
    store: Artifacts, change, reason
) -> None:
    _publish(store)
    path = store.workspace.template_map_current("shirt")
    path.write_text(json.dumps({**json.loads(path.read_bytes()), **change}), encoding="utf-8")
    readiness = store.readiness("shirt", INPUTS)
    assert (readiness.state, readiness.reason) == ("out_of_date", reason)


def test_generation_identity_ignores_provenance_storage_names_and_placement_order(
    store: Artifacts,
) -> None:
    reverse = preparation_inputs(("right", "left"))
    first = _publish(store, PAIR, provenance=Provenance(job_id="first"))
    second = _publish(store, reverse, provenance=Provenance(job_id="second", engine_version="new"))
    assert first.generation_id != second.generation_id
    assert first.content_digest == second.content_digest
    assert PAIR.identity() == reverse.identity()
    assert store.readiness("shirt", PAIR).can_render


def test_a_generation_outlives_its_replacement_until_its_last_reader_stops_or_fails(
    store: Artifacts,
) -> None:
    root = store.workspace.root
    alias = Artifacts(Workspace.discover(root_override=root / ".." / root.name))
    first = _publish(store)

    def render_with_unreadable_artwork():
        with alias.acquire("shirt", INPUTS) as acquired:
            second = _publish(store)
            assert store.cleanup("shirt") == []
            assert acquired.manifest.generation_id == first.generation_id
            assert second.generation_id in store.workspace.template_map_generations("shirt")
            raise ValueError("artwork failure")

    with pytest.raises(ValueError, match="artwork failure"):
        render_with_unreadable_artwork()
    assert store.cleanup("shirt") == [first.generation_id]
    assert store.readiness("shirt", INPUTS).can_render


def test_a_publication_the_template_moved_past_leaves_the_current_generation(
    store: Artifacts,
) -> None:
    first = _publish(store)
    photo = INPUTS.photo.model_copy(update={"pixels": "d" * 64})
    changed = INPUTS.model_copy(update={"photo": photo})
    for _ in range(2):
        with pytest.raises(StalePreparationError):
            store.publish("shirt", INPUTS, {None: material_maps()}, current_inputs=lambda: changed)
    with Artifacts(store.workspace).acquire("shirt", INPUTS) as acquired:
        assert acquired.manifest.generation_id == first.generation_id
    assert len(store.cleanup("shirt")) == 2


@pytest.mark.parametrize("phase", ["validated", "generation", "pointer"])
def test_restart_at_each_publication_checkpoint_exposes_one_complete_generation(
    store: Artifacts, phase
) -> None:
    first = _publish(store)

    def crash(step):
        if step == phase:
            raise InterruptedError("crash")

    with pytest.raises(InterruptedError):
        _publish(store, checkpoint=crash)
    restarted = Artifacts(store.workspace)
    with restarted.acquire("shirt", INPUTS) as acquired:
        assert (acquired.manifest.generation_id == first.generation_id) == (phase != "pointer")
        assert acquired.maps[None].size == (16, 16)
    assert len(restarted.cleanup("shirt")) == 1


def test_shared_colour_dimensions_and_all_placement_completeness_are_mandatory(
    store: Artifacts,
) -> None:
    with pytest.raises(ArtifactError, match="exact"):
        store.publish("shirt", PAIR, {"left": material_maps()}, current_inputs=lambda: PAIR)
    _publish(store, PAIR)
    readiness = store.readiness("shirt", PAIR, target_size=(15, 16))
    assert readiness.reason == "incompatible_dimensions"
    with store.acquire("shirt", PAIR, target_size=(16, 16)) as acquired:
        assert set(acquired.maps) == {"left", "right"}


def test_saved_readiness_reuses_durable_evidence_identity_without_runtime_or_cache(
    workspace_root,
) -> None:
    workspace = marigold_template(workspace_root)
    calibration = CalibrationStore(workspace)
    store = Artifacts(workspace)
    inputs = store.saved_inputs("shirt", evidence={None: "c" * 64})
    _publish(store, inputs)
    workspace.cache().mkdir(exist_ok=True)
    remove_tree(workspace.cache())
    assert store.saved_inputs("shirt").identity() == inputs.identity()
    assert store.readiness("shirt", store.saved_inputs("shirt")).can_render

    config = calibration.read("shirt").config
    moved = tuple(p.model_copy(update={"x": p.x + 1}) for p in config.bounding_box)
    calibration.write_config("shirt", config.model_copy(update={"bounding_box": moved}))
    assert store.readiness("shirt", store.saved_inputs("shirt")).reason == "placement_changed"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("material", np.nan),
        ("visibility", 1.1),
        ("estimated", 1.8),
        ("photographic", 0.0),
        ("texture", 1.2),
        ("residual", 0.04),
        ("patch_ids", 101),
    ],
)
def test_publication_refuses_nonfinite_or_out_of_bounds_maps(
    store: Artifacts, field, value
) -> None:
    maps = material_maps()
    getattr(maps, field).flat[0] = value
    with pytest.raises(ArtifactError):
        _publish(store, maps=maps)
    assert store.readiness("shirt", INPUTS).state == "needs_preparation"


def test_prepared_rendering_in_a_fresh_cpu_process_cannot_import_models(
    store: Artifacts, workspace_root
) -> None:
    _publish(store)
    probe = """
import sys, importlib.abc, json
class CpuOnly(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        models={'torch','diffusers'}
        workers={'runtime','installation','worker_client'}
        if fullname.split('.')[0] in models or (
            fullname.startswith('etsy_listings.core.preparation.')
            and fullname.rsplit('.',1)[-1] in workers
        ):
            raise AssertionError('CPU render attempted inference import '+fullname)
sys.meta_path.insert(0,CpuOnly())
import numpy as np
from etsy_listings.core.workspace import Workspace
from etsy_listings.core.preparation.artifacts import Artifacts, PreparationInputs
from etsy_listings.core.render.material import MaterialLayer, render_marigold_scene
from pathlib import Path
store=Artifacts(Workspace.discover(root_override=Path(sys.argv[1])))
inputs=PreparationInputs.model_validate(json.loads(sys.argv[2]))
with store.acquire('shirt',inputs,target_size=(16,16)) as acquired:
    image=render_marigold_scene(np.zeros((16,16,3),np.uint8),[MaterialLayer(np.full((16,16,4),255,np.uint8),acquired.maps[None])])
    assert image.size==(16,16)
assert 'torch' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", probe, str(workspace_root), INPUTS.model_dump_json()],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_small_placement_on_a_large_photo_prepares_and_publishes_invisible_coordinates_safely(
    store: Artifacts,
) -> None:
    box = np.array([[240, 240], [272, 240], [272, 272], [240, 272]], np.float32)
    crop = plan_crop(box, (512, 512))
    width, height = crop.prediction_size
    normals = np.zeros((height, width, 3), np.float32)
    normals[..., 2] = 1
    evidence = Evidence(
        crop,
        EvidenceIdentity("p", "m", "i", "v"),
        normals,
        np.full((height, width, 3), 0.5, np.float32),
        np.full((height, width, 3), 0.4, np.float32),
        np.zeros((height, width, 3), np.float32),
        np.full((height, width), 0.5, np.float32),
    )
    maps = prepare(
        np.full((512, 512, 3), 128, np.uint8),
        Placement(box, np.ones((512, 512), np.float32)),
        evidence,
    ).maps
    assert maps.visibility[0, 0] == 0
    assert maps.origin == (224, 224)
    assert maps.visibility[32, 32] == 1
    assert maps.size == (512, 512)
    np.testing.assert_allclose(maps.material[16, 16], [0, 0], atol=1e-6)
    np.testing.assert_allclose(maps.material[48, 48], [1, 1], atol=1e-6)

    inputs = preparation_inputs(size=(512, 512))
    quad = tuple(tuple(float(v) for v in point) for point in box)
    placement = inputs.placements[0].model_copy(update={"quad": quad})
    inputs = inputs.model_copy(update={"placements": (placement,)})
    _publish(store, inputs, maps)
    with store.acquire("shirt", inputs) as acquired:
        assert acquired.maps[None].size == (512, 512)


MASK_FILES = ("automatic", "edited", "metadata")


def _masked_shirt(workspace_root) -> Artifacts:
    store = Artifacts(marigold_template(workspace_root))
    mask = store.calibration.encode_mask(Image.new("L", (64, 64), 123))
    store.calibration.install_automatic(
        "shirt",
        AutomaticMask(mask, algorithm_version="test"),
        expected_revision=store.calibration.read("shirt").revision,
    )
    return store


def _mask_bytes(store: Artifacts) -> list[bytes | None]:
    paths = [store.workspace.template_mask_file("shirt", source=source) for source in MASK_FILES]
    return [path.read_bytes() if path.exists() else None for path in paths]


def test_a_photo_reset_drops_a_replaced_photos_mask_and_keeps_the_same_photos(
    workspace_root,
) -> None:
    store = _masked_shirt(workspace_root)
    before = _mask_bytes(store)
    kept = store.saved_inputs("shirt", reset_masks_for_photo=True).placements[0].mask
    assert kept == store.calibration.mask("shirt").checksum

    Image.new("RGB", (64, 64), "red").save(store.workspace.template_scene_image("shirt"))
    with pytest.raises(MaskPhotoMismatchError):
        store.saved_inputs("shirt")
    dropped = store.saved_inputs("shirt", reset_masks_for_photo=True).placements[0].mask
    assert dropped == "0" * 64
    assert _mask_bytes(store) == before


@pytest.mark.parametrize(
    ("source", "content"), [("automatic", None), ("edited", None), ("metadata", b"[]")]
)
def test_a_photo_reset_still_refuses_a_mask_that_is_missing_or_unreadable(
    workspace_root, source, content
) -> None:
    store = _masked_shirt(workspace_root)
    path = store.workspace.template_mask_file("shirt", source=source)
    path.unlink()
    if content is not None:
        path.write_bytes(content)
    before = _mask_bytes(store)
    with pytest.raises(UserFacingError):
        store.saved_inputs("shirt", reset_masks_for_photo=True)
    assert _mask_bytes(store) == before


@pytest.mark.parametrize(
    ("placements", "size", "refusal"),
    [
        (1, (8192, 4096), None),
        (1, (8193, 1), "Invalid prepared-map inputs"),
        (1, (0, 1), "Invalid prepared-map inputs"),
        (1, (8192, 4097), "Invalid prepared-map inputs"),
        (8, (1024, 4681), None),
        (8, (1024, 4682), "allocation budget"),
        (10, (2048, 2048), "allocation budget"),
    ],
)
def test_input_sizes_are_accepted_up_to_each_limit_without_allocating(
    store: Artifacts, monkeypatch, placements, size, refusal
) -> None:
    inputs = preparation_inputs(tuple(f"placement-{i}" for i in range(placements)))
    # The model refuses a bad size itself; a copy does not check it.
    photo = inputs.photo.model_copy(update={"width": size[0], "height": size[1]})
    inputs = inputs.model_copy(update={"photo": photo})

    def forbidden(*args, **kwargs):
        pytest.fail("Input preflight must not allocate map arrays")

    for allocator in ("empty", "zeros", "full"):
        monkeypatch.setattr(np, allocator, forbidden)
    with pytest.raises(ArtifactError, match=refusal) if refusal else nullcontext():
        store.validate_inputs(inputs)
    assert not store.workspace.template_maps_dir("shirt").exists()


def test_a_map_file_changed_or_removed_after_a_warm_read_is_refused(store: Artifacts) -> None:
    generation = _publish(store)
    path = _archive(store, generation)
    with store.acquire("shirt", INPUTS):
        assert store.inspect("shirt", INPUTS).generation_id == generation.generation_id
    data = path.read_bytes()
    path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    with pytest.raises(ArtifactError, match="checksum"):
        store.inspect("shirt", INPUTS)
    fresh = Artifacts(store.workspace)
    with pytest.raises(ArtifactError, match="checksum"), fresh.acquire("shirt", INPUTS):
        pass
    path.write_bytes(data)
    assert store.inspect("shirt", INPUTS).generation_id == generation.generation_id
    path.unlink()
    with pytest.raises(ArtifactError):
        store.inspect("shirt", INPUTS)


def test_unchanged_placements_can_be_reused_while_the_generation_stays_leased(
    store: Artifacts,
) -> None:
    first = _publish(store, PAIR)
    left, right = PAIR.placements
    changed = PAIR.model_copy(
        update={"placements": (left.model_copy(update={"mask": "d" * 64}), right)}
    )
    with store.reusable("shirt", changed) as reused:
        assert set(reused) == {"right"}
        np.testing.assert_array_equal(reused["right"].material, material_maps().material)
        _publish(store, changed)
        assert store.cleanup("shirt") == []
    assert store.cleanup("shirt") == [first.generation_id]


def test_compact_maps_roundtrip_at_their_photo_origin_and_hash_the_extent(store: Artifacts) -> None:
    inputs = preparation_inputs(size=(32, 32))
    maps = replace(material_maps(), origin=(8, 8), photo_size=(32, 32))
    generation = _publish(store, inputs, maps)
    assert generation.schema_version == 2
    assert generation.placements[0].extent == (8, 8, 24, 24)
    with store.acquire("shirt", inputs) as acquired:
        loaded = acquired.maps[None]
        assert loaded.size == (32, 32)
        assert loaded.visibility.shape == (16, 16)
        scene = render_marigold_scene(
            np.zeros((32, 32, 3), np.uint8),
            [MaterialLayer(np.full((16, 16, 4), 255, np.uint8), loaded)],
            appearance=MarigoldAppearance(fabric_texture=0),
        )
    assert scene.getpixel((16, 16)) == (188, 188, 188)
    assert scene.getpixel((4, 4)) == (0, 0, 0)
    moved = _publish(store, inputs, replace(maps, origin=(9, 8)))
    assert moved.content_digest != generation.content_digest


def test_reusing_maps_does_not_hold_template_lock_during_archive_read(
    store: Artifacts, monkeypatch
) -> None:
    path = _archive(store, _publish(store))
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    loading, resume, locked = Event(), Event(), Event()
    read_maps = artifacts.read_maps

    def blocked_read(*args, **kwargs):
        loading.set()
        assert resume.wait(5)
        return read_maps(*args, **kwargs)

    def reuse():
        with store.reusable("shirt", INPUTS) as reused:
            assert None in reused

    def snapshot_lock():
        with store.calibration.lock("shirt"):
            locked.set()

    monkeypatch.setattr(artifacts, "read_maps", blocked_read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reader = pool.submit(reuse)
        try:
            assert loading.wait(5)
            snapshot = pool.submit(snapshot_lock)
            assert locked.wait(1), "archive decompression blocked the interactive snapshot"
        finally:
            resume.set()
        reader.result()
        snapshot.result()
