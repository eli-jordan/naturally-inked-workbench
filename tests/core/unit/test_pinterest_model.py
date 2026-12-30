"""``core/pinterest/model.py``: a pin's status moves only along the technical design's status
diagram (*Data model*), through one function that refuses every other move."""

from __future__ import annotations

import json

import pytest

from etsy_listings.core.pinterest.model import (
    IllegalPinMoveError,
    PinStatus,
    PinWeek,
    moved,
)

from tests.support.pinterest import make_pin

ALLOWED: list[tuple[PinStatus, PinStatus]] = [
    ("pending", "approved"),
    ("pending", "skipped"),
    ("skipped", "pending"),
    ("approved", "pending"),
    ("approved", "uploading"),
    ("approved", "scheduled"),
    ("approved", "posted"),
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


AT = "2026-12-28T09:00:00Z"


def _loaded(**given: object) -> PinWeek:
    week = {"id": "2026-12-21", "status": "running", "created_at": AT, **given}
    return PinWeek.model_validate_json(json.dumps(week))


def test_a_week_saved_while_the_agent_checked_uploads_still_loads() -> None:
    upload = {"csv": "upload-1.csv", "sent_at": AT, "pin_ids": ["2026-12-21-1"], "uploaded_at": AT}
    gone = {"verify_due": AT, "checks": 2, "verified_at": None}

    week = _loaded(uploads=[upload | gone], turn={"kind": "verify", "sent_at": AT})

    [held] = week.uploads
    assert held.model_dump(mode="json", exclude_none=True) == upload
    assert week.turn is None


def test_a_week_whose_read_back_was_an_agent_s_turn_still_loads() -> None:
    failed = {"on": "2026-12-21", "sent_at": AT, "done_at": None, "error": "Chrome is signed out"}

    week = _loaded(readback=failed)

    assert week.readback is not None
    assert week.readback.done_at is None
