"""Locks in the video behaviour `FakeEtsyListingClient` has to reproduce,
because the fake's `gallery()` is the only place a behaviour test can see
where a video sits -- the real API never reports it (features/etsy-listing-20260910/spec.md
decision 9, "Testing").

The sequence tests replay the recon's labelled probe step for step: images
IMG 1-5 and videos A and B on a throwaway draft, with the gallery each row of
decision 9's "Where a video appears" table records, as read by eye in Shop
Manager on 2026-09-25.
"""

from __future__ import annotations

import pytest

from etsy_listings.core.clients.etsy.fakes import FakeEtsyListingClient, GallerySlot
from etsy_listings.core.clients.etsy.listings import (
    ImageUpload,
    VideoBudgetExhaustedError,
    VideoSlotsFullError,
)
from etsy_listings.core.clients.etsy.models import VariationImageLink
from etsy_listings.core.clients.etsy.transport import EtsyApiError

SHOP_ID = 67961328
LISTING_ID = 4582417670


class Probe:
    """The recon's draft: labelled images and videos, and the gallery read
    back in those labels."""

    def __init__(self, client: FakeEtsyListingClient | None = None) -> None:
        self.client = client or FakeEtsyListingClient()
        self.client.seed_listing(LISTING_ID, shop_id=SHOP_ID)
        self.images: dict[str, int] = {}
        self.videos: dict[str, int] = {}

    @classmethod
    def of(cls, *labels: str, client: FakeEtsyListingClient | None = None) -> Probe:
        """A probe with each label uploaded in turn: digits are images, letters videos."""
        probe = cls(client)
        for label in labels:
            (probe.image if label.isdigit() else probe.video)(label)
        return probe

    def image(self, label: str) -> None:
        image = self.client.upload_listing_image(
            SHOP_ID,
            LISTING_ID,
            ImageUpload(
                file_name=f"img{label}.png", contents=label.encode(), rank=len(self.images) + 1
            ),
        )
        self.images[label] = image.listing_image_id

    def video(self, label: str) -> None:
        video = self.client.upload_listing_video(
            SHOP_ID, LISTING_ID, file_name=f"video-{label}.mp4", contents=label.encode()
        )
        self.videos[label] = video.video_id

    def image_ids(self, *labels: str) -> None:
        self.client.update_listing(
            SHOP_ID, LISTING_ID, {"image_ids": [self.images[label] for label in labels]}
        )

    def delete(self, label: str) -> None:
        self.client.delete_listing_video(SHOP_ID, LISTING_ID, self.videos[label])

    def attach(self, label: str) -> None:
        self.client.attach_listing_video(SHOP_ID, LISTING_ID, self.videos[label])

    def videos_listed(self) -> list[tuple[str, str]]:
        """Each video's label and state, in the order the listing reads back."""
        listing = self.client.get_listing(LISTING_ID, include_videos=True)
        assert listing is not None
        labels = {video_id: label for label, video_id in self.videos.items()}
        return [(labels[v.video_id], v.video_state) for v in listing.videos]

    def gallery(self) -> list[str]:
        names = {GallerySlot("image", i): label for label, i in self.images.items()}
        names |= {GallerySlot("video", i): label for label, i in self.videos.items()}
        return [names[slot] for slot in self.client.gallery(LISTING_ID)]


def test_videos_are_active_at_once_listed_newest_first_and_absent_unless_asked_for() -> None:
    probe = Probe.of("1", "A")
    assert probe.videos_listed() == [("A", "active")]
    probe.video("B")
    assert probe.videos_listed() == [("B", "active"), ("A", "active")]

    listing = probe.client.get_listing(LISTING_ID)
    assert listing is not None
    assert listing.videos == ()


def test_the_only_video_is_featured_at_position_two() -> None:
    assert Probe.of("1", "2", "3", "A").gallery() == ["1", "A", "2", "3"]


def test_each_row_of_decision_9_places_the_videos_as_measured() -> None:
    probe = Probe.of("1", "2", "3", "4", "A", "B", "5")
    # Row 1: the second video is anchored after the images it found.
    assert probe.gallery() == ["1", "A", "2", "3", "4", "B", "5"]

    # Row 2: reordering images leaves the second video at its count.
    probe.image_ids("5", "4", "3", "2", "1")
    assert probe.gallery() == ["5", "A", "4", "3", "2", "B", "1"]

    # Row 3: re-attaching anchors afresh, here while IMG 5 is the only image.
    probe.delete("B")
    probe.image_ids("5")
    probe.attach("B")
    probe.image_ids("5", "4", "3", "2", "1")
    assert probe.gallery() == ["5", "A", "B", "4", "3", "2", "1"]

    # Row 4: deleting the featured video promotes the other.
    probe.delete("A")
    assert probe.gallery() == ["5", "B", "4", "3", "2", "1"]

    # Row 5: a re-attached video is no longer the one attached longest.
    probe.attach("A")
    assert probe.gallery() == ["5", "B", "4", "3", "2", "1", "A"]

    # A move by re-attaching sends no bytes.
    assert probe.client.video_uploads == [b"A", b"B"]
    assert probe.client.video_attaches == [probe.videos["B"], probe.videos["A"]]


# ------------------------------------------------------------ image_ids


def test_a_video_id_in_image_ids_is_refused_and_changes_nothing() -> None:
    """Measured: `400` "That ListingImage does not exist", nothing changed."""
    probe = Probe.of("1", "2", "3", "4", "A", "B", "5")
    ids = [probe.images["1"], probe.videos["B"], probe.images["2"]]

    with pytest.raises(EtsyApiError) as caught:
        probe.client.update_listing(SHOP_ID, LISTING_ID, {"image_ids": ids})

    assert caught.value.status_code == 400
    assert caught.value.error == (
        "There was a problem with /images : That ListingImage does not exist."
    )
    assert probe.gallery() == ["1", "A", "2", "3", "4", "B", "5"]


def test_detaching_an_image_deletes_its_swatch_link_for_good() -> None:
    """Measured on duke: cut `image_ids` to one image and restore all five,
    and only the survivor's link is left. Restoring an image restores nothing
    else -- which is why the stage re-asserts swatches after every cut."""
    probe = Probe.of("1", "2", "3")
    links = [
        VariationImageLink(property_id=513, value_id=value, image_id=probe.images[label])
        for value, label in ((1, "1"), (2, "2"), (3, "3"))
    ]
    probe.client.update_variation_images(SHOP_ID, LISTING_ID, links)

    probe.image_ids("1")
    probe.image_ids("1", "2", "3")

    remaining = probe.client.get_listing_variation_images(SHOP_ID, LISTING_ID)
    assert [link.image_id for link in remaining] == [probe.images["1"]]
    assert probe.gallery() == ["1", "2", "3"]


# --------------------------------------------------------------- limits


def test_a_third_active_video_is_refused_with_409() -> None:
    probe = Probe.of("1", "A", "B")

    with pytest.raises(VideoSlotsFullError) as caught:
        probe.video("C")

    assert caught.value.status_code == 409
    assert probe.client.video_uploads == [b"A", b"B"]


def test_the_eleventh_association_in_a_day_is_refused_on_that_listing_alone() -> None:
    """Measured on duke: re-attaches count as uploads do, and the 400 comes with no
    video on the listing at all."""
    now = 1_000_000.0
    probe = Probe.of("1", "A", client=FakeEtsyListingClient(clock=lambda: now))
    for _ in range(9):
        now += 60
        probe.delete("A")
        probe.attach("A")
    probe.delete("A")

    with pytest.raises(VideoBudgetExhaustedError) as caught:
        probe.attach("A")
    assert caught.value.status_code == 400
    assert probe.gallery() == ["1"]

    other = 4582417671
    probe.client.seed_listing(other, shop_id=SHOP_ID)
    probe.client.upload_listing_video(SHOP_ID, other, file_name="x.mp4", contents=b"x")

    # The first association was 24 hours ago, less a second.
    now += 24 * 60 * 60 - 9 * 60 - 1
    with pytest.raises(VideoBudgetExhaustedError):
        probe.attach("A")
    now += 1
    probe.attach("A")
    assert probe.gallery() == ["1", "A"]


def test_an_inactive_video_stays_listed_takes_no_slot_and_does_not_show() -> None:
    """Measured after a legacy-mode upload: the others turn `inactive` but
    stay in every list, and a listing holding two inactive videos accepted
    two re-attaches, each reactivating one."""
    probe = Probe.of("1")
    first = probe.client.seed_video(LISTING_ID, video_state="inactive")
    second = probe.client.seed_video(LISTING_ID, video_state="inactive")
    probe.videos |= {"X": first.video_id, "Y": second.video_id}
    assert probe.videos_listed() == [("Y", "inactive"), ("X", "inactive")]
    assert probe.gallery() == ["1"]

    probe.attach("Y")
    probe.video("A")
    assert probe.gallery() == ["1", "Y", "A"]
    assert probe.videos_listed() == [("A", "active"), ("Y", "active"), ("X", "inactive")]

    probe.delete("X")
    assert probe.videos_listed() == [("A", "active"), ("Y", "active")]


def test_a_seeded_active_video_is_placed_like_an_attach_without_spending_budget() -> None:
    """A foreign video already on the listing -- a seller's own, uploaded in
    Shop Manager -- for the stage's sweep to find."""
    probe = Probe.of("1", "2")
    foreign = probe.client.seed_video(LISTING_ID)
    probe.videos["F"] = foreign.video_id
    probe.video("A")

    assert probe.gallery() == ["1", "F", "2", "A"]
    assert probe.client.video_uploads == [b"A"]


# --------------------------------------------------- what was not measured


def test_what_decision_9_did_not_measure_is_refused_rather_than_guessed() -> None:
    """A stage that comes to depend on one of these finds out here, not
    against a real listing."""
    probe = Probe.of("1", "A")

    with pytest.raises(ValueError, match=r"unmeasured: attaching .* already active"):
        probe.attach("A")
    with pytest.raises(ValueError, match=r"unmeasured: attaching .* never had"):
        probe.client.attach_listing_video(SHOP_ID, LISTING_ID, 1)
    probe.delete("A")
    with pytest.raises(ValueError, match=r"unmeasured: deleting .* not on the listing"):
        probe.delete("A")


def test_a_file_that_is_neither_mp4_nor_mov_is_refused_as_the_real_client_refuses_it() -> None:
    probe = Probe.of("1")

    with pytest.raises(ValueError, match="webm"):
        probe.client.upload_listing_video(SHOP_ID, LISTING_ID, file_name="a.webm", contents=b"x")

    assert probe.client.video_uploads == []
