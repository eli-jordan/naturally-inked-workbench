"""The bulk-create CSV (technical design, *Posting*; spikes, S3): Pinterest's columns, the media
on the Pages site, and each publish date in UTC with no zone written."""

from __future__ import annotations

import csv
import io

import pytest

from etsy_listings.core.config.pinterest import PostingSettings
from etsy_listings.core.pinterest.bulk_csv import bulk_csv, pages_path
from etsy_listings.core.pinterest.model import PinMedia, SlidesSource

from tests.support.pinterest import WEEK, make_pin

PAGES = "https://eli-jordan.github.io/naturallyinkedstudio-pins/"
MEDIA = ".state/pinterest/2026-12-28/media/2026-12-28-1"
LINK = "https://naturallyinkedstudio.etsy.com/listing/4630158848"
PIN = make_pin(media=PinMedia(file=f"{MEDIA}.jpg", render="done"), link=LINK)
ROW = {
    "Title": "Hiking Shirt 1",
    "Media URL": f"{PAGES}media/2026-12-28/2026-12-28-1.jpg",
    "Pinterest board": "Hiking Shirts",
    "Thumbnail": "",
    "Description": "A retro hiking shirt.",
    "Link": LINK,
    "Publish date": "2026-12-29T01:00:00",
    "Keywords": "",
}


def _rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def test_an_image_pin_s_row() -> None:
    text = bulk_csv([PIN], {PIN.id: ("hiking shirt", "2027 party")}, PostingSettings())

    assert text.splitlines()[0] == ",".join(ROW)
    assert _rows(text) == [{**ROW, "Keywords": "hiking shirt,2027 party"}]


def test_a_video_pin_s_row_names_its_cover_as_the_thumbnail() -> None:
    media = PinMedia(file=f"{MEDIA}.mp4", cover=f"{MEDIA}-cover.jpg", render="done")
    slides = SlidesSource(slides=("a.png", "b.png"))
    video = PIN.model_copy(update={"pattern": "video", "source": slides, "media": media})

    [row] = _rows(bulk_csv([video], {}, PostingSettings()))

    assert row["Media URL"] == f"{PAGES}media/2026-12-28/2026-12-28-1.mp4"
    assert row["Thumbnail"] == f"{PAGES}media/2026-12-28/2026-12-28-1-cover.jpg"


@pytest.mark.parametrize(
    "settings",
    [
        PostingSettings(account_time_zone="America/Los_Angeles"),
        PostingSettings(pages_url=PAGES.rstrip("/")),
    ],
)
def test_the_account_s_zone_and_a_url_without_its_last_slash_change_nothing(
    settings: PostingSettings,
) -> None:
    assert _rows(bulk_csv([PIN], {}, settings)) == [ROW]


def test_each_media_file_s_place_on_the_pages_site() -> None:
    assert pages_path(f"{MEDIA}.jpg", WEEK) == "media/2026-12-28/2026-12-28-1.jpg"


def test_a_pin_posted_early_is_left_out_of_the_csv() -> None:
    early = PIN.model_copy(update={"id": "2026-12-28-2", "posted_early": True})

    assert _rows(bulk_csv([PIN, early], {}, PostingSettings())) == [ROW]
