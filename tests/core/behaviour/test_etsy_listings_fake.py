"""Locks in the two measured behaviours `FakeEtsyListingClient` has to
reproduce or it blesses a broken media stage (features/etsy-listing-20260910/spec.md, "Testing"):
`image_ids` as a full-replacement set that detaches omissions, and
`overwrite: true` replacing an image in place rather than colliding with it.
"""

from __future__ import annotations

import pytest

from etsy_listings.core.clients.etsy.fakes import FakeEtsyListingClient
from etsy_listings.core.clients.etsy.listings import ImageUpload
from etsy_listings.core.clients.etsy.models import VariationImageLink
from etsy_listings.core.clients.etsy.transport import EtsyApiError
from etsy_listings.core.config.media import MAX_IMAGES

SHOP_ID = 67961328
LISTING_ID = 4572550919


class Draft:
    """A draft listing in the fake shop."""

    def __init__(self) -> None:
        self.client = FakeEtsyListingClient()
        self.client.seed_listing(LISTING_ID, shop_id=SHOP_ID)

    def upload(self, name: str, rank: int, replacing: int | None = None) -> int:
        upload = ImageUpload(
            file_name=f"{name}.png",
            contents=name.encode(),
            rank=rank,
            overwrite=replacing is not None,
            listing_image_id=replacing,
        )
        return self.client.upload_listing_image(SHOP_ID, LISTING_ID, upload).listing_image_id

    def send_image_ids(self, *ids: int) -> None:
        self.client.update_listing(SHOP_ID, LISTING_ID, {"image_ids": list(ids)})

    def images(self) -> list[tuple[int, int]]:
        """Each image's id and rank, in order."""
        listing = self.client.get_listing(LISTING_ID, include_images=True)
        assert listing is not None
        return [(image.listing_image_id, image.rank) for image in listing.images]

    def link(self, *image_ids: int) -> None:
        links = [VariationImageLink(property_id=513, value_id=1, image_id=i) for i in image_ids]
        self.client.update_variation_images(SHOP_ID, LISTING_ID, links)

    def linked(self) -> list[int]:
        links = self.client.get_listing_variation_images(SHOP_ID, LISTING_ID)
        return [link.image_id for link in links]


@pytest.fixture
def draft() -> Draft:
    return Draft()


def test_image_ids_reorders_the_full_set_and_detaches_whatever_it_omits(draft: Draft) -> None:
    """A Printify mockup landing outside the manifest leaves the moment
    `image_ids` is next sent -- an id omitted from the list is detached, not
    merely left unordered."""
    a = draft.upload("a", 1)
    assert draft.images() == [(a, 1)]
    b = draft.upload("b", 2)
    mockup = draft.upload("printify-mockup", 3)

    draft.send_image_ids(b, a, mockup)
    assert [image for image, _ in draft.images()] == [b, a, mockup]

    draft.send_image_ids(b, a)
    assert [image for image, _ in draft.images()] == [b, a]


def test_image_ids_cannot_empty_a_listing_of_images(draft: Draft) -> None:
    image = draft.upload("a", 1)

    with pytest.raises(ValueError, match="will not empty"):
        draft.send_image_ids()

    assert draft.images() == [(image, 1)]


def test_an_upload_past_the_image_limit_is_refused_and_changes_nothing(draft: Draft) -> None:
    uploaded = [draft.upload(str(n), n + 1) for n in range(MAX_IMAGES)]

    with pytest.raises(EtsyApiError, match="only allowed"):
        draft.upload("extra", 1)

    assert [image for image, _ in draft.images()] == uploaded


def test_overwrite_replaces_in_place_and_leaves_the_images_variation_link_dangling(
    draft: Draft,
) -> None:
    """Measured: replacing an image does not repoint or drop the swatch link
    that referenced it -- the read still answers with the stale id, which is
    what makes the media stage's live projection the only thing that can
    notice."""
    first, second = draft.upload("a", 1), draft.upload("b", 2)
    draft.link(first)

    replaced = draft.upload("a-v2", 1, replacing=first)

    assert [image for image, _ in draft.images()] == [replaced, second]
    assert replaced != first, "a new id, not the old one"
    assert draft.linked() == [first]


def test_an_empty_list_clears_the_links(draft: Draft) -> None:
    draft.link(2)
    assert draft.linked() == [2]
    draft.link()
    assert draft.linked() == []
