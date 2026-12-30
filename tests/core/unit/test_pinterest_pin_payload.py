"""``core/pinterest/pin_payload.py``: a pin as Create Pin takes it (D7, ADR-0082; technical
design, *Making a pin*, *AI disclosures*)."""

from __future__ import annotations

import base64
from typing import Any

import pytest

from etsy_listings.core.pinterest.model import Pattern
from etsy_listings.core.pinterest.pin_payload import new_pin

from tests.support.pinterest import make_pin

LINK = "https://naturallyinkedstudio.etsy.com/listing/4630158848"
JPEG = b"\xff\xd8 a made-up picture"
MODIFIED, PERFORMER = "AI_MODIFIED", "SYNTHETIC_PERFORMER"


def _sent(title: str = "Vintage Cat Mom T-Shirt", **pin: Any) -> dict[str, Any]:
    made = make_pin(link=LINK, **pin)
    return new_pin(made, board_id="sb-1", etsy_title=title, jpeg=JPEG).model_dump()


def test_the_body_is_the_pin_s_words_link_and_picture() -> None:
    assert _sent() == {
        "board_id": "sb-1",
        "title": "Hiking Shirt 1",
        "description": "A retro hiking shirt.",
        "link": LINK,
        "alt_text": "Plain mockup of the Vintage Cat Mom T-Shirt",
        "media_source": {
            "source_type": "image_base64",
            "content_type": "image/jpeg",
            "data": base64.b64encode(JPEG).decode(),
        },
        "ai_disclosures": {"values": [MODIFIED]},
    }


@pytest.mark.parametrize(
    ("pattern", "shows_model", "words", "labels"),
    [
        ("mockup", False, "Plain mockup", [MODIFIED]),
        ("artwork", False, "Artwork", [MODIFIED]),
        ("flatlay", False, "Flat lay", [MODIFIED]),
        # One saved before pins had ``shows_model`` shows a model all the same.
        ("model", False, "Model shot", [MODIFIED, PERFORMER]),
        ("model", True, "Model shot", [MODIFIED, PERFORMER]),
        ("video", False, "Slideshow", [MODIFIED]),
        ("video", True, "Slideshow", [MODIFIED, PERFORMER]),
    ],
)
def test_each_pattern_has_its_words_and_ai_labels(
    pattern: Pattern, words: str, labels: list[str], *, shows_model: bool
) -> None:
    body = _sent(pattern=pattern, shows_model=shows_model)

    assert body["alt_text"] == f"{words} of the Vintage Cat Mom T-Shirt"
    assert body["ai_disclosures"] == {"values": labels}


def test_the_alt_text_is_cut_to_what_pinterest_takes() -> None:
    alt = _sent(title="Cat " * 200)["alt_text"]

    assert len(alt) == 500
    assert alt.startswith("Plain mockup of the Cat Cat")
