"""``core/pinterest/model.py``: a week saved by an earlier version still loads."""

from __future__ import annotations

import json

from etsy_listings.core.pinterest.model import PinWeek

AT = "2026-12-28T09:00:00Z"


def _loaded(**given: object) -> PinWeek:
    week = {"id": "2026-12-21", "status": "running", "created_at": AT, **given}
    return PinWeek.model_validate_json(json.dumps(week))


def test_a_week_saved_while_the_agent_checked_uploads_still_loads() -> None:
    assert _loaded(turn={"kind": "verify", "sent_at": AT}).turn is None


def test_a_week_whose_read_back_was_an_agent_s_turn_still_loads() -> None:
    failed = {"on": "2026-12-21", "sent_at": AT, "done_at": None, "error": "Chrome is signed out"}

    week = _loaded(readback=failed)

    assert week.readback is not None
    assert week.readback.done_at is None
