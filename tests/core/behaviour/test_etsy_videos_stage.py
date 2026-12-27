"""The `etsy_videos` stage, against `FakeEtsyListingClient`.

Every test asserts the gallery the fake keeps, because nothing in Etsy's API
reports where a video sits (decision 9): `gallery()` is the only place the
layout this stage produced can be read back. `etsy_media` runs first in each
apply, as it does in `STAGES`, so the images a video is placed among exist.
Renders are written straight to `workspace.render_file()`, as
`test_etsy_media_stage.py` does, rather than produced by the renderer.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from etsy_listings.cli.render import format_plan
from etsy_listings.core.application.deploy.events import AnyStagePlanView
from etsy_listings.core.clients.etsy.fakes import DAY_SECONDS, FakeEtsyListingClient
from etsy_listings.core.engine.change import StagePlan
from etsy_listings.core.engine.lock import Lockfile
from etsy_listings.core.engine.run import apply_listings
from etsy_listings.core.engine.stages.etsy_media import EtsyMediaStage
from etsy_listings.core.engine.stages.etsy_videos import EtsyVideosStage

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.builders import a_context, a_lock, copy_listing, set_etsy_shop_id
from tests.support.pipeline import (
    ETSY_LISTING_ID,
    ETSY_SHOP_ID,
    seed_colour_inventory,
    write_renders,
)
from tests.support.stages import StageRun

STAGES = [EtsyMediaStage(), EtsyVideosStage()]
TEMPLATE = "flat-lay-01"
COLOURS = ["black", "blue-jean", "ivory", "moss"]
VIDEOS = Path(__file__).parents[2] / "fixtures" / "video"
FEATURED = "common-media/size-guide.mp4"
SECOND = "./how-it-fits.mp4"
BLACK, BLUE_JEAN, IVORY, MOSS = ({"template": TEMPLATE, "colour": c} for c in COLOURS)
TWO_VIDEOS = [BLACK, FEATURED, BLUE_JEAN, SECOND, IVORY, MOSS]
SECOND_MOVED = [BLACK, FEATURED, BLUE_JEAN, IVORY, SECOND, MOSS]


class Clock:
    def __init__(self) -> None:
        self.now = 1_790_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def etsy(clock: Clock) -> FakeEtsyListingClient:
    client = FakeEtsyListingClient(clock=clock)
    client.seed_listing(ETSY_LISTING_ID, shop_id=ETSY_SHOP_ID)
    return client


@pytest.fixture
def without_videos(workspace_root: Path, etsy: FakeEtsyListingClient) -> StageRun:
    """The fixture gallery, rendered, beside two video files it does not use."""
    set_etsy_shop_id(workspace_root, ETSY_SHOP_ID)
    ctx = a_context(workspace_root, etsy=etsy)
    write_renders(ctx.workspace, *COLOURS)
    (workspace_root / "common-media").mkdir()
    shutil.copy(VIDEOS / "valid-3s-512.mp4", workspace_root / FEATURED)
    shutil.copy(VIDEOS / "with-audio-3s-512.mp4", ctx.workspace.listing_dir(LISTING) / SECOND)
    return StageRun(ctx, STAGES, a_lock(remote={"etsy_listing_id": ETSY_LISTING_ID}))


@pytest.fixture
def videos(without_videos: StageRun) -> StageRun:
    """The same with both videos in ``media:``, and nothing sent yet."""
    without_videos.edit(media=TWO_VIDEOS)
    return without_videos


@pytest.fixture
def placed(videos: StageRun) -> StageRun:
    """The same, after a first apply."""
    videos.apply()
    return videos


def _gallery(etsy: FakeEtsyListingClient, lock: Lockfile) -> list[str]:
    """The gallery as refs, so a test reads like the `media:` it wrote."""
    ref_by_id = {
        **{("image", i): ref for ref, i in lock.remote["etsy_image_ids"].items()},
        **{("video", i): ref for ref, i in lock.remote["etsy_video_ids"].items()},
    }
    return [
        ref_by_id.get((slot.kind, slot.id), f"foreign {slot.kind}")
        for slot in etsy.gallery(ETSY_LISTING_ID)
    ]


def _refs(media: list[object]) -> list[str]:
    return [f"{m['template']}-{m['colour']}" if isinstance(m, dict) else str(m) for m in media]


def _changes(stage_plan: StagePlan) -> list[tuple[str, object, object]]:
    return [(c.path, c.before, c.after) for c in stage_plan.changes]


# -------------------------------------------------------------- first apply


def test_the_first_plan_names_both_videos_under_etsy_media(videos: StageRun) -> None:
    stage_plan = videos.plan()
    dto = TypeAdapter(AnyStagePlanView).validate_python(stage_plan, from_attributes=True)
    output = format_plan(videos.planned().plan)

    assert _changes(stage_plan) == [
        ("videos.featured", None, FEATURED),
        ("videos.second", None, SECOND),
    ]
    assert (dto.stage, dto.group) == ("etsy_videos", "etsy_media")
    assert dto.snapshot is not None
    assert [(v.ref, v.after_images) for v in dto.snapshot.desired] == [
        (FEATURED, None),
        (SECOND, 2),
    ]
    assert "  + etsy_media/etsy_videos (2 video(s), never uploaded)" in output
    assert "  ~ etsy_media/etsy_videos: FieldChange(path='videos.featured'" in output


def test_both_videos_go_where_media_puts_them_and_a_second_apply_writes_nothing(
    etsy: FakeEtsyListingClient, placed: StageRun
) -> None:
    assert _gallery(etsy, placed.lock) == _refs(TWO_VIDEOS)
    assert len(etsy.video_uploads) == 2
    writes = (len(etsy.video_uploads), len(etsy.video_attaches), len(etsy.updated))

    assert not placed.plan().will_run
    placed.apply()

    assert (len(etsy.video_uploads), len(etsy.video_attaches), len(etsy.updated)) == writes


def test_a_second_video_at_the_end_is_placed_without_a_cut(
    etsy: FakeEtsyListingClient, videos: StageRun
) -> None:
    at_the_end = [BLACK, FEATURED, BLUE_JEAN, IVORY, MOSS, SECOND]
    videos.edit(media=at_the_end)

    lock = videos.apply()

    assert _gallery(etsy, lock) == _refs(at_the_end)
    assert [list(u) for u in etsy.updated] == [["image_ids"]], "etsy_media's order, no cut"


def test_a_listing_without_videos_asks_nothing_of_the_stage(
    etsy: FakeEtsyListingClient, without_videos: StageRun
) -> None:
    lock = without_videos.apply()

    assert "etsy_videos" not in lock.applied
    assert etsy.video_uploads == []


# ------------------------------------------------------------ layout changes


@pytest.mark.parametrize(
    ("media", "changes", "re_attached"),
    [
        (
            # Refs, not prose: the deploy review reads New/Removed off these.
            [BLACK, SECOND, BLUE_JEAN, FEATURED, IVORY, MOSS],
            [("videos.featured", FEATURED, SECOND), ("videos.second", SECOND, FEATURED)],
            {FEATURED, SECOND},
        ),
        (SECOND_MOVED, [("videos.second.after_images", 2, 3)], {SECOND}),
        (
            [BLACK, BLUE_JEAN, IVORY, MOSS],
            [("videos.featured", FEATURED, None), ("videos.second", SECOND, None)],
            set(),
        ),
    ],
    ids=["swapped", "second-moved", "removed"],
)
def test_a_new_layout_re_attaches_only_what_moved_and_uploads_nothing(
    etsy: FakeEtsyListingClient,
    placed: StageRun,
    media: list[object],
    changes: list[object],
    re_attached: set[str],
) -> None:
    ids = dict(placed.lock.remote["etsy_video_ids"])
    placed.edit(media=media)

    assert _changes(placed.plan()) == changes
    lock = placed.apply()

    assert sorted(etsy.video_attaches) == sorted(ids[ref] for ref in re_attached)
    assert len(etsy.video_uploads) == 2, "no bytes are sent again"
    assert lock.remote["etsy_video_ids"] == {ref: ids[ref] for ref in ids if ref in media}
    assert _gallery(etsy, lock) == _refs(media)


def test_replacing_a_files_bytes_uploads_that_one_again(
    etsy: FakeEtsyListingClient, workspace_root: Path, placed: StageRun
) -> None:
    replacement = (VIDEOS / "with-audio-3s-512.mp4").read_bytes()
    (workspace_root / FEATURED).write_bytes(replacement)

    [(path, before, after)] = _changes(placed.plan())
    lock = placed.apply()

    assert path == "videos.featured.contents"
    assert str(before).startswith("sha256:")
    assert str(after).startswith("sha256:")
    assert before != after
    assert etsy.video_uploads[-1] == replacement
    assert len(etsy.video_uploads) == 3, "the second is re-attached, not re-sent"
    assert _gallery(etsy, lock) == _refs(TWO_VIDEOS)


# ------------------------------------------------------- foreign and drift


def test_a_foreign_video_never_makes_the_stage_run(
    etsy: FakeEtsyListingClient, placed: StageRun
) -> None:
    etsy.seed_video(ETSY_LISTING_ID, video_state="inactive")

    assert not placed.plan().will_run
    assert placed.plan().drift == ()


@pytest.mark.parametrize("video_state", ["active", "inactive"])
def test_a_foreign_video_is_swept_when_the_stage_runs(
    etsy: FakeEtsyListingClient, videos: StageRun, video_state: str
) -> None:
    etsy.seed_video(ETSY_LISTING_ID, video_state=video_state)

    lock = videos.apply()

    assert _gallery(etsy, lock) == _refs(TWO_VIDEOS)
    live = etsy.get_listing(ETSY_LISTING_ID, include_videos=True)
    assert live is not None
    assert {v.video_id for v in live.videos} == set(lock.remote["etsy_video_ids"].values())


@pytest.mark.parametrize("gone", ["deleted", "inactive"])
def test_one_of_ours_gone_from_etsy_is_drift_and_uploaded_again(
    etsy: FakeEtsyListingClient, placed: StageRun, gone: str
) -> None:
    """Etsy's legacy mode switches a video off without removing it (decision
    9). The tool never causes that, so it is staged as a seeded video the
    lockfile claims."""
    ids = placed.lock.remote["etsy_video_ids"]
    etsy.delete_listing_video(ETSY_SHOP_ID, ETSY_LISTING_ID, ids[FEATURED])
    if gone == "inactive":
        ids[FEATURED] = etsy.seed_video(ETSY_LISTING_ID, video_state="inactive").video_id
    gone_id = ids[FEATURED]

    stage_plan = placed.plan()
    lock = placed.apply()

    assert stage_plan.will_run
    assert [d.last_applied for d in stage_plan.drift] == [[FEATURED]]
    assert len(etsy.video_uploads) == 3
    assert lock.remote["etsy_video_ids"][FEATURED] != gone_id
    assert _gallery(etsy, lock) == _refs(TWO_VIDEOS)


# ---------------------------------------------------------------- swatches


def _swatches(etsy: FakeEtsyListingClient, lock: Lockfile) -> dict[int, str]:
    ref_by_image = {i: ref for ref, i in lock.remote["etsy_image_ids"].items()}
    links = etsy.get_listing_variation_images(ETSY_SHOP_ID, ETSY_LISTING_ID)
    return {link.value_id: ref_by_image[link.image_id] for link in links}


ALL_SWATCHES = {100 + i: f"{TEMPLATE}-{c}" for i, c in enumerate(COLOURS)}


@pytest.mark.parametrize("crashes", [False, True])
def test_swatches_are_re_set_after_the_cut_that_places_the_second(
    etsy: FakeEtsyListingClient,
    videos: StageRun,
    monkeypatch: pytest.MonkeyPatch,
    *,
    crashes: bool,
) -> None:
    """Cutting `image_ids` deletes the detached images' swatch links for good
    (decision 9, measured); the fake does the same. A crash between the cut and
    the restore heals on the next run."""
    seed_colour_inventory(etsy)
    videos.edit(etsy={"variation_images": TEMPLATE})
    assert _swatches(etsy, videos.apply()) == ALL_SWATCHES
    videos.edit(media=SECOND_MOVED)
    if crashes:
        _crash_after_the_cut(etsy, videos, monkeypatch)

    lock = videos.apply()

    assert _gallery(etsy, lock) == _refs(SECOND_MOVED)
    assert _swatches(etsy, lock) == ALL_SWATCHES


def _crash_after_the_cut(
    etsy: FakeEtsyListingClient, videos: StageRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*args: object) -> None:
        raise RuntimeError("the connection dropped")

    with monkeypatch.context() as patched:
        patched.setattr(etsy, "attach_listing_video", crash)
        with pytest.raises(RuntimeError):
            videos.apply()
    live = etsy.get_listing(ETSY_LISTING_ID, include_images=True)
    assert live is not None
    assert len(live.images) == 3, "the crash left the listing cut short"


# ------------------------------------------------------------ budget

OTHER = "second-hike"
OTHER_LISTING_ID = 4572550920


def test_a_spent_budget_fails_this_listing_keeps_its_images_and_the_batch_goes_on(
    workspace_root: Path, without_videos: StageRun, etsy: FakeEtsyListingClient, clock: Clock
) -> None:
    """Ten associations per listing per day (decision 9). The refusal is a
    `UserFacingError`, so the batch reports this listing and carries on, and
    `etsy_media`'s ids are already on disk: tomorrow's run re-uploads no image."""
    videos, workspace = without_videos, without_videos.ctx.workspace
    copy_listing(workspace_root, OTHER)
    videos.edit(media=TWO_VIDEOS)
    write_renders(workspace, *COLOURS, listing=OTHER)
    etsy.seed_listing(OTHER_LISTING_ID, shop_id=ETSY_SHOP_ID)
    videos.lock.write(workspace.lock_file(LISTING))
    a_lock(remote={"etsy_listing_id": OTHER_LISTING_ID}).write(workspace.lock_file(OTHER))
    for _ in range(10):
        clip = etsy.upload_listing_video(
            ETSY_SHOP_ID, ETSY_LISTING_ID, file_name="x.mp4", contents=b""
        )
        etsy.delete_listing_video(ETSY_SHOP_ID, ETSY_LISTING_ID, clip.video_id)

    failed, other = apply_listings(videos.ctx, [LISTING, OTHER], STAGES).outcomes

    assert "10 video uploads or re-attaches per listing in 24 hours" in str(failed.error)
    assert other.ok, other.error
    written = Lockfile.read(workspace.lock_file(LISTING))
    assert written is not None
    assert len(written.remote["etsy_image_ids"]) == 4
    assert "etsy_videos" not in written.applied

    clock.now += DAY_SECONDS
    uploads = len(etsy.uploads)
    [tomorrow] = apply_listings(videos.ctx, [LISTING], STAGES).outcomes

    assert tomorrow.ok, tomorrow.error
    assert len(etsy.uploads) == uploads
    written = Lockfile.read(workspace.lock_file(LISTING))
    assert written is not None
    assert _gallery(etsy, written) == _refs(TWO_VIDEOS)


# ------------------------------------------------------------------ refusals


def test_a_video_etsy_would_reject_blocks_the_stage(workspace_root: Path, videos: StageRun) -> None:
    shutil.copy(VIDEOS / "short-2s-512.mp4", workspace_root / FEATURED)

    assert FEATURED in (videos.plan().blocked or "")


def test_a_workspace_with_no_etsy_shop_blocks_only_a_listing_with_videos(
    workspace_root: Path, without_videos: StageRun
) -> None:
    shop = workspace_root / "shop.yaml"
    shop.write_text(shop.read_text(encoding="utf-8").replace(str(ETSY_SHOP_ID), "null"), "utf-8")
    run = StageRun(a_context(workspace_root), STAGES)

    assert run.plan().blocked is None
    run.edit(media=TWO_VIDEOS)

    assert (run.plan().blocked or "").startswith(
        "this listing's videos will not be uploaded to Etsy"
    )
