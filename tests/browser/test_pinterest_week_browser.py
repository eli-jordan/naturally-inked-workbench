"""The Pinterest page's desktop week on the simulator's seeded week (plan, PR 6; P5): the list,
a drag that swaps two pins, and the panel's Details tab, against the real server and renders."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.support.pinterest import seeded_simulator_options

pytestmark = pytest.mark.browser


@pytest.fixture
def app_options(workspace_root: Path, tmp_path: Path) -> dict[str, Any]:
    return seeded_simulator_options(workspace_root, tmp_path)


def _week(page, url: str) -> dict[str, Any]:
    """Next week, the one to review."""
    week: dict[str, Any] = page.request.get(f"{url}/api/pinterest/weeks").json()[-1]
    return week


def _slot_pins(page, url: str) -> list[str | None]:
    slots = _week(page, url)["slots"]
    return [None if slot["pin"] is None else slot["pin"]["id"] for slot in slots]


def _day(on: date) -> str:
    return f"{on:%b} {on.day}"


def test_the_week_lists_its_slots_swaps_two_by_drag_and_shows_a_pin_s_details(
    page, calibrator_server: str, expect
) -> None:
    page.goto(f"{calibrator_server}/pinterest")

    next_week = page.get_by_role("list", name="Next week's pins")
    expect(next_week.locator(".pad-row")).to_have_count(7)
    # The seeded week is always next week, so its dates move on with the calendar.
    start = date.fromisoformat(_week(page, calibrator_server)["id"])
    monday, tuesday, sunday = (_day(start + timedelta(days=n)) for n in (0, 1, 6))
    expect(
        page.get_by_text(f"{monday} – {sunday} · Every day, 8 pm ET · 0 of 7 approved")
    ).to_be_visible()
    first, second, *rest = _slot_pins(page, calibrator_server)

    monday_pin = next_week.get_by_role("button", name=f"Monday {monday}:")
    with page.expect_response(lambda r: r.url.endswith("/move")) as moved:
        monday_pin.drag_to(next_week.get_by_role("button", name=f"Tuesday {tuesday}:"))

    assert moved.value.ok
    assert _slot_pins(page, calibrator_server) == [second, first, *rest]

    next_week.get_by_role("button", name=f"Tuesday {tuesday}:").click()
    panel = page.get_by_role("complementary")
    expect(panel.get_by_text(f"To review · Tue {tuesday}")).to_be_visible()
    panel.get_by_role("tab", name="Details").click()
    expect(panel.get_by_text("Why this pin")).to_be_visible()
    panel.get_by_role("radio").first.focus()
    expect(panel.locator(".pp-variant").first).to_have_css("outline-style", "solid")
    expect(panel.get_by_role("button", name="Change image")).to_be_visible()
    expect(panel.get_by_role("combobox", name="Board")).to_be_visible()
    expect(panel.get_by_text(f"Tue {tuesday}, 8:00 pm ET")).to_be_visible()
    chosen = panel.get_by_role("button", name=f"Tue {tuesday}")
    expect(chosen).to_have_attribute("aria-pressed", "true")
