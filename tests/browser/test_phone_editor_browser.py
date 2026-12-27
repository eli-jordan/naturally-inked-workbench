"""The listing editor on a phone, where only a real layout or a real finger can tell: the round
pins and the section bars, the sections list, the colours' slides, the images list's swipe and
handle, an image's page and the lightbox. What each tap does is Vitest's
(`ListingEditorPage.phone.test.tsx`, `ImagesTab.phone.test.tsx`, `VariantsTab.test.tsx`)."""

from __future__ import annotations

import re
import shutil
import time
from itertools import pairwise
from pathlib import Path

import pytest

from tests.support.browser import eventually
from tests.support.builders import edit_listing
from tests.support.mobile import PHONE_CONTEXT, assert_mobile_page_fits, swipe
from tests.support.workspace_files import read_workspace_yaml

pytestmark = pytest.mark.browser

_LISTING = Path("listings") / "take-a-hike"
_VIDEO = Path(__file__).parent.parent / "fixtures" / "video" / "valid-3s-512.mp4"
_COLOURS = ("black", "blue-jean", "ivory", "moss")

# The sections a stock listing lists, by the heading each opens on.
_SECTIONS = {
    "Design": "design",
    "Variants": "variants",
    "Pricing": "pricing",
    "Listing images": "images",
    "Listing details": "details",
}


def _open_editor(page, section: str | None = None) -> None:
    """The listing's page of sections, or ``section``'s own screen at its address."""
    address = f"{page.url.rstrip('/')}/listings/take-a-hike"
    if section is None:
        page.goto(address)
        page.get_by_role("list", name="Sections").wait_for()
        return
    page.goto(f"{address}/{_SECTIONS[section]}")
    page.get_by_role("heading", name=section).wait_for()


def _middle(box: dict) -> float:
    return box["y"] + box["height"] / 2


def _right(box: dict) -> float:
    return box["x"] + box["width"]


def _bottom(box: dict) -> float:
    return box["y"] + box["height"]


def _swipe_across(page, locator, *, leftwards: bool = True) -> None:
    """A sideways swipe across the middle of ``locator``, and its slide settled."""
    box = locator.bounding_box()
    left, right = (box["x"] + 40, _middle(box)), (_right(box) - 40, _middle(box))
    swipe(page, *((right, left) if leftwards else (left, right)))
    page.wait_for_timeout(400)


def _assert_painted(page, image) -> None:
    page.wait_for_function(
        "(img) => img.complete && img.naturalWidth > 0", arg=image.element_handle()
    )


# Steps the slideshow and reads the hero's transform two frames on, inside its 200ms slide-in.
_STEP_AND_READ_THE_HERO = """async () => {
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight" }));
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
    const hero = document.querySelector("button[aria-label$='Open the slideshow']");
    return getComputedStyle(hero).transform;
}"""


def test_the_gallery_swipes_and_holds_still_under_its_solid_slideshow(phone_page) -> None:
    page = phone_page
    _open_editor(page)
    hero = page.get_by_role("button", name=re.compile("Open the slideshow"))
    _swipe_across(page, hero)
    page.get_by_role("button", name=re.compile("2 of 4. Open the slideshow")).click()

    slideshow = page.locator(".lightbox")
    colour = slideshow.evaluate("el => getComputedStyle(el).backgroundColor")
    assert colour.startswith("rgb("), "the page shows through the slideshow"
    assert page.evaluate(_STEP_AND_READ_THE_HERO) == "none"

    page.keyboard.press("Escape")
    slideshow.wait_for(state="detached")
    page.get_by_role("button", name=re.compile("3 of 4. Open the slideshow")).wait_for()


def test_the_pins_sit_on_one_line_over_the_picture_and_in_every_sections_bar(phone_page) -> None:
    page = phone_page
    _open_editor(page)
    back = page.locator(".page-head--editor .page-head__crumb")
    deploy = page.get_by_role("button", name="Deploy changes")
    more = page.get_by_role("button", name="More actions")
    pins = [pin.bounding_box() for pin in (back, deploy, more)]
    assert {(pin["width"], pin["height"], pin["y"]) for pin in pins} == {(40, 40, 12)}
    assert _right(pins[1]) <= pins[2]["x"]
    hero = page.get_by_role("button", name=re.compile("Open the slideshow")).bounding_box()
    title = page.get_by_role("heading", name="take-a-hike").bounding_box()
    assert title["y"] >= _bottom(hero) - 40
    assert_mobile_page_fits(page)

    # Every row of the ⋯ menu, link or button, has its icon in one column. Measured in one frame,
    # once the menu has popped in.
    more.tap()
    menu = page.get_by_role("dialog", name="take-a-hike")
    menu.evaluate("m => Promise.all(m.getAnimations({ subtree: true }).map((a) => a.finished))")
    icons = menu.locator(".btn-quiet svg").evaluate_all(
        "icons => icons.map((icon) => Math.round(icon.getBoundingClientRect().x))"
    )
    assert len(icons) >= 2
    assert len(set(icons)) == 1, icons
    delete = menu.locator(".btn-quiet--danger")
    assert delete.evaluate("el => getComputedStyle(el).color") == "rgb(125, 38, 23)"
    page.keyboard.press("Escape")
    menu.wait_for(state="hidden")

    for name in _SECTIONS:
        page.get_by_role("link", name=re.compile(f"^{name}")).tap()
        heading = page.get_by_role("heading", name=name)
        heading.wait_for()
        bar = heading.bounding_box()
        assert _middle(bar) == pytest.approx(_middle(pins[0]), abs=4)
        assert _right(pins[0]) <= bar["x"]
        assert _right(bar) <= deploy.bounding_box()["x"]
        # The save line alone comes between the bar and the section.
        head = page.locator(".page-head--editor").bounding_box()
        assert _bottom(head) <= _bottom(pins[0]) + 60
        assert_mobile_page_fits(page)
        page.get_by_role("button", name="Back to Listing", exact=True).tap()


def test_the_section_rows_sit_flush_and_tight_as_the_prototype_drew_them(phone_page) -> None:
    """The rows touch, ruled off edge to edge in one card, and a row with no pictures under its
    summary is about 72px tall, as in the prototype."""
    page = phone_page
    _open_editor(page)
    sections = page.get_by_role("list", name="Sections")
    card = sections.bounding_box()
    # At one moment: a row grows when its summary's answer arrives.
    rows = sections.get_by_role("listitem").evaluate_all(
        "rows => rows.map(row => row.getBoundingClientRect().toJSON())"
    )
    for above, below in pairwise(rows):
        assert below["y"] == pytest.approx(_bottom(above), abs=1)
    for row in rows:
        assert (row["x"], row["width"]) == pytest.approx((card["x"], card["width"]), abs=1)
    pricing = sections.get_by_role("link", name=re.compile("^Pricing")).bounding_box()
    assert 64 <= pricing["height"] <= 76, pricing
    icon = sections.locator(".section-row__icon").first.bounding_box()
    assert icon["width"] == pytest.approx(36, abs=0.5)


def test_the_sections_and_their_issue_counts_fit_a_320px_screen(
    browser_type, calibrator_server: str
) -> None:
    context = browser_type.new_context(
        **{**PHONE_CONTEXT, "viewport": {"width": 320, "height": 568}}
    )
    page = context.new_page()
    page.goto(f"{calibrator_server}/listings/new")
    page.locator(".section-row .tab-badge").nth(1).wait_for()
    page.evaluate("async () => { await document.fonts.ready }")
    assert_mobile_page_fits(page)
    context.close()


def test_closing_a_section_returns_the_list_to_where_it_was(phone_page) -> None:
    """A section opens at its top, and its back returns the sections list to the scroll the
    seller left it at, not to the hero."""
    page = phone_page
    _open_editor(page)
    # The app's own memory, not the browser's history scroll, which a Home Screen app on iOS
    # doesn't keep reliably while the list re-renders.
    manual = "history.scrollRestoration = 'manual'"
    page.evaluate(manual)

    def close_section() -> None:
        page.get_by_role("button", name="Back to Listing", exact=True).tap()
        page.wait_for_function(f"Math.abs(window.scrollY - {left_at}) < 4", timeout=3000)

    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(300)
    left_at = page.evaluate("window.scrollY")
    assert left_at > 100

    page.get_by_role("link", name=re.compile("^Listing details")).tap()
    page.get_by_role("heading", name="Listing details").wait_for()
    assert page.evaluate("window.scrollY") == 0
    # Scrolling the section is its own: the list keeps its place.
    page.evaluate("window.scrollTo(0, 200)")
    page.wait_for_timeout(300)
    close_section()

    # After a reload inside the section, its back replaces the address with the list's.
    page.get_by_role("link", name=re.compile("^Pricing")).tap()
    page.get_by_role("heading", name="Pricing").wait_for()
    page.reload()
    page.get_by_role("heading", name="Pricing").wait_for()
    page.evaluate(manual)
    close_section()


def test_a_failed_action_from_the_more_sheet_shows_under_the_head(phone_page) -> None:
    page = phone_page
    page.route(
        "**/api/listings/take-a-hike",
        lambda route: (
            route.fulfill(status=500, json={"detail": "no"})
            if route.request.method == "DELETE"
            else route.fallback()
        ),
    )
    _open_editor(page)
    page.get_by_role("button", name="More actions").tap()
    page.locator(".btn-quiet--danger").tap()
    page.get_by_role("dialog").get_by_role("button", name=re.compile("Delete")).last.tap()

    alert = page.get_by_role("alert").filter(has_text="Could not")
    alert.wait_for()
    head = page.locator(".page-head--editor").bounding_box()
    box = alert.bounding_box()
    assert box["y"] >= _bottom(head) - 1
    assert _bottom(box) <= page.viewport_size["height"]


def test_variants_shows_a_slide_as_wide_as_the_page_then_every_colour_at_once(phone_page) -> None:
    page = phone_page
    _open_editor(page, "Variants")
    slide = page.get_by_role("group", name="black, 1 of 4")
    _assert_painted(page, slide.get_by_role("img"))
    frame = slide.bounding_box()
    assert slide.get_by_role("img").bounding_box()["width"] == pytest.approx(frame["width"], abs=2)

    rail = page.get_by_role("group", name="Every colour")
    edge = rail.bounding_box()
    swatches = [swatch.bounding_box() for swatch in rail.get_by_role("button").all()]
    assert len(swatches) == 4
    assert all(edge["x"] <= box["x"] and _right(box) <= _right(edge) for box in swatches)
    assert frame["y"] < edge["y"] < page.get_by_label("Shirt").bounding_box()["y"]
    assert_mobile_page_fits(page)


# Samples the slide every frame: where it is and whether its picture can paint yet.
_SAMPLE_SLIDE = """() => {
  window.frames = [];
  const tick = () => {
    const slide = document.querySelector('[aria-roledescription="slide"]');
    const img = slide.querySelector("img");
    window.frames.push({
      img,
      painted: img.complete && img.naturalWidth > 0,
      x: new DOMMatrix(getComputedStyle(slide).transform).m41,
    });
    requestAnimationFrame(tick);
  };
  tick();
}"""


def test_a_variants_slide_slides_in_only_once_its_picture_can_paint(phone_page) -> None:
    """The seller's third round: moving from one colour to the next flickered. The slide's
    picture is one `<img>` whose `src` changes, and an image keeps painting its old picture until
    the new one decodes, so the old colour slid in and then turned into the new one. The slide
    now waits for its picture; the `<img>` stays the same element throughout."""
    page = phone_page
    _open_editor(page, "Variants")
    first = page.get_by_role("group", name="black, 1 of 4")
    _assert_painted(page, first.get_by_role("img"))

    # A slow phone connection: every colour's picture takes a while to arrive.
    def slowly(route) -> None:
        time.sleep(0.3)
        route.continue_()

    page.route("**/scene-preview**", slowly)
    page.evaluate(_SAMPLE_SLIDE)

    _swipe_across(page, first)
    page.get_by_role("group", name="blue-jean, 2 of 4").wait_for()
    page.get_by_role("button", name="moss, on sale").click()
    page.get_by_role("group", name="moss, 4 of 4").wait_for()
    page.wait_for_function("() => { const f = frames.at(-1); return f.painted && f.x === 0 }")

    elements, sliding_in, unpainted = page.evaluate(
        """() => {
          const slidingIn = frames.filter((f) => f.x > 1);
          const elements = new Set(frames.map((f) => f.img)).size;
          return [elements, slidingIn.length, slidingIn.filter((f) => !f.painted).length];
        }"""
    )
    assert elements == 1
    assert sliding_in > 0
    assert unpainted == 0


def _rows(page):
    return page.get_by_role("list", name="Listing images").get_by_role("listitem")


def _media(root: Path) -> list[str]:
    """The saved gallery: each file as written, each mockup by its colour."""
    media = read_workspace_yaml(root / _LISTING / "listing.yaml")["media"]
    return [entry if isinstance(entry, str) else entry["colour"] for entry in media]


def test_a_row_swiped_left_uncovers_its_remove(phone_page, workspace_root: Path) -> None:
    page = phone_page
    _open_editor(page, "Listing images")
    third = _rows(page).nth(2)
    name = third.get_by_role("button", name="Open Flat Lay 01 · Ivory")
    name.wait_for()
    row = third.bounding_box()

    _swipe_across(page, third)

    remove = third.get_by_role("button", name=re.compile("^Remove "))
    drawn = remove.bounding_box()
    assert _right(name.bounding_box()) <= drawn["x"] + 2
    assert _right(drawn) <= _right(row) + 1
    remove.click()
    eventually(page, lambda: _media(workspace_root) == ["black", "blue-jean", "moss"], "removed")
    assert_mobile_page_fits(page)


def _long_gallery(root: Path) -> list[str]:
    """The four mockups with a shared video second and ten of the listing's own pictures."""
    (root / "common-media").mkdir()
    shutil.copy(_VIDEO, root / "common-media" / "size-guide.mp4")
    own = [f"./detail-{n}.png" for n in range(1, 11)]
    for name in own:
        shutil.copy(root / "mockup-templates/flat-lay-01/black.png", root / _LISTING / name)
    black, *others = [{"template": "flat-lay-01", "colour": colour} for colour in _COLOURS]
    media = [black, "common-media/size-guide.mp4", *others, *own]
    edit_listing(root, media=media, etsy={"variation_images": "flat-lay-01"})
    return _media(root)


def test_image_rows_are_short_and_mark_the_video_on_its_picture(
    phone_page, workspace_root: Path
) -> None:
    """Seller review: readable names in the body font, chips small and on one line."""
    _long_gallery(workspace_root)
    page = phone_page
    _open_editor(page, "Listing images")
    first, video = _rows(page).nth(0), _rows(page).nth(1)
    name = first.get_by_text("Flat Lay 01 · Black", exact=True)
    assert "Zilla Slab" not in name.evaluate("el => getComputedStyle(el).fontFamily")
    assert first.bounding_box()["height"] < 90

    mark = video.locator(".video-mark")
    picture, box = mark.locator("..").bounding_box(), mark.bounding_box()
    assert box["width"] == box["height"] == 20
    assert box["x"] - picture["x"] < 5
    assert _bottom(picture) - _bottom(box) < 5
    assert_mobile_page_fits(page)


def test_a_drag_at_the_screens_edge_scrolls_the_list(phone_page, workspace_root: Path) -> None:
    page = phone_page
    media = _long_gallery(workspace_root)
    _open_editor(page, "Listing images")
    handle = _rows(page).last.get_by_title("Drag to reorder")
    handle.scroll_into_view_if_needed()
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(300)
    bottom = page.evaluate("window.scrollY")
    box = handle.bounding_box()

    # Held at the top edge, the page scrolls under the finger, a few pixels a frame.
    held = [(_right(box) - 20, 20)] * 75
    _drag(page, [(_right(box) - 20, _middle(box)), *held])

    assert page.evaluate("window.scrollY") < bottom - 200
    moved = eventually(page, lambda: (now := _media(workspace_root)) != media and now, "the drop")
    assert moved.index(media[-1]) < len(media) - 4
    # Etsy's featured video is second wherever the others land.
    assert moved[1] == media[1]


def _drag(page, points: list[tuple[float, float]]) -> None:
    """One finger through ``points``, a frame each."""
    session = page.context.new_cdp_session(page)
    for step, (x, y) in enumerate(points):
        kind = "touchMove" if step else "touchStart"
        touch = {"type": kind, "touchPoints": [{"x": x, "y": y}]}
        session.send("Input.dispatchTouchEvent", touch)
        page.wait_for_timeout(16)
    session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    session.detach()


def test_an_image_pages_bar_is_a_sections_and_its_picture_swipes(phone_page) -> None:
    page = phone_page
    _open_editor(page, "Listing images")
    page.get_by_role("button", name="Open Flat Lay 01 · Black", exact=True).tap()
    screen = page.get_by_role("dialog", name=re.compile(r"^Image \d of 4$"))
    title = screen.get_by_role("heading", name="Image 1 of 4").bounding_box()
    back = screen.get_by_role("button", name="Back to Images").bounding_box()
    more = screen.get_by_role("button", name="More actions").bounding_box()
    assert back["width"] == back["height"] == more["width"] == more["height"] == 40
    assert _middle(more) == pytest.approx(_middle(back), abs=2)
    assert _middle(title) == pytest.approx(_middle(back), abs=4)
    assert _right(back) <= title["x"]
    assert _right(title) <= more["x"]
    assert _right(more) > page.viewport_size["width"] - 20
    assert_mobile_page_fits(page)

    picture = screen.locator("img").first
    # Past the first image the picture resists and stays.
    _swipe_across(page, picture, leftwards=False)
    screen.get_by_role("heading", name="Image 1 of 4").wait_for()
    _swipe_across(page, picture)
    screen.get_by_role("heading", name="Image 2 of 4").wait_for()
    # A vertical drag scrolls the page and stays on the image.
    swipe(page, (195, 600), (195, 300))
    page.wait_for_timeout(300)
    screen.get_by_role("heading", name="Image 2 of 4").wait_for()


def test_the_lightbox_swipes_between_images_and_down_to_close_unless_zoomed(phone_page) -> None:
    page = phone_page
    _open_editor(page)
    page.get_by_role("button", name=re.compile("1 of 4. Open the slideshow")).click()
    count = page.locator(".lightbox__count")
    count.wait_for()
    session = page.context.new_cdp_session(page)

    def zoom_to(scale: float) -> None:
        session.send("Emulation.setPageScaleFactor", {"pageScaleFactor": scale})
        page.wait_for_function(f"() => Math.abs(visualViewport.scale - {scale}) < 0.1")

    def swipe_and_settle(start: tuple[float, float], end: tuple[float, float]) -> None:
        swipe(page, start, end)
        page.wait_for_timeout(400)

    zoom_to(2.5)
    swipe_and_settle((330, 450), (60, 450))
    # The finger panned the zoomed view instead of turning the page.
    assert page.evaluate("visualViewport.offsetLeft") > 50
    page.evaluate("window.scrollTo(0, 0)")
    swipe_and_settle((195, 300), (195, 700))
    assert count.inner_text() == "1 / 4"

    zoom_to(1)
    swipe_and_settle((330, 450), (60, 450))
    assert count.inner_text() == "2 / 4"
    swipe_and_settle((60, 450), (330, 450))
    assert count.inner_text() == "1 / 4"
    swipe(page, (195, 300), (195, 700))
    page.locator(".lightbox").wait_for(state="detached")


def _assert_grows_to_fit(box) -> None:
    """Six lines show whole; forty stop at about twelve lines and scroll inside the box."""
    line = box.evaluate("b => parseFloat(getComputedStyle(b).lineHeight)")
    heights = "b => [b.clientHeight, b.scrollHeight]"
    box.fill("\n".join(f"Line {n}" for n in range(6)))
    shown, needed = box.evaluate(heights)
    assert 6 * line <= shown
    assert needed <= shown + 1

    box.fill("\n".join(f"Line {n}" for n in range(40)))
    shown, needed = box.evaluate(heights)
    assert 11 * line <= shown <= 13.5 * line
    assert needed > shown


def test_details_fields_are_full_width_and_long_ones_grow(phone_page) -> None:
    page = phone_page
    _open_editor(page, "Listing details")
    field = page.locator(".field:has(#details-title)")
    title = page.locator("#details-title").bounding_box()
    assert title["width"] == pytest.approx(field.bounding_box()["width"], abs=2)
    assert _bottom(field.locator(".field__count").bounding_box()) <= title["y"]
    brief = page.locator("#details-brief")
    ai_mode = page.locator(".seo-ai-mode-anchor").bounding_box()
    assert ai_mode["y"] >= _bottom(brief.bounding_box())

    _assert_grows_to_fit(brief)
    _assert_grows_to_fit(page.locator("#details-description-lead"))
    assert_mobile_page_fits(page)


def test_the_style_brief_grows_to_fit_its_text(phone_page, workspace_root: Path) -> None:
    edit_listing(workspace_root, kind="custom", design={}, custom={"brief": "A woodcut."})
    page = phone_page
    page.goto(f"{page.url.rstrip('/')}/listings/take-a-hike/customisation")
    _assert_grows_to_fit(page.get_by_label("Style brief"))
    assert_mobile_page_fits(page)
