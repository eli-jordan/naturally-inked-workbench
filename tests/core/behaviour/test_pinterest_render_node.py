"""A pin's logo drawn by the real Node layer renderer (``layers_node``; technical design, *Media
and rendering*): 120 px, 40 px from the top and left, over the pin's image at its own size
(a 2:3 artwork pin, a square slideshow), in the JPEG, and on a slideshow's frames before they
are encoded."""

from __future__ import annotations

from pathlib import Path

import av
import pytest
from PIL import Image

from etsy_listings.core.layers.renderer import LayerRenderer
from etsy_listings.core.pinterest.model import ArtworkSource, SlidesSource
from etsy_listings.core.pinterest.render import Logo, render_pin
from etsy_listings.core.pinterest.video import render_slideshow
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING
from tests.support.pinterest import make_pin, shows

pytestmark = pytest.mark.layers_node

GREEN = (0x2F, 0x4F, 0x2F)
RED = (255, 0, 0)


@pytest.fixture
def logo(tmp_path: Path) -> Logo:
    path = tmp_path / "logo.png"
    Image.new("RGB", (300, 300), RED).save(path)
    return Logo("common-media/logo.png", path)


def test_the_logo_sits_120_px_square_40_px_from_the_top_left(
    workspace_root: Path, layer_renderer: LayerRenderer, tmp_path: Path, logo: Logo
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    artwork = ArtworkSource(artwork="designs/take-a-hike.png", colour="#2f4f2f")
    out = tmp_path / "pin.jpg"

    pin = make_pin(pattern="artwork", source=artwork)
    render_pin(workspace, pin, out, logo=logo, renderer=layer_renderer)

    with Image.open(out) as image:
        assert image.size == (1000, 1500)
        inside = [(45, 45), (100, 100), (155, 155)]
        outside = [(35, 100), (100, 35), (165, 100), (100, 165)]
        assert all(shows(image, point, RED, 8) for point in inside)
        assert all(shows(image, point, GREEN, 8) for point in outside)


def test_a_square_slideshow_s_first_frame_and_cover_carry_the_logo(
    workspace_root: Path, layer_renderer: LayerRenderer, tmp_path: Path, logo: Logo
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    slides = []
    for colour in ("moss", "sand", "navy", "rust"):
        path = workspace.render_file(FIXTURE_LISTING, "flat-lay-01", colour)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (480, 576), GREEN).save(path)
        slides.append(path.relative_to(workspace.root).as_posix())
    video, cover = tmp_path / "pin.mp4", tmp_path / "pin-cover.jpg"

    pin = make_pin(pattern="video", source=SlidesSource(slides=tuple(slides)))
    render_slideshow(workspace, pin, video, cover, logo=logo, renderer=layer_renderer)

    with av.open(str(video)) as container:
        first = next(container.decode(video=0)).to_image()
    with Image.open(cover) as image:
        for picture in (first, image):
            assert picture.size == (1000, 1000)
            assert shows(picture, (100, 100), RED, 8)
            assert shows(picture, (500, 500), GREEN, 8)
            assert shows(picture, (200, 100), GREEN, 8)
