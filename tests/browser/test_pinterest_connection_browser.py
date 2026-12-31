"""The Pinterest connection banner and Settings section on the simulator (plan, PR 2, P2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.support.pinterest import seeded_simulator_options

pytestmark = pytest.mark.browser


@pytest.fixture
def app_options(workspace_root: Path, tmp_path: Path) -> dict[str, Any]:
    return seeded_simulator_options(workspace_root, tmp_path)


def test_needs_auth_banner_shows_on_pins_and_pin_stats_and_clears_when_connected(
    page, calibrator_server: str, expect
) -> None:
    response = page.request.post(
        f"{calibrator_server}/api/simulator/pinterest/auth",
        data={"state": "needs_auth", "environment": "production", "reason": "Expired"},
    )
    assert response.ok, response.text()

    page.goto(f"{calibrator_server}/pinterest")
    banner = page.get_by_role("alert")
    expect(banner).to_contain_text("Pinterest needs you:")
    expect(banner).to_contain_text("naturally-inked-workbench pinterest auth")

    page.get_by_role("tab", name="Pin stats").click()
    expect(page.get_by_role("alert")).to_contain_text("Pinterest needs you:")

    page.get_by_role("tab", name="Settings").click()
    connection = page.get_by_role("region", name="Pinterest connection")
    expect(connection).to_contain_text("Needs you")

    restored = page.request.post(
        f"{calibrator_server}/api/simulator/pinterest/auth",
        data={"state": "connected"},
    )
    assert restored.ok, restored.text()
    page.reload()
    expect(page.get_by_role("region", name="Pinterest connection")).to_contain_text("Connected")
    expect(page.get_by_text("Pinterest needs you:")).to_have_count(0)
