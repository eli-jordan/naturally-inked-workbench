"""``core/config/pinterest.py``: ``pinterest.yaml``'s models and their defaults (technical
design, *Configuration: pinterest.yaml*; spec, *Pins per week and posting time*, *Which
listings get pinned*, *What a pin looks like*)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from etsy_listings.core.config.pinterest import PinterestSettings


def test_an_empty_document_takes_the_specs_defaults() -> None:
    settings = PinterestSettings.model_validate({})

    schedule = settings.schedule
    assert (schedule.pins_per_week, schedule.post_at, schedule.prepare) == (7, "20:00", "sat-09:00")
    assert len(schedule.days) == 7
    shares = settings.balance.shares
    assert (settings.balance.auto, shares.seasonal, shares.new, shares.best) == (True, 60, 20, 20)
    assert (settings.mix.scenes_per_week, settings.mix.videos_per_week) == (2, 1)
    assert settings.scenes.monthly_budget == 15
    assert settings.agent.timeout_minutes == 60


def test_the_common_occasions_are_seeded_with_new_year_s_eve_first() -> None:
    names = [occasion.name for occasion in PinterestSettings().occasions]

    assert names[0] == "New Year's Eve"
    assert set(names) >= {
        "Valentine's Day",
        "Black History Month",
        "St Patrick's Day",
        "Easter",
        "Mother's Day",
        "Pride",
        "Father's Day",
        "Halloween",
        "Thanksgiving",
        "Black Friday",
        "Christmas",
        "Teacher Appreciation Day",
        "Back to School",
        "Wedding and Bachelorette Season",
    }
    assert len(names) == len(set(names))


def test_occasions_written_empty_means_none() -> None:
    assert PinterestSettings.model_validate({"occasions": None}).occasions == ()


def _on(month: int, day: int) -> dict[str, Any]:
    rule = {"kind": "fixed", "month": month, "day": day}
    return {"id": "pi-day", "name": "Pi Day", "rule": rule, "lead_days": 7}


@pytest.mark.parametrize(
    ("document", "why"),
    [
        ({"balance": {"shares": {"seasonal": 50, "new": 20, "best": 20}}}, "total 90%"),
        ({"occasions": [_on(3, 14), _on(3, 14)]}, "unique: pi-day"),
        ({"occasions": [_on(2, 30)]}, "February has no day 30"),
        # Two slots at one time would post two pins at once (technical design, *Words*).
        (
            {"schedule": {"post_at": "12:00", "second_pin_at": "12:00"}},
            "second pin needs its own time",
        ),
    ],
)
def test_settings_that_don_t_fit_together_are_refused(document: dict[str, Any], why: str) -> None:
    with pytest.raises(ValidationError, match=why):
        PinterestSettings.model_validate(document)


@pytest.mark.parametrize("document", [{}, {"api": None}, {"api": {"sandbox_shadow": None}}])
def test_shadow_posting_is_off_until_it_has_a_start(document: dict[str, Any]) -> None:
    shadow = PinterestSettings.model_validate(document).api.sandbox_shadow

    assert (shadow.start, shadow.days, shadow.last_day) == (None, 14, None)
    assert not shadow.covers(date(2027, 1, 4))


def test_shadow_posting_runs_its_days_from_the_start() -> None:
    document = {"api": {"sandbox_shadow": {"start": "2027-01-04"}}}
    shadow = PinterestSettings.model_validate(document).api.sandbox_shadow

    assert shadow.last_day == date(2027, 1, 17)
    days = [date(2027, 1, 3), date(2027, 1, 4), date(2027, 1, 17), date(2027, 1, 18)]
    assert [shadow.covers(day) for day in days] == [False, True, True, False]


def test_a_file_saved_with_the_account_s_time_zone_still_reads() -> None:
    posting = {"account_time_zone": "America/New_York", "pages_repo": "someone/pins"}

    read = PinterestSettings.model_validate({"posting": posting})

    assert read.posting.pages_repo == "someone/pins"
    assert "account_time_zone" not in read.model_dump()["posting"]
