"""The order page's strip, from one order that needs the seller to the next: a bar that never
moves under the pointer, and everyone in a panel above it."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from playwright.sync_api import expect

from etsy_listings.core.orders import OrderStore

from tests.support import orders
from tests.support.browser import eventually
from tests.support.mobile import PHONE_CONTEXT
from tests.support.orders import delivered_regular_order, seed_custom_orders

pytestmark = pytest.mark.browser

IN_TURN = [
    orders.PRINTIFY,
    orders.REVISION,
    orders.PICK,
    orders.NEEDS_PHOTO,
    orders.BLOCKED,
    orders.REGULAR_ORDER,
]
"""Soonest ship-by date first; the regular order has none."""


@pytest.fixture
def workspace_root(workspace_root: Path) -> Path:
    workspace = seed_custom_orders(workspace_root)
    now = datetime.now(UTC)
    delivered_regular_order(OrderStore(workspace), orders.REGULAR_ORDER, at=now)
    return workspace_root


def _strip(page):
    return page.get_by_role("navigation", name="Orders that need you")


def _people(page):
    return page.get_by_role("list", name="Everyone who needs you")


def _shown(page, receipt: int) -> None:
    page.get_by_role("heading", name=f"#{receipt}").wait_for()


def _open(page, server: str, receipt: int, width: int = 1440, height: int = 900) -> None:
    page.set_viewport_size({"width": width, "height": height})
    page.goto(f"{server}/orders/{receipt}")
    _shown(page, receipt)
    _strip(page).wait_for()


def _escaped(page) -> bool:
    page.keyboard.press("Escape")
    return not _people(page).is_visible()


def _middle(locator) -> tuple[float, float]:
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def _bar(page):
    """By the count in its middle: the panel is a box of its own."""
    return _strip(page).locator("button[aria-expanded]").locator("..")


@pytest.mark.parametrize("panel", ["open", "closed"])
def test_next_stays_under_the_pointer_from_order_to_order(
    page, calibrator_server: str, panel: str
) -> None:
    _open(page, calibrator_server, IN_TURN[0])
    before = _bar(page).bounding_box()
    # The first move a page sees comes from nowhere, so it says it moved by nothing.
    page.mouse.move(*_middle(page.get_by_role("link", name="Next: ")), steps=2)
    expect(_people(page)).to_be_visible()
    if panel == "closed":
        # The panel is on screen a moment before it listens for the key.
        eventually(page, lambda: _escaped(page), "the panel shut")

    for receipt in IN_TURN[1:]:
        expect(_people(page)).to_be_visible(visible=panel == "open")
        assert _bar(page).bounding_box() == before
        page.mouse.down()
        page.mouse.up()
        _shown(page, receipt)


def test_the_panel_opens_for_a_pointer_that_moves_not_for_one_the_page_came_to(
    page, calibrator_server: str
) -> None:
    _open(page, calibrator_server, orders.PICK)
    x, y = _middle(page.get_by_role("link", name="Next: "))
    page.goto(f"{calibrator_server}/orders")
    row = page.get_by_role("link", name=f"#{orders.PICK}", exact=True)
    row.wait_for()
    page.mouse.move(x, y)

    row.press("Enter")
    _strip(page).wait_for()
    page.wait_for_timeout(500)
    expect(_people(page)).to_be_hidden()

    page.mouse.move(x + 3, y)
    expect(_people(page)).to_be_visible()
    page.mouse.move(200, 200)
    expect(_people(page)).to_be_hidden()


def test_tab_goes_from_next_to_the_first_person(page, calibrator_server: str) -> None:
    _open(page, calibrator_server, IN_TURN[0])
    page.get_by_role("link", name="Next: ").focus()
    page.keyboard.press("Tab")
    expect(_people(page).get_by_role("link").first).to_be_focused()


def test_the_panel_opens_at_the_order_on_screen_and_the_page_stays_put(
    page, calibrator_server: str
) -> None:
    """More people than its two rows show, with the order on screen the last of them."""

    def crowd(route) -> None:
        answer = route.fetch()
        listed = answer.json()
        jo = next(row for row in listed["orders"] if row["receipt"] == IN_TURN[0])
        listed["orders"] += [jo | {"receipt": n, "photo": None} for n in range(1, 25)]
        route.fulfill(response=answer, json=listed)

    page.route("**/api/orders", crowd)
    _open(page, calibrator_server, orders.REGULAR_ORDER, 1000, 600)
    page.mouse.move(0, 0)
    page.get_by_role("button", name="30 of 30").hover()

    expect(_people(page)).to_be_visible()
    here = _people(page).locator("[aria-current]")
    panel, person = _people(page).bounding_box(), here.bounding_box()
    assert panel["y"] <= person["y"]
    assert person["y"] + person["height"] <= panel["y"] + panel["height"]
    expect(_people(page).get_by_role("link").first).not_to_be_in_viewport()
    assert page.evaluate("window.scrollY") == 0


@pytest.mark.parametrize("width", [1100, 1000], ids=["two columns", "one column"])
def test_the_last_line_scrolls_clear_of_the_strip(page, calibrator_server: str, width: int) -> None:
    _open(page, calibrator_server, orders.PICK, width, 800)
    two_columns = width == 1100
    before = _bar(page).bounding_box()
    assert before["y"] + before["height"] == pytest.approx(800 - 26.4, abs=1)
    column = page.locator(".ox-left" if two_columns else ".ox-page")
    assert _middle(_bar(page))[0] == pytest.approx(_middle(column)[0], abs=1)

    page.get_by_role("link", name="Orders", exact=True).last.hover()
    page.mouse.wheel(0, 5000)
    page.wait_for_timeout(300)

    buyer = page.get_by_role("region", name="From the buyer")
    last = buyer.get_by_role("link") if two_columns else page.get_by_test_id("timeline-scroll")
    box = last.bounding_box()
    assert box["y"] + box["height"] <= before["y"]
    assert _bar(page).bounding_box() == pytest.approx(before, abs=1)


@pytest.mark.parametrize("engine", ["browser_type", "webkit_browser"])
def test_the_phone_s_arrows_sit_beside_more_and_stay_put(
    request: pytest.FixtureRequest, calibrator_server: str, engine: str
) -> None:
    device = {**PHONE_CONTEXT, "viewport": {"width": 360, "height": 740}}
    context = request.getfixturevalue(engine).new_context(**device)
    page = context.new_page()
    page.goto(f"{calibrator_server}/orders/{orders.PICK}")
    _shown(page, orders.PICK)
    pill = _strip(page)
    box = pill.bounding_box()
    more = page.get_by_role("button", name="More actions")
    beside = more.bounding_box()

    assert (box["y"], box["height"]) == (beside["y"], beside["height"])
    assert box["x"] + box["width"] + 8 == pytest.approx(beside["x"], abs=0.5)
    for link in pill.get_by_role("link").all():
        at = link.bounding_box()
        assert at["width"] >= 44
        # A finger just outside the glass still finds the arrow.
        for y in (at["y"] - 1, at["y"] + at["height"] + 1):
            assert link.evaluate(
                "(a, [x, y]) => document.elementFromPoint(x, y) === a", [_middle(link)[0], y]
            )

    more.click()
    expect(pill).to_be_hidden()
    page.keyboard.press("Escape")
    pill.get_by_role("link", name="Next: ").click()
    _shown(page, orders.NEEDS_PHOTO)
    assert pill.bounding_box() == box
    context.close()
