"""Contract layer for the product and upload calls: payload shape and the
projection that keeps a comparison honest.

`printify-product.json` is transcribed from a real response recorded on 2026-09-08
(docs/research/api-findings.md), including the parts that make the naive
implementation wrong: the product comes back carrying the *whole* blueprint
matrix, the placed image gains nine fields we never sent (fourteen come back for
our five), and an unused placeholder arrives empty rather than absent.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from etsy_listings.core.clients.printify import PrintifyClient
from etsy_listings.core.clients.printify.models import (
    PlacedImage,
    Placeholder,
    PrintAreaSpec,
    Product,
    ProductSpec,
)
from etsy_listings.core.clients.printify.products import PRODUCTS_PAGE_SIZE
from etsy_listings.core.clients.printify.transport import PrintifyApiError

from tests.support.http import INSTANT, Recorder, recorded, transport

SHOP_ID = 28819281
PRODUCT_ID = "6a9ffdbfecfdc9324d023442"
UPLOAD_ID = "6a9ffd8a2c8e5a0d3f1b0c11"
PRODUCT = f"/v1/shops/{SHOP_ID}/products/{PRODUCT_ID}"
PRODUCT_PAYLOAD = recorded("printify-product")

NOT_FOUND = httpx.Response(404, json={"message": "Not Found"})


def _validation_failed(code: int, reason: str) -> httpx.Response:
    body = {"status": "error", "code": code, "message": "Validation failed."}
    return httpx.Response(400, json={**body, "errors": {"reason": reason, "code": code}})


WRONG_SHOP = _validation_failed(
    8104, f'Product "{PRODUCT_ID}" does not belongs to shop #{SHOP_ID}.'
)
"""Copied from a live response: the product another shop holds."""
OTHER_VALIDATION = _validation_failed(8251, "something else entirely")


SYNC_FLAGS = {
    "title": False,
    "description": False,
    "images": False,
    "variants": True,
    "tags": False,
    "keyFeatures": False,
    "shipping_template": False,
}


def _client(handler) -> PrintifyClient:
    return PrintifyClient(transport(handler, policy=INSTANT))


SPEC = ProductSpec(
    title="Take A Hike Tee",
    description="A retro sunset.",
    blueprint_id=706,
    print_provider_id=29,
    variants={73196: 29900, 73200: 29900},
    print_areas=(
        PrintAreaSpec(
            variant_ids=(73196, 73200),
            placeholders=(Placeholder(position="front", images=(PlacedImage(id=UPLOAD_ID),)),),
        ),
    ),
)


# ------------------------------------------------------------------- uploads


def test_an_upload_sends_base64_contents_and_returns_the_id_and_its_url() -> None:
    """A custom order's print area names ``preview_url``, so Printify fetches the file from
    its own storage (spike 3)."""
    preview = "https://images-api.printify.com/preview/6a9ffd8a2c8e5a0d3f1b0c11.png"
    seen = Recorder(
        {
            "id": UPLOAD_ID,
            "file_name": "print.png",
            "height": 5400,
            "width": 4500,
            "size": 1138575,
            "mime_type": "image/png",
            "preview_url": preview,
            "upload_time": "2026-12-03 09:00:00",
        }
    )

    upload = _client(seen).upload_image("print.png", b"\x89PNG-bytes")

    assert seen.sent == [("POST", "/v1/uploads/images.json")]
    assert seen.body["file_name"] == "print.png"
    assert base64.b64decode(seen.body["contents"]) == b"\x89PNG-bytes"
    assert (upload.id, upload.width, upload.height) == (UPLOAD_ID, 4500, 5400)
    assert upload.preview_url == preview


# ---------------------------------------------------------------- create/read


def test_a_product_is_created_hidden_with_only_its_own_variants_each_priced() -> None:
    """On create, `print_areas.variant_ids` covers the variants being created; on
    update it must cover every variant the product has. A variant entry is never
    partial: `{id, is_enabled}` alone is a 400 (docs/research/api-findings.md).
    `visible` is writable despite the reference marking it read-only, and a product
    that has not been reviewed has no business being visible."""
    seen = Recorder(PRODUCT_PAYLOAD)

    product = _client(seen).create_product(SHOP_ID, SPEC)

    assert seen.sent == [("POST", f"/v1/shops/{SHOP_ID}/products.json")]
    assert seen.body["print_areas"][0]["variant_ids"] == [73196, 73200]
    assert [(v["id"], v["price"]) for v in seen.body["variants"]] == [
        (73196, 29900),
        (73200, 29900),
    ]
    assert seen.body["visible"] is False
    assert product.id == PRODUCT_ID


@pytest.mark.parametrize(
    "response",
    [
        # Deleted in Printify's UI between runs, or by a retract that then failed because the
        # Etsy draft survived: "create one" and "already deleted", not "crash".
        pytest.param(NOT_FOUND, id="gone"),
        # Reconnecting a store gives the account a new shop id, and the lockfile still
        # names the product the old one held. Printify answers that with a `400`/8104
        # rather than a `404`, so catching only `404` turns an ordinary re-point into a
        # failed `plan` or a stuck retract.
        pytest.param(WRONG_SHOP, id="another-shop"),
    ],
)
def test_a_product_this_shop_does_not_have_reads_as_none_and_deletes_quietly(
    response: httpx.Response,
) -> None:
    client = _client(Recorder(response))
    assert client.get_product(SHOP_ID, PRODUCT_ID) is None
    client.delete_product(SHOP_ID, PRODUCT_ID)


def test_a_validation_error_that_is_not_the_wrong_shop_still_raises() -> None:
    """The 8104 branch is a named code, not "any 400" -- otherwise a genuine
    bad request reads as "no product" and silently becomes a create."""
    client = _client(Recorder(OTHER_VALIDATION))
    with pytest.raises(PrintifyApiError):
        client.get_product(SHOP_ID, PRODUCT_ID)
    with pytest.raises(PrintifyApiError):
        client.delete_product(SHOP_ID, PRODUCT_ID)


# ------------------------------------------------------------ the projection


def _product(**changes: Any) -> Product:
    product = _client(Recorder({**PRODUCT_PAYLOAD, **changes})).get_product(SHOP_ID, PRODUCT_ID)
    assert product is not None
    return product


def test_a_product_is_projected_to_what_we_set() -> None:
    """The product returns the whole blueprint matrix (238 variants for a product
    created with 6), fourteen fields for the five placed on an image, including an
    `imageId` distinct from the upload id, and an empty `back` nobody placed anything
    in. Comparing any of it is a permanent spurious diff."""
    product = _product()

    assert product.enabled_variants() == {73196: 29900, 73200: 29900}
    [front] = product.print_areas[0].placeholders
    assert front.position == "front"
    assert front.images[0].model_dump() == {
        "id": UPLOAD_ID,
        "x": 0.5,
        "y": 0.5,
        "scale": 1.0,
        "angle": 0,
    }
    assert product.visible is False, "kept as a tripwire"
    assert product.external is None, "absent rather than null before a publish"


# ----------------------------------------------------------------- the update


def _update(spec: ProductSpec, payload: dict = PRODUCT_PAYLOAD) -> dict:
    """``spec`` written over the product ``payload`` describes; the body the update sent."""
    seen = Recorder(payload)
    client = _client(seen)
    live = client.get_product(SHOP_ID, PRODUCT_ID)
    assert live is not None
    client.update_product(SHOP_ID, PRODUCT_ID, spec, live=live)
    assert [r.method for r in seen.requests] == ["GET", "PUT"]
    return seen.body


def test_an_update_covers_every_variant_the_print_areas_name_and_no_other() -> None:
    """The union across all print_areas must name all 238 or Printify answers 400 code
    8251 -- which is why an update has to read the product before it can write it.
    Measured on 2026-11-23: an older product's `variants` listed 399 while its print
    areas named 238. The other 161 were unavailable and disabled, and naming them got
    the same 400."""
    disabled = PRODUCT_PAYLOAD["variants"][2]
    discontinued = {**disabled, "id": 88888, "is_available": False}
    older = {**PRODUCT_PAYLOAD, "variants": [*PRODUCT_PAYLOAD["variants"], discontinued]}

    for payload in (PRODUCT_PAYLOAD, older):
        body = _update(SPEC, payload)
        assert set(body["print_areas"][0]["variant_ids"]) == {73196, 73200, 99999}


def test_coverage_widens_only_the_last_print_area_so_the_ink_split_survives() -> None:
    front = (Placeholder(position="front", images=(PlacedImage(id=UPLOAD_ID),)),)
    split = SPEC.model_copy(
        update={
            "print_areas": (
                PrintAreaSpec(variant_ids=(73196,), placeholders=front),
                PrintAreaSpec(variant_ids=(73200,), placeholders=front),
            )
        }
    )

    body = _update(split)

    assert [area["variant_ids"] for area in body["print_areas"]] == [[73196], [73200, 99999]]


def test_an_update_disables_what_the_spec_dropped() -> None:
    """Omission means "no opinion", not "off" -- a `PUT` carrying three of six
    enabled variants left all six enabled. A dropped colour would keep
    selling."""
    body = _update(SPEC.model_copy(update={"variants": {73196: 29900}}))

    by_id = {v["id"]: v for v in body["variants"]}
    assert by_id[73196]["is_enabled"] is True
    assert by_id[73200]["is_enabled"] is False, "explicitly retired, not merely omitted"
    assert "price" in by_id[73200], "a disabled variant still needs a price (400 otherwise)"


# --------------------------------------------------------- the duplicate walk


def _page(products: list[dict], *, page: int = 1, last: int = 1) -> dict:
    return {"current_page": page, "last_page": last, "per_page": 50, "data": products}


def _find(handler, *, description: str = "A retro sunset.") -> str | None:
    return _client(handler).find_product_by_copy(
        SHOP_ID, title="Take A Hike Tee", description=description
    )


@pytest.mark.parametrize(
    ("product", "description", "found"),
    [
        # ADR-0023. There is no natural key and no filter -- `title`, `search` and `sku`
        # are all accepted and ignored -- so the match is client-side.
        ({}, "A retro sunset.", PRODUCT_ID),
        ({"title": "Something Else"}, "A retro sunset.", None),
        # Title alone would collide across a shop selling the same design on two garments.
        ({}, "Different.", None),
        # `is_deleted` products stay in the list. Adopting one would bind the lockfile to
        # a product that cannot be updated.
        ({"is_deleted": True}, "A retro sunset.", None),
    ],
    ids=["a match", "another title", "another description", "deleted"],
)
def test_the_duplicate_walk_matches_on_copy(
    product: dict[str, Any], description: str, found: str | None
) -> None:
    seen = Recorder(_page([{**PRODUCT_PAYLOAD, **product}]))

    assert _find(seen, description=description) == found
    assert seen.calls == 1, "it stops at the last page"


def test_the_walk_pages_a_server_that_honours_page_and_limit() -> None:
    """A controlled two-page shop: the server slices one list of distinct
    products by the ``page`` and ``limit`` it is sent, as Printify does, and
    the match is the only product on page two. The walk has to send both
    parameters and read two different pages -- re-reading page one, or
    letting the server's own page size decide, sees different products.
    """
    others = [
        {**PRODUCT_PAYLOAD, "id": f"other-{n}", "title": f"Other {n}"}
        for n in range(PRODUCTS_PAGE_SIZE)
    ]
    shop = [*others, PRODUCT_PAYLOAD]
    served: list[tuple[int, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", 1))
        limit = int(request.url.params.get("limit", 10))  # Printify's own default
        data = shop[(page - 1) * limit : page * limit]
        served.append((page, [product["id"] for product in data]))
        last = -(-len(shop) // limit)
        return httpx.Response(200, json=_page(data, page=page, last=last))

    assert _find(handler) == PRODUCT_ID
    assert served == [
        (1, [product["id"] for product in others]),
        (2, [PRODUCT_ID]),
    ]


@pytest.mark.parametrize(
    ("call", "sent", "body"),
    [
        (
            lambda client: client.delete_product(SHOP_ID, PRODUCT_ID),
            ("DELETE", f"{PRODUCT}.json"),
            None,
        ),
        (
            lambda client: client.set_visible(SHOP_ID, PRODUCT_ID, visible=True),
            ("PUT", f"{PRODUCT}.json"),
            {"visible": True},
        ),
        (
            lambda client: client.publish(SHOP_ID, PRODUCT_ID, SYNC_FLAGS),
            ("POST", f"{PRODUCT}/publish.json"),
            SYNC_FLAGS,
        ),
        (
            lambda client: client.publishing_failed(SHOP_ID, PRODUCT_ID, reason="timed out"),
            ("POST", f"{PRODUCT}/publishing_failed.json"),
            {"reason": "timed out"},
        ),
    ],
    ids=["delete", "set visible", "publish", "clear a stuck lock"],
)
def test_a_product_write_sends_only_what_it_changes(
    call: Callable[[PrintifyClient], object], sent: tuple[str, str], body: dict | None
) -> None:
    seen = Recorder(PRODUCT_PAYLOAD)

    call(_client(seen))

    assert seen.sent == [sent]
    assert (seen.body if seen.last.content else None) == body


# --------------------------------------------------------------------- publish


def test_the_external_block_decodes_once_a_publish_lands() -> None:
    external = {
        "id": "4572537111",
        "handle": "https://www.etsy.com/listing/4572537111/probe",
        "shipping_template_id": "314944410819",
        "type": 4,
    }

    decoded = _product(external=external).external

    assert decoded is not None
    assert (decoded.id, decoded.handle) == (external["id"], external["handle"])
