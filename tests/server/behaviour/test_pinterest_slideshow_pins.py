"""The agent's slideshow pins (plan, PR 11; technical design, *The CLI*, *Media and rendering*):
``pin add --pattern video`` takes the listing's gallery images, an optional ``--mockup`` first,
up to 6; it is refused under 4 and past ``mix.json``'s videos. The slideshow renders for real
(:class:`~tests.support.pinterest.PinWorld`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from etsy_listings.core.application.pinterest.jobs import BUILD_JOB

from tests.support.builders import edit_listing
from tests.support.pinterest import MOCKUP, WEEK, PinWorld, missing, photo, pin_id, pin_shop

COLOURS = ("black", "blue-jean", "ivory")
GALLERY = [f".cache/renders/take-a-hike/flat-lay-01/{colour}.png" for colour in COLOURS]
"""With :data:`MOCKUP` (moss), the fixture listing's four gallery images, in its media order."""
MEDIA = f".state/pinterest/{WEEK}/media/{pin_id(1)}"


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    return pin_shop(workspace_root, monkeypatch)


@pytest.fixture
def gallery(world: PinWorld) -> PinWorld:
    """The listing's four mockup photos on disk."""
    for ref in GALLERY:
        photo(world.workspace.root / ref)
    return world


def test_a_video_pin_is_the_gallery_as_a_slideshow_and_the_mix_allows_one(
    gallery: PinWorld,
) -> None:
    gallery.run(BUILD_JOB)

    pin = gallery.add(pattern="video", mockup=MOCKUP)["pin"]

    # --mockup starts the slideshow; the rest follow in the gallery's order.
    assert (pin["pattern"], pin["source"]) == ("video", {"slides": [MOCKUP, *GALLERY]})
    assert pin["media"] == {
        "file": f"{MEDIA}.mp4",
        "cover": f"{MEDIA}-cover.jpg",
        "render": "done",
        "render_error": None,
    }
    assert (gallery.workspace.root / f"{MEDIA}.mp4").is_file()
    assert (gallery.workspace.root / f"{MEDIA}-cover.jpg").is_file()
    [error] = gallery.add(ok=False, slot=2, pattern="video")["errors"]
    assert error["field"] == "pattern"
    assert "no more videos this week (1)" in error["message"]


def test_without_mockup_the_slideshow_follows_the_gallery_without_its_cards(
    gallery: PinWorld,
) -> None:
    """A size guide or info card from common-media is not a mockup photo to crop."""
    card = "common-media/size-guide.png"
    photo(gallery.workspace.root / card)
    photos = [{"template": "flat-lay-01", "colour": colour} for colour in (*COLOURS, "moss")]
    edit_listing(gallery.workspace.root, media=[card, *photos])
    gallery.run(BUILD_JOB)

    pin = gallery.add(pattern="video", mockup="")["pin"]

    assert pin["source"] == {"slides": [*GALLERY, MOCKUP]}


def test_a_listing_with_fewer_than_4_gallery_images_is_refused_with_the_reason(
    world: PinWorld,
) -> None:
    world.run(BUILD_JOB)  # only the moss mockup is on disk

    [error] = world.add(ok=False, pattern="video")["errors"]

    assert error["field"] == "pattern"
    assert not missing(error["message"], "at least 4 mockup photos", "has 1")


def test_a_slideshow_shows_a_model_only_when_the_agent_says_so(gallery: PinWorld) -> None:
    """Pinterest is told of an AI-made person (D7, ADR-0082); only the agent sees the photos."""
    gallery.run(BUILD_JOB)

    plain = gallery.add(pattern="video", mockup=MOCKUP)["pin"]
    words = {"title": plain["title"], "description": plain["description"], "board": plain["board"]}
    video = {"pattern": "video", "mockup": MOCKUP, "new-board": "yes", **words}
    shown = gallery.replace(plain["id"], **video, **{"shows-model": "yes"})["pin"]
    # The seller's own Change image leaves no model in the picture.
    gallery.post(f"pins/{plain['id']}/image", {"pattern": "mockup", "mockup": MOCKUP})

    assert (plain["shows_model"], shown["shows_model"]) == (False, True)
    assert gallery.pin(plain["id"]).shows_model is False


def test_only_a_slideshow_or_a_model_shot_shows_a_model(gallery: PinWorld) -> None:
    gallery.run(BUILD_JOB)

    [error] = gallery.add(ok=False, **{"shows-model": "yes"})["errors"]

    assert error == {"field": "shows_model", "message": "--shows-model is for a video"}
