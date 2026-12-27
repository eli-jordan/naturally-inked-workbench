"""Contract layer for the signed-in Etsy surface the stages and editor use:
payload shape, shop-section creation, both `image_ids` encodings, and the two asymmetric reads
(`GET .../listings/{id}` works, `GET .../shops/{shop}/listings/{id}` 404s;
the images endpoint 404s for every id, valid or invented).

`etsy-listing.json` is transcribed from a real response recorded on
2026-09-10 (docs/research/printify-etsy-integration.md, "Phase 3 recon"), including
the parts that make the naive implementation wrong: the comma-separated
`image_ids` encoding versus the repeated-key one that destroys images.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from etsy_listings.core.clients.etsy.listings import (
    EtsyListingClient,
    ImageUpload,
    VideoBudgetExhaustedError,
    VideoSlotsFullError,
)
from etsy_listings.core.clients.etsy.models import Listing, VariationImageLink
from etsy_listings.core.clients.etsy.transport import EtsyApiError
from etsy_listings.core.errors import UserFacingError

from tests.support.http import Recorder, etsy_transport, recorded

LISTING_ID = 4572550919
SHOP_ID = 67961328
SHOP = f"/v3/application/shops/{SHOP_ID}"
LISTING_PAYLOAD = recorded("etsy-listing")


def _client(handler) -> EtsyListingClient:
    return EtsyListingClient(etsy_transport(handler))


def _results(*results: dict) -> dict:
    return {"count": len(results), "results": list(results)}


def _refusing(status: int, error: str) -> Recorder:
    return Recorder(httpx.Response(status, json={"error": error}))


# --------------------------------------------------------------- get_listing


def _read(**changes: Any) -> Listing:
    """The listing read back from the recorded answer with ``changes`` made to it."""
    listing = _client(Recorder({**LISTING_PAYLOAD, **changes})).get_listing(LISTING_ID)
    assert listing is not None
    return listing


def test_a_listing_is_read_from_the_unscoped_path() -> None:
    """The shop-scoped path 404s on GET -- only the unscoped single-listing
    read works (docs/research/printify-etsy-integration.md)."""
    seen = Recorder(LISTING_PAYLOAD)

    listing = _client(seen).get_listing(LISTING_ID)

    assert (seen.path, dict(seen.params)) == (f"/v3/application/listings/{LISTING_ID}", {})
    assert listing is not None
    assert listing.title == "OUR COPY - written by the tool, must survive republish"
    assert (listing.who_made, listing.when_made) == ("someone_else", "made_to_order")
    assert listing.is_supply is False
    assert [p.partner_name for p in listing.production_partners] == ["The Print Provider"]
    assert (listing.images, listing.videos) == ((), ())


def test_a_listings_escaped_copy_is_decoded_once() -> None:
    """Measured on a live listing: Etsy answers ``Don&#39;t`` for the
    ``Don't`` this tool wrote. Left in, every apostrophe reads as drift against
    the last apply. A seller's literal ``&amp;`` arrives as ``&amp;amp;``, so
    decoding twice would corrupt it."""
    listing = _read(
        title="NaN Don&#39;t Count On It",
        description="NaN&#39;s reputation. R&amp;amp;D approved.",
        tags=["don&#39;t count"],
    )

    assert listing.title == "NaN Don't Count On It"
    assert listing.description == "NaN's reputation. R&amp;D approved."
    assert listing.tags == ("don't count",)


def test_images_and_videos_are_null_not_omitted_when_not_requested() -> None:
    """Measured: the real API sends ``"images": null``, not an absent key, on
    a call without ``includes=Images``. A missing key falls back to the
    field's own default tuple; an explicit ``null`` does not, and every
    `etsy_listing` re-plan of an already-published listing calls `get_listing`
    this way -- so this shape broke every second run against a real listing
    until the model was taught to fold it."""
    listing = _read(images=None, videos=None)

    assert (listing.images, listing.videos) == ((), ())


def test_a_missing_listing_is_none_not_an_error() -> None:
    assert _client(_refusing(404, "Listing not found.")).get_listing(LISTING_ID) is None


# ------------------------------------------------------------ listing_states


def test_states_are_read_in_one_batch_request() -> None:
    """The listings UI asks about every listing at once. One request with a
    comma-separated `listing_ids`, not one per id -- which is the only reason
    the status badge can be resolved on every page load. An id Etsy does not
    answer for is absent: "we could not find out" and "it is still a draft" are
    different facts, and only the caller knows how to resolve them."""
    seen = Recorder(
        _results(
            {**LISTING_PAYLOAD, "listing_id": 111, "state": "active"},
            {**LISTING_PAYLOAD, "listing_id": 222, "state": "draft"},
        )
    )

    states = _client(seen).listing_states([111, 222, 999])

    assert seen.sent == [("GET", "/v3/application/listings/batch")]
    assert seen.params.get("listing_ids") == "111,222,999"
    assert states == {111: "active", 222: "draft"}


@pytest.mark.parametrize(("ids", "chunks"), [(150, [100, 50]), (0, [])])
def test_ids_are_asked_for_in_chunks_of_the_batch_limit(ids: int, chunks: list[int]) -> None:
    """Etsy caps `getListingsByListingIds` at 100. Chunking is the client's
    job -- a workspace with 150 listings is not a different question from one
    with five -- and no ids never reach the network."""
    seen = Recorder(_results())

    assert _client(seen).listing_states(list(range(1, ids + 1))) == {}

    sent = [request.url.params["listing_ids"].split(",") for request in seen.requests]
    assert [len(chunk) for chunk in sent] == chunks


# ----------------------------------------------------- the shop-scoped reads

LINK = {"property_id": 513, "value_id": 50135267836, "image_id": 8503331196}
VARIATION_IMAGES = f"{SHOP}/listings/{LISTING_ID}/variation-images"


def _links(client: EtsyListingClient) -> list[tuple[str | None, int]]:
    links = client.get_listing_variation_images(SHOP_ID, LISTING_ID)
    return [(link.value, link.image_id) for link in links]


@pytest.mark.parametrize(
    ("read", "reply", "path", "answer"),
    [
        # The read carries the value string alongside each id, so `value_id -> value -> slug`
        # comes free with it. It is shop-scoped, unlike every other listing read: the version
        # that left `shop_id` out 404'd for every listing while looking like "no links yet".
        (
            _links,
            _results({**LINK, "value": "Black"}),
            VARIATION_IMAGES,
            [("Black", 8503331196)],
        ),
        # Measured: a listing that never had links answers `200` with `count: 0`.
        (_links, _results(), VARIATION_IMAGES, []),
        (
            lambda client: [p.title for p in client.shipping_profiles(SHOP_ID)],
            _results(
                {
                    "shipping_profile_id": 314944410819,
                    "title": "Standard: Monster Digital, T-Shirt",
                    "origin_country_iso": "US",
                }
            ),
            f"{SHOP}/shipping-profiles",
            ["Standard: Monster Digital, T-Shirt"],
        ),
        (
            lambda client: [p.partner_name for p in client.production_partners(SHOP_ID)],
            _results(*LISTING_PAYLOAD["production_partners"]),
            f"{SHOP}/production-partners",
            ["The Print Provider"],
        ),
        # Unscoped, and duplicated from `EtsyShopClient` on purpose: the run context that
        # resolves a listing carries only `EtsyListingClient` (decision 2).
        (
            lambda client: [s.title for s in client.shop_sections(SHOP_ID)],
            _results({"shop_section_id": 44, "title": "Retro Tees"}),
            f"{SHOP}/sections",
            ["Retro Tees"],
        ),
        (
            lambda client: [p.describe() for p in client.return_policies(SHOP_ID)],
            _results(
                {
                    "return_policy_id": 1513785862328,
                    "accepts_returns": True,
                    "accepts_exchanges": True,
                    "return_deadline": 30,
                }
            ),
            f"{SHOP}/policies/return",
            ["returns and exchanges within 30 days"],
        ),
    ],
    ids=["variation images", "no variation images", "shipping", "partners", "sections", "returns"],
)
def test_a_shop_scoped_read(
    read: Callable[[EtsyListingClient], list], reply: dict, path: str, answer: list
) -> None:
    seen = Recorder(reply)

    assert read(_client(seen)) == answer
    assert seen.sent == [("GET", path)]


def test_a_missing_listing_raises_rather_than_reading_as_no_links() -> None:
    """With the path correct, a `404` is the listing being gone, and flattening
    it to `[]` would report a deleted listing as one whose swatches simply are
    not set."""
    with pytest.raises(EtsyApiError):
        _links(_client(_refusing(404, "Listing not found.")))


def test_inventory_reads_the_colour_property_and_its_values() -> None:
    def value(property_id: int, name: str, value_id: int, said: str) -> dict[str, Any]:
        return {
            "property_id": property_id,
            "property_name": name,
            "value_ids": [value_id],
            "values": [said],
        }

    product = {
        "product_id": 1,
        "sku": "auto-1",
        "property_values": [
            value(513, "Comfort Colors® Colors", 50135267836, "Black"),
            value(514, "Clothing sizes", 100, "S"),
        ],
        "offerings": [{"offering_id": 1, "quantity": 999, "is_enabled": True}],
    }

    inventory = _client(Recorder({"products": [product]})).get_listing_inventory(LISTING_ID)

    colour = next(p for p in inventory.products[0].property_values if p.property_id == 513)
    assert (colour.value_ids, colour.values) == ((50135267836,), ("Black",))


# -------------------------------------------------------------------- writes


def test_a_shop_section_is_created_with_etsys_form_body() -> None:
    seen = Recorder({"shop_section_id": 44, "title": "Trail Gear"})

    section = _client(seen).create_shop_section(SHOP_ID, "Trail Gear")

    assert seen.sent == [("POST", f"{SHOP}/sections")]
    assert seen.content_type.startswith("application/x-www-form-urlencoded")
    assert seen.last.content == b"title=Trail+Gear"
    assert (section.shop_section_id, section.title) == (44, "Trail Gear")


@pytest.mark.parametrize(
    ("patch", "sent"),
    [
        ({"title": "New title"}, {"title": "New title"}),
        # The sharp edge, measured: repeated `image_ids` keys answer `200` and destroy
        # every image but one. Comma-separated is the only safe encoding.
        ({"image_ids": [111, 222, 333]}, {"image_ids": "111,222,333"}),
    ],
)
def test_update_patches_the_shop_scoped_path_with_only_what_changed(
    patch: dict[str, Any], sent: dict[str, Any]
) -> None:
    seen = Recorder(LISTING_PAYLOAD)

    listing = _client(seen).update_listing(SHOP_ID, LISTING_ID, patch)

    assert seen.sent == [("PATCH", f"{SHOP}/listings/{LISTING_ID}")]
    assert seen.body == sent
    assert listing.listing_id == LISTING_ID


@pytest.mark.parametrize("links", [[LINK], []])
def test_update_variation_images_posts_the_triples_or_clears_them(links: list[dict]) -> None:
    """Measured: an empty array is a `200` that clears every link, not a
    no-op. Turning the feature off is a write."""
    seen = Recorder(_results())

    _client(seen).update_variation_images(
        SHOP_ID, LISTING_ID, [VariationImageLink(**link) for link in links]
    )

    assert seen.sent == [("POST", VARIATION_IMAGES)]
    assert seen.body == {"variation_images": links}


@pytest.mark.parametrize(
    ("changes", "form"),
    [
        ({"alt_text": "Black, flat lay"}, {"rank": "1", "alt_text": "Black, flat lay"}),
        # Measured: `overwrite: true` at rank 1 against three existing images leaves the
        # count and the other ranks untouched, minting a new id at rank 1.
        (
            {"overwrite": True, "listing_image_id": 8503331196},
            {
                "rank": "1",
                "alt_text": "",
                "overwrite": "true",
                "listing_image_id": "8503331196",
            },
        ),
    ],
    ids=["a new image", "in place of another"],
)
def test_an_image_upload_is_multipart_with_its_rank_and_alt_text(
    changes: dict[str, Any], form: dict[str, str]
) -> None:
    seen = Recorder(httpx.Response(201, json={"listing_image_id": 8503578806, "rank": 1}))
    upload = ImageUpload(file_name="flat-lay-black.png", contents=b"\x89PNG", rank=1, **changes)

    image = _client(seen).upload_listing_image(SHOP_ID, LISTING_ID, upload)

    assert seen.sent == [("POST", f"{SHOP}/listings/{LISTING_ID}/images")]
    assert seen.content_type.startswith("multipart/form-data")
    assert seen.body == form
    assert seen.files["image"][0::2] == ("flat-lay-black.png", b"\x89PNG")
    assert image.listing_image_id == 8503578806


# ------------------------------------------------------------------ videos
#
# `etsy-video.json` and every error text below are transcribed from the video recon of
# 2026-09-25 (features/etsy-listing-20260910/spec.md decision 9), against `duke-java-developer`'s
# draft and the throwaway "ZZ video probe" draft.

VIDEO_PAYLOAD = recorded("etsy-video")
VIDEO_CREATED = httpx.Response(201, json=VIDEO_PAYLOAD)
VIDEOS = f"{SHOP}/listings/{LISTING_ID}/videos"

IMAGE_URL = "https://i.etsystatic.com/12345678/r/il/abcdef/1/il_570xN.8503331196.jpg"

MAX_VIDEOS = "The listing already has the maximum number of videos allowed."


def test_images_and_videos_are_composed_into_one_includes_param() -> None:
    """Two `includes` keys would leave Etsy to pick one; the client joins
    them into the single comma-separated value the recon read with."""
    image = {"listing_image_id": 8503331196, "rank": 1, "url_570xN": IMAGE_URL}
    images = [image, {"listing_image_id": 8503331086, "rank": 2, "alt_text": ""}]
    videos = [VIDEO_PAYLOAD, {**VIDEO_PAYLOAD, "video_id": 1, "video_state": "inactive"}]
    seen = Recorder({**LISTING_PAYLOAD, "images": images, "videos": videos})

    listing = _client(seen).get_listing(LISTING_ID, include_images=True, include_videos=True)

    assert seen.params.get_list("includes") == ["Images,Videos"]
    assert listing is not None
    # ADR-0038: the deploy review's "On Etsy now" column reads the URL for a draft.
    assert [(i.listing_image_id, i.rank, i.url_570xN) for i in listing.images] == [
        (8503331196, 1, IMAGE_URL),
        (8503331086, 2, None),
    ]
    assert [(v.video_id, v.video_state) for v in listing.videos] == [
        (844256454, "active"),
        (1, "inactive"),
    ], "an inactive video stays in the list, and so in the model (decision 9)"
    video = listing.videos[0]
    assert (video.width, video.height) == (1440, 1440)
    assert video.thumbnail_url == VIDEO_PAYLOAD["thumbnail_url"]
    assert video.video_url == VIDEO_PAYLOAD["video_url"]


@pytest.mark.parametrize("kind", ["images", "videos"])
def test_one_kind_of_media_is_asked_for_alone(kind: str) -> None:
    seen = Recorder(LISTING_PAYLOAD)

    _client(seen).get_listing(LISTING_ID, **{f"include_{kind}": True})

    assert seen.params.get_list("includes") == [kind.title()]


def test_a_video_upload_is_multipart_with_the_multi_video_flag() -> None:
    """Without `is_multi_video=true` Etsy's legacy mode makes every other
    video on the listing `inactive` (measured) -- so no upload may omit it."""
    seen = Recorder(VIDEO_CREATED)

    video = _client(seen).upload_listing_video(
        SHOP_ID, LISTING_ID, file_name="size-guide.mp4", contents=b"\x00\x00\x00\x18ftypmp42"
    )

    assert (seen.method, seen.path) == ("POST", VIDEOS)
    assert seen.params.get_list("is_multi_video") == ["true"]
    assert seen.body == {"name": "size-guide.mp4"}
    assert seen.files == {"video": ("size-guide.mp4", "video/mp4", b"\x00\x00\x00\x18ftypmp42")}
    assert (video.video_id, video.video_state) == (844256454, "active")


def test_a_mov_upload_is_sent_as_quicktime() -> None:
    seen = Recorder(VIDEO_CREATED)

    _client(seen).upload_listing_video(
        SHOP_ID, LISTING_ID, file_name="Close Up.MOV", contents=b"moov"
    )

    assert seen.files["video"][1] == "video/quicktime"


def test_a_file_that_is_neither_mp4_nor_mov_is_refused_before_sending() -> None:
    """ADR-0045 allows only the two a browser previews; anything else reaching
    the client is a caller's bug, and sending it would spend an association."""
    seen = Recorder(VIDEO_CREATED)

    with pytest.raises(ValueError, match="webm"):
        _client(seen).upload_listing_video(
            SHOP_ID, LISTING_ID, file_name="clip.webm", contents=b"x"
        )
    assert seen.calls == 0


def test_a_video_is_re_attached_by_id_with_the_multi_video_flag_and_no_file() -> None:
    """Etsy keeps a deleted video's file, so moving one costs no bytes: the
    same POST with `video_id` instead of a file (decision 9)."""
    seen = Recorder(VIDEO_CREATED)

    video = _client(seen).attach_listing_video(SHOP_ID, LISTING_ID, 844256454)

    assert (seen.method, seen.path) == ("POST", VIDEOS)
    assert seen.params.get_list("is_multi_video") == ["true"]
    assert seen.content_type.startswith("application/x-www-form-urlencoded")
    assert seen.last.content == b"video_id=844256454"
    assert video.video_state == "active"


def test_a_video_is_deleted_from_the_shop_scoped_path() -> None:
    seen = Recorder(httpx.Response(204))

    _client(seen).delete_listing_video(SHOP_ID, LISTING_ID, 844256464)

    assert seen.sent == [("DELETE", f"{VIDEOS}/844256464")]


def _upload(client: EtsyListingClient) -> None:
    client.upload_listing_video(SHOP_ID, LISTING_ID, file_name="a.mp4", contents=b"x")


def _attach(client: EtsyListingClient) -> None:
    client.attach_listing_video(SHOP_ID, LISTING_ID, 844256454)


@pytest.mark.parametrize("send", [_upload, _attach], ids=["upload", "attach"])
def test_the_daily_budget_400_is_reworded_into_what_it_is(send) -> None:
    """Measured on a listing holding **no** videos: the eleventh association
    within 24 h, upload or re-attach alike, answers `400` with the same text
    a full listing gets. Shown verbatim it would send the seller looking for
    videos that are not there."""
    seen = _refusing(400, MAX_VIDEOS)

    with pytest.raises(VideoBudgetExhaustedError) as caught:
        send(_client(seen))

    assert isinstance(caught.value, UserFacingError), "one listing reported, not a batch ended"
    assert isinstance(caught.value, EtsyApiError)
    assert caught.value.status_code == 400
    for words in ("10", "24 hours", "per listing"):
        assert words in str(caught.value)
    assert seen.calls == 1


@pytest.mark.parametrize("send", [_upload, _attach], ids=["upload", "attach"])
def test_a_full_listing_409_is_its_own_error(send) -> None:
    """Measured: a third upload with `is_multi_video=true` against two active
    videos answers `409`, after the bytes had been sent."""
    with pytest.raises(VideoSlotsFullError) as caught:
        send(_client(_refusing(409, MAX_VIDEOS)))

    assert not isinstance(caught.value, VideoBudgetExhaustedError)
    assert caught.value.status_code == 409
    assert "2" in str(caught.value)


def test_any_other_400_stays_etsys_own_words() -> None:
    with pytest.raises(EtsyApiError) as caught:
        _attach(_client(_refusing(400, "Invalid video_id.")))

    assert not isinstance(caught.value, (VideoBudgetExhaustedError, VideoSlotsFullError))
    assert caught.value.error == "Invalid video_id."


def test_a_non_video_upload_500_is_sent_once_and_not_retried() -> None:
    """A PNG renamed `.mp4` is a bare `500 Server Error` (measured). A 5xx on
    a POST may have landed, so the 429-only retry rule holds here too: a
    resend would be a second association spent."""
    seen = _refusing(500, "Server Error")

    with pytest.raises(EtsyApiError) as caught:
        _upload(_client(seen))

    assert caught.value.status_code == 500
    assert seen.calls == 1


def test_an_upload_refused_with_429_is_retried() -> None:
    seen = Recorder(httpx.Response(429, json={"error": "Too many requests"}), VIDEO_CREATED)

    _upload(_client(seen))

    assert seen.calls == 2
