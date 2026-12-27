"""``core/pinterest/model.py``: a pin's status moves only along the technical design's status
diagram (*Data model*), through one function that refuses every other move."""

from __future__ import annotations

import pytest

from etsy_listings.core.pinterest.model import IllegalPinMoveError, PinStatus, moved

from tests.support.pinterest import make_pin

ALLOWED: list[tuple[PinStatus, PinStatus]] = [
    ("pending", "approved"),
    ("pending", "skipped"),
    ("skipped", "pending"),
    ("approved", "pending"),
    ("approved", "uploading"),
    ("uploading", "scheduled"),
    ("uploading", "approved"),
    ("scheduled", "posted"),
    ("pending", "dropped"),
    ("approved", "dropped"),
    ("pending", "removed"),
    ("approved", "removed"),
]


@pytest.mark.parametrize(("start", "end"), ALLOWED)
def test_every_move_in_the_status_diagram_is_allowed(start: PinStatus, end: PinStatus) -> None:
    pin = make_pin(status=start)

    after = moved(pin, end)

    assert after.status == end
    assert after.model_copy(update={"status": start}) == pin


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("posted", "pending"),
        ("scheduled", "removed"),
        ("skipped", "approved"),
        ("pending", "pending"),
    ],
)
def test_a_move_off_the_diagram_is_refused(start: PinStatus, end: PinStatus) -> None:
    with pytest.raises(IllegalPinMoveError, match=f"from {start} to {end}"):
        moved(make_pin(status=start), end)
