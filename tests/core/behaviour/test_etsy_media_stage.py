"""The `etsy_media` stage, against `FakeEtsyListingClient`.

Render files are written directly at the path `workspace.render_file()`
computes rather than produced by running `RenderStage` -- this stage's own
job starts once bytes exist on disk, and driving the real renderer here
would just be slow, duplicate coverage of `test_render_outputs.py`.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from etsy_listings.core.clients.etsy.fakes import FakeEtsyListingClient
from etsy_listings.core.clients.etsy.listings import ImageUpload
from etsy_listings.core.config.media import MAX_IMAGES
from etsy_listings.core.engine.apply import execute
from etsy_listings.core.engine.change import MediaChange
from etsy_listings.core.engine.lock import Lockfile
from etsy_listings.core.engine.stages.etsy_media import EtsyMediaStage, MediaNotRenderedError
from etsy_listings.core.engine.stages.etsy_target import EtsyListingNotMintedError
from etsy_listings.core.errors import UserFacingError

from tests.support.builders import a_context, a_lock, set_etsy_shop_id
from tests.support.pipeline import (
    ETSY_LISTING_ID,
    ETSY_SHOP_ID,
    an_etsy_shop,
    seed_colour_inventory,
    write_renders,
)
from tests.support.stages import StageRun

COLOURS = ["black", "blue-jean", "ivory", "moss"]
TEMPLATE = "flat-lay-01"
REFS = [f"{TEMPLATE}-{colour}" for colour in COLOURS]
BLACK, BLUE_JEAN, IVORY, MOSS = REFS
VIDEO = Path(__file__).parents[2] / "fixtures" / "video" / "valid-3s-512.mp4"


@pytest.fixture
def etsy() -> FakeEtsyListingClient:
    return an_etsy_shop(listed=True)


@pytest.fixture
def unrendered(workspace_root: Path, etsy: FakeEtsyListingClient) -> StageRun:
    set_etsy_shop_id(workspace_root, ETSY_SHOP_ID)
    lock = a_lock(remote={"etsy_listing_id": ETSY_LISTING_ID})
    return StageRun(a_context(workspace_root, etsy=etsy), [EtsyMediaStage()], lock)


@pytest.fixture
def media(unrendered: StageRun) -> StageRun:
    """Every colour rendered, and nothing sent yet."""
    write_renders(unrendered.ctx.workspace, *COLOURS)
    return unrendered


@pytest.fixture
def uploaded(media: StageRun) -> StageRun:
    """The same, after a first apply."""
    media.apply()
    return media


def _media(*colours: str) -> list[dict[str, str]]:
    return [{"template": TEMPLATE, "colour": colour} for colour in colours]


def _live_image_ids(etsy: FakeEtsyListingClient) -> list[int]:
    live = etsy.get_listing(ETSY_LISTING_ID, include_images=True)
    assert live is not None
    return [image.listing_image_id for image in live.images]


def _ours(run: StageRun, refs: list[str] = REFS) -> list[int]:
    """The ids Etsy gave our images, in ``refs`` order."""
    return [run.lock.remote["etsy_image_ids"][ref] for ref in refs]


# -------------------------------------------------------------- first upload


def test_a_render_not_yet_on_disk_is_pending_and_never_uploaded(
    etsy: FakeEtsyListingClient, unrendered: StageRun
) -> None:
    stage_plan = unrendered.plan()

    assert stage_plan.will_run
    assert "pending render" in (stage_plan.reason or "")
    with pytest.raises(MediaNotRenderedError):
        unrendered.apply()
    assert etsy.uploads == []


def test_the_first_plan_names_every_image_as_new(media: StageRun) -> None:
    media.lock = a_lock()

    stage_plan = media.plan()

    assert stage_plan.will_run
    assert "4 images" in (stage_plan.reason or "")
    assert stage_plan.changes == tuple(
        MediaChange(rank, None, ref) for rank, ref in enumerate(REFS, start=1)
    )
    assert [(row.rank, row.ref) for row in stage_plan.snapshot.desired] == [*enumerate(REFS, 1)]
    file = stage_plan.snapshot.desired[0].file
    assert file.endswith("black.png")
    assert "\\" not in file, "workspace-relative paths are always forward-slashed"
    assert stage_plan.snapshot.live == ()


def test_apply_uploads_every_entry_in_order_and_the_review_names_them_live(
    etsy: FakeEtsyListingClient, uploaded: StageRun
) -> None:
    """ADR-0038: the "On Etsy now" column reads Etsy's own `url_570xN`, and a
    live image this tool itself uploaded is matched back to its ref (ADR-0030's
    reversal, reused)."""
    assert etsy.updated[-1]["image_ids"] == _ours(uploaded)
    assert len(set(_ours(uploaded))) == len(etsy.uploads) == 4
    manifest = uploaded.lock.applied["etsy_media"]["manifest"]
    assert [entry["ref"] for entry in manifest] == REFS

    live = uploaded.plan().snapshot.live
    assert [(row.ref, row.image_id) for row in live] == [*zip(REFS, _ours(uploaded), strict=True)]
    assert all(row.url.startswith("https://fake-etsy.test/") for row in live)


def test_apply_without_a_listing_id_fails_loudly(media: StageRun) -> None:
    media.lock = a_lock()

    with pytest.raises(EtsyListingNotMintedError):
        media.apply()


# ---------------------------------------------------------------- next applies


def test_a_second_apply_with_nothing_changed_uploads_nothing(
    etsy: FakeEtsyListingClient, uploaded: StageRun
) -> None:
    assert uploaded.plan().will_run is False
    uploaded.apply()

    assert len(etsy.uploads) == 4


def test_reordering_sends_a_new_order_and_reports_each_rank_that_moved(
    etsy: FakeEtsyListingClient, uploaded: StageRun
) -> None:
    """ADR-0038, decision 4: a change per rank whose ref differs from what was last
    applied, not a single "manifest changed" reason a badge cannot be drawn from.
    A one-step rotation shifts every rank though nothing was added or removed."""
    rotated = [MOSS, BLACK, BLUE_JEAN, IVORY]
    first_ids = _ours(uploaded, rotated)
    uploaded.edit(media=_media("moss", "black", "blue-jean", "ivory"))

    assert uploaded.plan().changes == tuple(
        MediaChange(rank, before, after)
        for rank, (before, after) in enumerate(zip(REFS, rotated, strict=True), start=1)
    )
    uploaded.apply()

    assert len(etsy.uploads) == 4, "no bytes should be re-sent for a pure reorder"
    assert etsy.updated[-1]["image_ids"] == first_ids


def test_dropping_a_media_entry_detaches_it(
    etsy: FakeEtsyListingClient, uploaded: StageRun
) -> None:
    kept = _ours(uploaded, REFS[:3])
    uploaded.edit(media=_media("black", "blue-jean", "ivory"))

    assert uploaded.plan().changes == (MediaChange(rank=4, before=MOSS, after=None),)
    uploaded.apply()

    assert etsy.updated[-1]["image_ids"] == kept
    assert _live_image_ids(etsy) == kept


def test_changed_bytes_re_upload_only_that_entry(
    etsy: FakeEtsyListingClient, uploaded: StageRun
) -> None:
    write_renders(uploaded.ctx.workspace, "black", content=b"changed-bytes")

    uploaded.apply()

    assert len(etsy.uploads) == 5
    assert etsy.uploads[-1] == b"changed-bytesblack"


def test_an_image_replaced_outside_the_tool_is_drift(
    etsy: FakeEtsyListingClient, uploaded: StageRun
) -> None:
    """Printify, or a person, putting another image in place of ours."""
    etsy.upload_listing_image(
        ETSY_SHOP_ID,
        ETSY_LISTING_ID,
        ImageUpload(
            file_name="replacement.png",
            contents=b"someone-elses-upload",
            rank=1,
            overwrite=True,
            listing_image_id=_ours(uploaded)[0],
        ),
    )

    stage_plan = uploaded.plan()

    assert stage_plan.will_run
    assert [drift.last_applied for drift in stage_plan.drift] == [[BLACK]]


# --------------------------------------------------------------- image limit


def _fill_with_foreign_images(etsy: FakeEtsyListingClient, count: int) -> None:
    for n in range(count):
        etsy.upload_listing_image(
            ETSY_SHOP_ID,
            ETSY_LISTING_ID,
            ImageUpload(file_name=f"old-{n}.png", contents=b"old", rank=n + 1),
        )


@pytest.mark.parametrize("filled", ["before-the-plan", "after-the-plan"])
def test_a_listing_full_of_old_images_makes_room_before_uploading(
    etsy: FakeEtsyListingClient, media: StageRun, filled: str
) -> None:
    """After the plan too: Printify's publish runs earlier in the same apply and puts
    its own mockups on the listing this stage's plan read empty."""
    read_empty = media.planned()
    _fill_with_foreign_images(etsy, MAX_IMAGES)

    media.apply(read_empty if filled == "after-the-plan" else None)

    assert _live_image_ids(etsy) == _ours(media)


def test_a_full_listing_keeps_our_unchanged_images_while_making_room(
    etsy: FakeEtsyListingClient, uploaded: StageRun
) -> None:
    _fill_with_foreign_images(etsy, MAX_IMAGES - len(COLOURS))
    write_renders(uploaded.ctx.workspace, "black", content=b"changed-bytes")
    uploads_before = len(etsy.uploads)

    uploaded.apply()

    assert len(etsy.uploads) == uploads_before + 1
    assert _live_image_ids(etsy) == _ours(uploaded)


# -------------------------------------------------------------- variation images


def test_variation_images_links_each_colour_to_its_uploaded_image(
    etsy: FakeEtsyListingClient, media: StageRun
) -> None:
    seed_colour_inventory(etsy)
    media.edit(etsy={"variation_images": TEMPLATE})

    lock = media.apply()

    links = etsy.get_listing_variation_images(ETSY_SHOP_ID, ETSY_LISTING_ID)
    assert len(links) == 4
    assert {link.value_id: link.image_id for link in links} == {
        100 + index: image_id for index, image_id in enumerate(_ours(media))
    }
    assert lock.applied["etsy_media"]["variation_images"] == dict(zip(COLOURS, REFS, strict=True))


def test_no_matching_colour_property_skips_the_feature_without_failing(
    etsy: FakeEtsyListingClient, media: StageRun
) -> None:
    """No inventory seeded at all -- decision 6's "reports and does nothing"."""
    media.edit(etsy={"variation_images": TEMPLATE})

    media.apply()

    assert etsy.get_listing_variation_images(ETSY_SHOP_ID, ETSY_LISTING_ID) == []


# ------------------------------------------------ videos and JPEGs


def _share(run: StageRun, name: str, content: bytes) -> str:
    shared = run.ctx.workspace.root / "common-media"
    shared.mkdir()
    (shared / name).write_bytes(content)
    return f"common-media/{name}"


def test_adding_a_video_leaves_the_images_as_they_were(
    etsy: FakeEtsyListingClient, uploaded: StageRun
) -> None:
    """Images are ranked among images: a video at position 2, where Etsy features it,
    is not a reason to re-order, re-upload or even re-send `image_ids`."""
    first, *rest = _media(*COLOURS)
    video = _share(uploaded, "size-guide.mp4", VIDEO.read_bytes())
    uploaded.edit(media=[first, video, *rest])

    stage_plan = uploaded.plan()
    assert stage_plan.will_run is False
    assert stage_plan.changes == ()
    assert [(row.rank, row.ref) for row in stage_plan.snapshot.desired] == [*enumerate(REFS, 1)]
    uploaded.apply()

    assert len(etsy.uploads) == 4
    assert len(etsy.updated) == 1


@pytest.mark.parametrize("name", ["care.jpg", "care.jpeg"])
def test_a_shared_jpeg_uploads_like_a_png(
    etsy: FakeEtsyListingClient, media: StageRun, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    jpeg = _share(media, name, b"jpeg-bytes")
    media.edit(media=[*_media("black"), jpeg])
    upload = Mock(wraps=etsy.upload_listing_image)
    monkeypatch.setattr(etsy, "upload_listing_image", upload)

    lock = media.apply()

    assert [e["ref"] for e in lock.applied["etsy_media"]["manifest"]] == [BLACK, jpeg]
    uploads = [call.args[2] for call in upload.call_args_list]
    render, sent = sorted(uploads, key=lambda each: each.rank)
    assert (render.file_name, render.rank) == ("black.png", 1)
    assert (sent.file_name, sent.rank, sent.contents) == (name, 2, b"jpeg-bytes")


# --------------------------------------------------------- two uploads at a time


class SlowEtsy:
    """Stands in front of the fake's uploads: each takes its colour's time, and one may be
    refused."""

    def __init__(self, etsy: FakeEtsyListingClient, monkeypatch: pytest.MonkeyPatch) -> None:
        self.seconds: dict[str, float] = {}
        self.refused: str | None = None
        self.most_at_once = 0
        self._now = 0
        self._lock = threading.Lock()
        self._real = etsy.upload_listing_image
        monkeypatch.setattr(etsy, "upload_listing_image", self._upload)

    def _upload(self, shop_id: int, listing_id: int, upload: ImageUpload) -> Any:
        colour = Path(upload.file_name).stem
        with self._lock:
            self._now += 1
            self.most_at_once = max(self.most_at_once, self._now)
        try:
            time.sleep(self.seconds.get(colour, 0.01))
            if colour == self.refused:
                raise UserFacingError("Etsy refused it")
            with self._lock:
                return self._real(shop_id, listing_id, upload)
        finally:
            with self._lock:
                self._now -= 1


@pytest.fixture
def slow(etsy: FakeEtsyListingClient, monkeypatch: pytest.MonkeyPatch) -> SlowEtsy:
    return SlowEtsy(etsy, monkeypatch)


def _failed_apply(run: StageRun) -> None:
    """An apply that fails, the lockfile it left on disk carried into the next."""
    written: list[Lockfile] = []
    with pytest.raises(UserFacingError, match="refused"):
        execute(run.ctx, run.planned(), run.lock, record=written.append)
    run.lock = written[-1]


def test_two_images_upload_at_once_and_keep_their_order(
    etsy: FakeEtsyListingClient, media: StageRun, slow: SlowEtsy
) -> None:
    slow.seconds = {"black": 0.12, "blue-jean": 0.01, "ivory": 0.06, "moss": 0.01}

    media.apply()

    assert slow.most_at_once == 2
    assert _ours(media) != sorted(_ours(media)), "they landed out of order"
    assert _live_image_ids(etsy) == _ours(media)


def test_an_apply_that_failed_part_way_sends_only_what_is_missing(
    etsy: FakeEtsyListingClient, media: StageRun, slow: SlowEtsy
) -> None:
    slow.refused = "ivory"
    _failed_apply(media)
    landed = dict(media.lock.remote["etsy_image_ids"])
    assert media.lock.incomplete is not None
    assert IVORY not in landed
    assert {BLACK, BLUE_JEAN} <= set(landed)

    slow.refused = None
    media.apply()

    assert len(etsy.uploads) == len(REFS), "no image went twice"
    assert {ref: media.lock.remote["etsy_image_ids"][ref] for ref in landed} == landed
    assert _live_image_ids(etsy) == _ours(media)
    assert media.plan().will_run is False


def test_after_a_failure_no_further_upload_starts(
    etsy: FakeEtsyListingClient, media: StageRun, slow: SlowEtsy
) -> None:
    slow.refused = "black"
    slow.seconds = {"black": 0.01, "blue-jean": 0.15}

    _failed_apply(media)

    assert BLUE_JEAN in media.lock.remote["etsy_image_ids"], "already on its way, so kept"
    assert len(etsy.uploads) <= 2


def test_a_picture_changed_after_a_failed_apply_is_sent_again(
    etsy: FakeEtsyListingClient, media: StageRun, slow: SlowEtsy
) -> None:
    slow.refused = "moss"
    _failed_apply(media)
    before = media.lock.remote["etsy_image_ids"][BLACK]
    write_renders(media.ctx.workspace, "black", content=b"another picture")

    slow.refused = None
    media.apply()

    assert media.lock.remote["etsy_image_ids"][BLACK] != before
    assert etsy.uploads[-2:].count(b"another pictureblack") == 1


def test_a_lockfile_from_before_the_hashes_were_kept_uploads_nothing_again(
    etsy: FakeEtsyListingClient, uploaded: StageRun
) -> None:
    remote = {k: v for k, v in uploaded.lock.remote.items() if k != "etsy_image_hashes"}
    uploaded.lock = uploaded.lock.model_copy(update={"remote": remote})
    uploaded.edit(media=_media(*reversed(COLOURS)))

    uploaded.apply()

    assert len(etsy.uploads) == len(REFS)


def test_an_image_dropped_from_an_older_lockfile_is_forgotten(
    etsy: FakeEtsyListingClient, uploaded: StageRun
) -> None:
    applied = uploaded.lock.applied["etsy_media"]
    manifest = [entry for entry in applied["manifest"] if entry["ref"] != MOSS]
    remote = {k: v for k, v in uploaded.lock.remote.items() if k != "etsy_image_hashes"}
    uploaded.lock = uploaded.lock.model_copy(
        update={"remote": remote, "applied": {"etsy_media": {**applied, "manifest": manifest}}}
    )
    uploaded.edit(media=_media("ivory", "black"))

    uploaded.apply()

    assert set(uploaded.lock.remote["etsy_image_ids"]) == {IVORY, BLACK}
    assert _live_image_ids(etsy) == _ours(uploaded, [IVORY, BLACK])
    assert len(etsy.uploads) == len(REFS)
