"""*Adjust* in the review of a batch: a print moved on the image itself, without the editor."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, expect

from etsy_listings.core.batches import Batch, BatchRow

from tests.support.batch_review import seed_review_batch
from tests.support.batch_review_phone import DEVICES, Device
from tests.support.browser import centre, drag, eventually, listing_yaml
from tests.support.mobile import swipe

pytestmark = [pytest.mark.browser, pytest.mark.usefixtures("editor_fonts")]

HAT = "folded-with-hat"
"""The mockup of the first image, which five of the listing's images are of."""
WAITING = 4
"""The place of a listing nobody has approved."""
WINDOWS = [{"width": 1280, "height": 720}, {"width": 1440, "height": 900}]

STICKS_OUT = """tools => [...tools.querySelectorAll('button, a')].filter(each => {
  if (!each.textContent) return false;
  const { left, right, width, height } = each.getBoundingClientRect();
  const isCut = [...each.childNodes, each].some(part => part.scrollWidth > part.clientWidth + 1);
  return left < 0 || right > innerWidth || height < 44 || width < 44 || isCut;
}).map(each => each.textContent)"""
"""The buttons a thumb can't press whole, or whose words don't fit."""


@pytest.fixture
def batch(workspace_root: Path) -> Batch:
    return seed_review_batch(workspace_root)


@pytest.fixture
def app_options(batch: Batch) -> dict[str, Any]:
    """The server reads the shop's currency when it starts, so the batch and its shop come first."""
    return {}


@pytest.fixture
def row(batch: Batch) -> BatchRow:
    return batch.rows[WAITING]


@pytest.fixture
def address(batch: Batch, row: BatchRow, calibrator_server: str) -> str:
    return f"{calibrator_server}/batches/{batch.id}/review/{row.id}"


@pytest.fixture
def device(request: pytest.FixtureRequest) -> Device:
    return DEVICES[request.param]


@pytest.fixture
def phone(device: Device, request: pytest.FixtureRequest) -> Iterator[Page]:
    browser = request.getfixturevalue("webkit_browser" if device.webkit else "browser_type")
    context = browser.new_context(**device.context)
    context.set_default_timeout(60_000)
    yield context.new_page()
    context.close()


def _print(place: Page | Locator) -> Locator:
    return place.get_by_role("button", name=re.compile("^Design position"))


def _picture(place: Locator, name: str = "Folded with hat, Ivory") -> str:
    """The address of an image's picture, once it is there."""
    picture = place.get_by_role("img", name=name)
    expect(picture).to_be_visible()
    place.page.wait_for_function(
        "img => img.complete && img.naturalWidth > 0", arg=picture.element_handle()
    )
    return picture.get_attribute("src") or ""


def _corner(root: Path, name: str) -> tuple[float, float] | None:
    """Where the first corner of the hat mockup's print is saved."""
    positions = listing_yaml(root, name).get("template_positions")
    if positions is None:
        return None
    assert set(positions) == {HAT}
    corner = positions[HAT]["bounding_box"][0]
    return corner["x"], corner["y"]


@pytest.mark.parametrize("window", WINDOWS, ids=lambda window: f"{window['width']}")
def test_a_print_is_moved_where_the_image_is_looked_at(
    page: Page, address: str, row: BatchRow, workspace_root: Path, window: Any
) -> None:
    page.set_viewport_size(window)
    page.goto(address)
    image = page.get_by_role("group", name="The image")
    before = _picture(image)
    crimson = page.get_by_role("button", name=re.compile("^Look at Folded with hat, Crimson"))
    crimson_before = crimson.locator("img").last.get_attribute("src")

    page.keyboard.press("e")
    expect(_print(image)).to_be_focused()
    drag(page, _print(image), 14, 0, steps=8)
    eventually(page, lambda: _corner(workspace_root, row.name) is not None, "the print moved")

    dragged = _corner(workspace_root, row.name)
    page.keyboard.press("ArrowDown")
    eventually(page, lambda: _corner(workspace_root, row.name) != dragged, "the print nudged")
    page.keyboard.press("Enter")

    expect(_print(image)).to_have_count(0)
    eventually(page, lambda: _picture(image) != before, "the picture of the print there")
    eventually(
        page,
        lambda: crimson.locator("img").last.get_attribute("src") != crimson_before,
        "the same on another colour",
    )
    assert page.url == address
    expect(page.get_by_role("button", name="Approve and next")).to_be_visible()

    page.keyboard.press("e")
    image.get_by_role("button", name="Reset to template").click()
    eventually(page, lambda: _corner(workspace_root, row.name) is None, "the template's place")
    page.keyboard.press("e")
    eventually(page, lambda: _picture(image) == before, "the picture from before")


def test_adjusting_goes_on_in_the_large_view_and_back(
    page: Page, address: str, row: BatchRow, workspace_root: Path
) -> None:
    page.goto(address)
    image = page.get_by_role("group", name="The image")
    _picture(image)
    large = page.get_by_role("dialog")

    page.keyboard.press("e")
    _print(image).wait_for()
    page.keyboard.press("Space")
    drag(page, _print(large), 30, 0, steps=8)
    eventually(page, lambda: _corner(workspace_root, row.name) is not None, "the print moved")
    page.keyboard.press("Space")
    expect(large).to_have_count(0)
    expect(_print(image)).to_be_visible()

    page.keyboard.press("Space")
    expect(_print(large)).to_be_visible()
    page.keyboard.press("Escape")
    expect(_print(large)).to_have_count(0)
    page.keyboard.press("ArrowRight")
    expect(large).to_have_accessible_name("Clip")
    page.keyboard.press("e")
    expect(_print(large)).to_have_count(0)
    page.keyboard.press("Escape")
    expect(large).to_have_count(0)


@pytest.mark.parametrize("device", ["360", "390", "sideways", "iphone"], indirect=True)
def test_a_finger_moves_a_print_on_a_phone(
    phone: Page, device: Device, address: str, row: BatchRow, workspace_root: Path
) -> None:
    phone.goto(address)
    phone.get_by_role("button", name="Folded with hat, Ivory, larger").tap()
    image = phone.get_by_role("dialog", name="Folded with hat, Ivory")
    before = _picture(image)
    assert image.evaluate(STICKS_OUT) == []
    image.get_by_role("button", name="Adjust").tap()

    _print(image).wait_for()
    assert image.evaluate(STICKS_OUT) == []
    if device.webkit:
        drag(phone, _print(image), 25, 0, steps=8)
    else:
        x, y = centre(_print(image))
        swipe(phone, (x, y), (x + 25, y))
    eventually(phone, lambda: _corner(workspace_root, row.name) is not None, "the print moved")
    expect(image).to_be_visible()

    image.get_by_role("button", name="Done").click()
    expect(_print(image)).to_have_count(0)
    eventually(phone, lambda: _picture(image) != before, "the picture of the print there")
    if not device.webkit:
        x, y = centre(image.get_by_role("img", name="Folded with hat, Ivory"))
        swipe(phone, (x + 60, y), (x - 60, y))
        expect(phone.get_by_role("dialog", name="Clip")).to_be_visible()
    phone.get_by_role("button", name="Done").click()
    expect(phone.get_by_role("dialog")).to_have_count(0)
