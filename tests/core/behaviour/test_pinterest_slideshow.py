"""The slideshow pin (technical design, *Media and rendering*; plan, PR 11): 4-6 gallery images,
each cropped like a plain mockup, 2.5 s each with a 0.4 s cross-fade, encoded by PyAV as a
1000 × 1000, 30 fps H.264 ``yuv420p`` MP4 beside a JPEG cover of its first slide. Renders run
for real on small fixture images through the render queue (plan, P4)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import av
import pytest
from PIL import Image

from etsy_listings.core.application.pinterest.renders import PinRenders
from etsy_listings.core.pinterest.model import Pin, PinWeek, SlidesSource
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.video import VideoFacts, probe_video
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING
from tests.support.layer_doubles import calls
from tests.support.pinterest import WEEK, SynchronousPinRenders, make_pin, pin_id, shows

PIN_ID = pin_id(1)
FOLDER = f".state/pinterest/{WEEK}/media"
COLOURS = {
    "red": (200, 30, 30),
    "green": (30, 160, 60),
    "blue": (30, 60, 200),
    "yellow": (230, 200, 40),
    "cyan": (40, 200, 220),
    "purple": (140, 40, 160),
}
FOUR = list(COLOURS)[:4]


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    return Workspace.discover(root_override=workspace_root)


@pytest.fixture
def renders(workspace: Workspace) -> PinRenders:
    return SynchronousPinRenders(workspace)


def _slides(workspace: Workspace, names: list[str]) -> tuple[str, ...]:
    """A small solid-colour gallery render of ``flat-lay-01`` per name."""
    refs = []
    for name in names:
        path = workspace.render_file(FIXTURE_LISTING, "flat-lay-01", name)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (480, 576), COLOURS[name]).save(path)
        refs.append(path.relative_to(workspace.root).as_posix())
    return tuple(refs)


def _rendered(renders: PinRenders, workspace: Workspace, slides: tuple[str, ...]) -> Pin:
    store = PinterestStore(workspace)
    store.put_week(PinWeek(id=WEEK, status="building", created_at=datetime.now(UTC)))
    store.put_pin(make_pin(pattern="video", source=SlidesSource(slides=slides)))
    renders.submit(PIN_ID)
    pin = store.pin(PIN_ID)
    assert pin is not None
    return pin


def _frames(workspace: Workspace, pin: Pin) -> list[Image.Image]:
    assert pin.media.file is not None
    with av.open(str(workspace.root / pin.media.file)) as container:
        return [frame.to_image() for frame in container.decode(video=0)]


@pytest.mark.parametrize(("count", "seconds"), [(4, 10.0), (6, 15.0)])
def test_the_slideshow_is_a_1000_by_1000_30_fps_h264_mp4_of_2_5_s_a_slide(
    workspace: Workspace, renders: PinRenders, count: int, seconds: float
) -> None:
    pin = _rendered(renders, workspace, _slides(workspace, list(COLOURS)[:count]))

    assert pin.media.render == "done", pin.media.render_error
    assert pin.media.file == f"{FOLDER}/{PIN_ID}.mp4"
    video = workspace.root / pin.media.file
    facts = probe_video(video)
    assert isinstance(facts, VideoFacts), facts
    assert (facts.width, facts.height, facts.has_audio) == (1000, 1000, False)
    assert facts.duration_seconds == pytest.approx(seconds, abs=1 / 30)
    with av.open(str(video)) as container:
        stream = container.streams.video[0]
        codec = stream.codec_context
        assert (codec.name, codec.pix_fmt) == ("h264", "yuv420p")
        assert (stream.average_rate, stream.frames) == (30, count * 75)


def test_each_slide_holds_then_fades_into_the_next_and_the_first_is_the_cover(
    workspace: Workspace, renders: PinRenders
) -> None:
    """Each slide is cropped as a plain mockup, above the label band where every template photo
    draws its colour's name (``render.LABEL_BAND``)."""
    refs = _slides(workspace, FOUR)
    for ref in refs:
        with Image.open(workspace.root / ref) as image:
            labelled = image.copy()
        labelled.paste((0, 0, 0), (0, 576 - 57, 480, 576))  # the bottom 10%
        labelled.save(workspace.root / ref)

    pin = _rendered(renders, workspace, refs)

    frames = _frames(workspace, pin)
    middle, bottom = (500, 500), (500, 990)
    for n, name in enumerate(FOUR):
        assert shows(frames[n * 75 + 30], middle, COLOURS[name], 12)
        assert shows(frames[n * 75 + 30], bottom, COLOURS[name], 12)
    halfway = frames[75 - 6]  # in the 12-frame (0.4 s) cross-fade
    assert not shows(halfway, middle, COLOURS["red"], 12)
    assert not shows(halfway, middle, COLOURS["green"], 12)
    assert shows(frames[-1], middle, COLOURS["yellow"], 12)
    assert pin.media.cover == f"{FOLDER}/{PIN_ID}-cover.jpg"
    with Image.open(workspace.root / pin.media.cover) as cover:
        assert (cover.format, cover.size) == ("JPEG", (1000, 1000))
        assert shows(cover, middle, COLOURS["red"])
        assert shows(cover, bottom, COLOURS["red"])


def test_every_slide_gets_the_logo_before_encoding(
    workspace: Workspace, renders: PinRenders, fake_layers: Path
) -> None:
    logo = workspace.root / "common-media" / "pinterest-logo.png"
    logo.parent.mkdir(exist_ok=True)
    Image.new("RGBA", (300, 300), (255, 0, 0, 255)).save(logo)

    pin = _rendered(renders, workspace, _slides(workspace, FOUR))

    assert calls(fake_layers) == ["render"] * 4
    # The fake worker answers every render with one fill colour.
    assert shows(_frames(workspace, pin)[0], (500, 500), (200, 40, 90), 12)


def test_fewer_than_4_slides_fail_with_the_reason(
    workspace: Workspace, renders: PinRenders
) -> None:
    pin = _rendered(renders, workspace, _slides(workspace, FOUR[:3]))

    assert (pin.media.render, pin.media.file) == ("failed", None)
    assert "at least 4" in (pin.media.render_error or "")
    assert not list((workspace.root / FOLDER).glob("*"))
