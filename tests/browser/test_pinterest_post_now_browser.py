"""Post now on the simulator, on desktop and on a phone at 390 x 844 (plan, PR 7; D6, P2):
approving a pin reveals Post now, pressing it creates a sandbox copy through the real server
without changing the pin's status, and the sandbox test line persists."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from tests.support.pinterest import seeded_simulator_options

pytestmark = pytest.mark.browser


@pytest.fixture
def app_options(workspace_root: Path, tmp_path: Path) -> dict[str, Any]:
    return seeded_simulator_options(workspace_root, tmp_path)


def _first_pin_id(page, url: str) -> str:
    week = page.request.get(f"{url}/api/pinterest/weeks").json()[-1]
    pin_id: str = week["slots"][0]["pin"]["id"]
    return pin_id


def test_post_now_makes_a_sandbox_copy_on_desktop(page, calibrator_server: str, expect) -> None:
    page.goto(f"{calibrator_server}/pinterest")

    next_week = page.get_by_role("list", name="Next week's pins")
    first = next_week.get_by_role("listitem").first
    first.get_by_role("button", name="Approve").click()

    panel = page.get_by_role("complementary")
    expect(panel.get_by_text(re.compile(r"^Approved · Mon "))).to_be_visible()
    post_now = panel.get_by_role("button", name="Post now")
    expect(post_now).to_be_enabled()
    expect(
        panel.get_by_text("Trial: makes a private test copy in Pinterest's sandbox."),
    ).to_be_visible()

    with page.expect_response(lambda r: r.url.endswith("/post-now")) as posted:
        post_now.click()
    assert posted.value.ok

    expect(panel.get_by_text(re.compile(r"^Sandbox test made "))).to_be_visible()
    expect(panel.get_by_text(re.compile(r"^Approved · Mon "))).to_be_visible()

    panel.get_by_role("tab", name="Details").click()
    expect(panel.get_by_text("Sandbox test")).to_be_visible()
    expect(panel.get_by_text(re.compile(r"^Made "))).to_be_visible()

    page.reload()
    page.get_by_role("list", name="Next week's pins").get_by_role("listitem").first.get_by_role(
        "button", name=re.compile(r"^Monday ")
    ).click()
    expect(
        page.get_by_role("complementary").get_by_text(re.compile(r"^Sandbox test made "))
    ).to_be_visible()


def test_post_now_makes_a_sandbox_copy_on_phone(phone_page, calibrator_server: str, expect) -> None:
    page = phone_page
    assert page.viewport_size == {"width": 390, "height": 844}
    pin_id = _first_pin_id(page, calibrator_server)
    approved = page.request.patch(
        f"{calibrator_server}/api/pinterest/pins/{pin_id}",
        data={"status": "approved"},
    )
    assert approved.ok, approved.text()

    page.goto(f"{calibrator_server}/pinterest")
    rows = page.get_by_role("list", name="Next week's pins").get_by_role("listitem")
    rows.first.get_by_role("button", name=re.compile(r"^Open Mon ")).click()

    pin_page = page.get_by_role("dialog", name=re.compile(r"^Mon \w{3} \d+ · 1 of 7$"))
    expect(pin_page).to_be_visible()
    post_now = pin_page.get_by_role("button", name="Post now")
    expect(post_now).to_be_enabled()
    box = post_now.bounding_box()
    assert box is not None
    assert box["width"] >= 300

    with page.expect_response(lambda r: r.url.endswith("/post-now")) as posted:
        post_now.click()
    assert posted.value.ok

    expect(pin_page.get_by_text(re.compile(r"^Sandbox test made "))).to_be_visible()
    expect(pin_page.get_by_text(re.compile(r"^Approved · Mon "))).to_be_visible()
    expect(pin_page.get_by_text("Sandbox test", exact=True)).to_be_visible()
    expect(pin_page.get_by_text(re.compile(r"^Made "))).to_be_visible()


def test_the_confirm_dims_the_sticky_page_head(page, calibrator_server: str, expect) -> None:
    def standard_access(route) -> None:
        connection = route.fetch().json()
        route.fulfill(json={**connection, "access": "standard"})

    page.route("**/api/pinterest/connection", standard_access)
    pin_id = _first_pin_id(page, calibrator_server)
    page.request.patch(
        f"{calibrator_server}/api/pinterest/pins/{pin_id}", data={"status": "approved"}
    )
    page.goto(f"{calibrator_server}/pinterest/pin/{pin_id}")
    page.get_by_role("complementary").get_by_role("button", name="Post now").click()
    expect(page.get_by_role("dialog", name="Post this pin now?")).to_be_visible()

    on_top = page.locator(".pp-sticky-head").evaluate(
        """(head) => {
            const box = head.getBoundingClientRect();
            const middle = [box.left + box.width / 2, box.top + box.height / 2];
            return document.elementFromPoint(...middle).className;
        }"""
    )
    assert on_top == "modal-backdrop"
