"""A pin as Pinterest's Create Pin takes it (technical design, *Making a pin*)."""

from __future__ import annotations

import base64
from typing import Final

from etsy_listings.core.clients.pinterest import AiDisclosure, ImageBase64, NewPin
from etsy_listings.core.pinterest.model import Pattern, Pin

ALT_TEXT_MAX: Final = 500
_WORDS: Final[dict[Pattern, str]] = {
    "model": "Model shot",
    "flatlay": "Flat lay",
    "mockup": "Plain mockup",
    "artwork": "Artwork",
    "video": "Slideshow",
}


def new_pin(pin: Pin, *, board_id: str, etsy_title: str, jpeg: bytes) -> NewPin:
    return NewPin(
        board_id=board_id,
        title=pin.title,
        description=pin.description,
        link=pin.link or "",
        alt_text=f"{_WORDS[pin.pattern]} of the {etsy_title}"[:ALT_TEXT_MAX],
        media_source=ImageBase64(data=base64.b64encode(jpeg).decode("ascii")),
        ai_disclosures=ai_disclosures(pin),
    )


def ai_disclosures(pin: Pin) -> tuple[AiDisclosure, ...]:
    """Every design is made with AI; so is the person a pin shows (D7, ADR-0082)."""
    if pin.shows_model or pin.pattern == "model":
        return ("AI_MODIFIED", "SYNTHETIC_PERFORMER")
    return ("AI_MODIFIED",)
