"""Reviewing a pin week (plan, PR 5; technical design, *Review*; spec, *Review*): the seller's
routes against a week the build made and the agent filled, with renders made for real
(:class:`~tests.support.pinterest.PinWorld`)."""

from __future__ import annotations

from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from etsy_listings.core.application.pinterest.jobs import BUILD_JOB
from etsy_listings.core.pinterest.model import PinMedia, PinWeek, moved

from tests.support.builders import FIXTURE_LISTING, edit_listing
from tests.support.pinterest import (
    HIKE,
    MOCKUP,
    NATIONAL_PARK,
    NYE,
    PARK_TEE,
    PREPARE,
    WEEK,
    PinWorld,
    fields,
    photo,
    pin_id,
    pin_shop,
    variant,
)

FIRST, SECOND = pin_id(1), pin_id(2)
MEDIA = f".state/pinterest/{WEEK}/media/{FIRST}"


@pytest.fixture
def built(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    world = pin_shop(workspace_root, monkeypatch)
    world.run(BUILD_JOB)
    return world


@pytest.fixture
def pinned(built: PinWorld) -> PinWorld:
    """The week with a pin in its first slot."""
    built.add()
    return built


def _slots(world: PinWorld) -> list[dict[str, Any]]:
    """The slots of the last active week: the one the build made."""
    slots: list[dict[str, Any]] = world.get("weeks")[-1]["slots"]
    return slots


def _pins(slots: list[dict[str, Any]]) -> list[str | None]:
    return [None if slot["pin"] is None else slot["pin"]["id"] for slot in slots]


def _fill(world: PinWorld, slot: int, listing: str = FIXTURE_LISTING) -> dict[str, Any]:
    response = world.post(f"weeks/{WEEK}/fill", {"slot": slot, "listing": listing})
    assert response.status_code == 200, response.text
    pin: dict[str, Any] = response.json()
    return pin


# The week


def test_the_running_week_is_listed_before_next_week_s_and_a_done_one_isn_t(
    pinned: PinWorld,
) -> None:
    for day, status in ((21, "running"), (14, "done")):
        pinned.store.put_week(PinWeek(id=date(2026, 12, day), status=status, created_at=PREPARE))
    building = [(week["id"], week["status"]) for week in pinned.get("weeks")]
    assert building == [("2026-12-21", "running"), (str(WEEK), "building")]
    pinned.ends("week", "ready")

    [running, week] = pinned.get("weeks")

    assert (running["id"], running["status"]) == ("2026-12-21", "running")
    assert (week["id"], week["status"], week["empty"]) == (str(WEEK), "ready", 6)
    assert _pins(week["slots"]) == [FIRST, *[None] * 6]
    first = week["slots"][0]
    assert (first["slot"], first["at"]) == (1, "2026-12-28T20:00:00-05:00")
    assert first["pin"]["locked"] is False
    # Pin details' Links to names the listing by its title (interactions, *Pin details*).
    assert first["pin"]["listing_title"] == NYE["title"]
    assert pinned.get("weeks/2026-12-21")["status"] == "running"


def test_no_week_yet_is_an_empty_list(built: PinWorld) -> None:
    built.store.delete_week(WEEK)

    assert built.get("weeks") == []


def test_a_pin_serves_its_image_or_its_mp4_and_cover(pinned: PinWorld) -> None:
    pinned.add(slot=2)
    video = PinMedia(file=f"{MEDIA}.mp4", cover=f"{MEDIA}-cover.jpg", render="done")
    (pinned.workspace.root / f"{MEDIA}.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    photo(pinned.workspace.root / f"{MEDIA}-cover.jpg")
    pinned.store.put_pin(pinned.pin(FIRST).model_copy(update={"pattern": "video", "media": video}))

    first, second = (slot["pin"] for slot in _slots(pinned)[:2])

    served = [pinned.client.get(u) for u in (first["media_url"], first["cover_url"])]
    served.append(pinned.client.get(second["media_url"]))
    assert [answer.status_code for answer in served] == [200, 200, 200]
    kinds = [answer.headers["content-type"] for answer in served]
    assert kinds == ["video/mp4", "image/jpeg", "image/jpeg"]
    whole = [answer.headers["cache-control"] for answer in served]
    assert all("immutable" in kept for kept in whole), "the address names the version"
    assert SECOND in second["media_url"]
    assert second["cover_url"] is None
    assert pinned.client.get(f"/api/pinterest/pins/{SECOND}/cover").status_code == 404


def test_a_list_gets_a_small_copy_of_a_pin_which_the_browser_keeps(pinned: PinWorld) -> None:
    image = pinned.workspace.root / f"{MEDIA}.jpg"
    Image.new("RGB", (1000, 1500), (90, 60, 30)).save(image)
    pinned.store.put_pin(
        pinned.pin(FIRST).model_copy(update={"media": PinMedia(file=f"{MEDIA}.jpg", render="done")})
    )
    address = _slots(pinned)[0]["pin"]["picture_url"]

    small = pinned.client.get(address)

    assert small.headers["content-type"] == "image/webp"
    assert "immutable" in small.headers["cache-control"]
    with Image.open(BytesIO(small.content)) as picture:
        assert picture.size == (240, 360)

    Image.new("RGB", (1000, 1500), (30, 60, 90)).save(image)
    assert _slots(pinned)[0]["pin"]["picture_url"] != address, "rendered again, asked for again"


# Approve, skip, undo, remove


def test_approve_skip_undo_and_remove(pinned: PinWorld) -> None:
    for status in ("approved", "pending", "skipped", "pending"):
        changed = pinned.patch(FIRST, status=status).json()
        assert (changed["status"], changed["listing_title"]) == (status, NYE["title"])
    removed = pinned.patch(FIRST, status="removed").json()

    assert (removed["status"], removed["slot_at"]) == ("removed", None)
    assert _pins(_slots(pinned))[0] is None
    assert pinned.patch(FIRST, status="pending").status_code == 422


def test_a_pin_whose_render_failed_can_t_be_approved(pinned: PinWorld) -> None:
    failed = PinMedia(render="failed", render_error="x")
    pinned.store.put_pin(pinned.pin(FIRST).model_copy(update={"media": failed}))

    response = pinned.patch(FIRST, status="approved")

    assert response.status_code == 422
    assert "image" in response.json()["detail"]


def test_edit_text_pick_a_variant_and_change_the_board(pinned: PinWorld) -> None:
    pinned.own_board()
    pinned.store.put_seo(FIXTURE_LISTING, (variant("v2", "Trail Tee", "For hikers."),))

    edited = pinned.patch(FIRST, title="My own title", description="My own words").json()
    assert (edited["title"], edited["variant_id"]) == ("My own title", None)
    picked = pinned.patch(FIRST, variant_id="v2").json()
    assert (picked["title"], picked["description"]) == ("Trail Tee", "For hikers.")
    assert picked["variant_id"] == "v2"
    for board, is_new in (("Hiking Shirts", False), ("Trail Shirts", True)):
        changed = pinned.patch(FIRST, board=board).json()
        assert (changed["board"], changed["new_board"]) == (board, is_new)

    assert pinned.patch(FIRST, title="x" * 101).status_code == 422
    assert pinned.patch(FIRST, variant_id="nope").status_code == 422


# Moving


def test_move_to_an_empty_slot_and_swap(pinned: PinWorld) -> None:
    pinned.add(slot=2)

    moved_week = pinned.post(f"pins/{FIRST}/move", {"slot": 4}).json()
    assert _pins(moved_week["slots"])[:4] == [None, SECOND, None, FIRST]

    swapped = pinned.post(f"pins/{SECOND}/move", {"slot": 4}).json()["slots"]
    assert _pins(swapped)[:4] == [None, FIRST, None, SECOND]
    assert swapped[3]["pin"]["slot_at"] == swapped[3]["at"]


def test_an_uploading_pin_doesn_t_move_and_can_t_be_swapped_with(pinned: PinWorld) -> None:
    pinned.add(slot=2)
    pinned.store.put_pin(moved(moved(pinned.pin(FIRST), "approved"), "uploading"))

    own = pinned.post(f"pins/{FIRST}/move", {"slot": 3})
    onto = pinned.post(f"pins/{SECOND}/move", {"slot": 1})

    assert (own.status_code, onto.status_code) == (422, 422)
    slots = _slots(pinned)
    assert slots[0]["pin"]["locked"] is True
    assert _pins(slots)[:2] == [FIRST, SECOND]


# Change image


def test_an_image_change_re_renders_the_pin(pinned: PinWorld) -> None:
    assert pinned.patch(FIRST, status="approved").status_code == 200

    response = pinned.post(f"pins/{FIRST}/image", {"pattern": "artwork", "colour": "#1E40AF"})

    assert response.status_code == 200, response.text
    changed = response.json()
    assert (changed["pattern"], changed["status"]) == ("artwork", "pending")
    assert (changed["source"]["colour"], changed["media"]["render"]) == ("#1e40af", "done")
    with Image.open(pinned.workspace.root / changed["media"]["file"]) as image:
        red, green, blue = image.convert("RGB").getpixel((990, 1490))
    assert abs(red - 0x1E) + abs(green - 0x40) + abs(blue - 0xAF) < 12
    assert pinned.post(f"pins/{FIRST}/image", {"pattern": "mockup"}).status_code == 422


def test_options_list_the_listing_s_mockups_colours_variants_and_the_boards(
    pinned: PinWorld,
) -> None:
    pinned.own_board()
    pinned.store.put_seo(FIXTURE_LISTING, (variant("v1", used_at=PREPARE), variant("v2")))

    options = pinned.get(f"options/{FIRST}")

    [mockup] = options["mockups"]
    assert mockup["path"] == MOCKUP
    assert pinned.client.get(mockup["url"]).status_code == 200
    names = [colour["name"] for colour in options["colours"]]
    assert names[-3:] == ["Black", "White", "Cream"]
    assert (options["artwork"], options["boards"]) == (True, ["Hiking Shirts"])
    # Every stored variant, a used one too, so the versions list shows them all.
    used = {v["id"]: v["used_at"] is not None for v in options["variants"]}
    assert used == {"v1": True, "v2": False}


def test_shared_images_are_never_offered_as_mockups(built: PinWorld) -> None:
    shared = "common-media/size-guide.png"
    photo(built.workspace.root / shared)
    edit_listing(
        built.workspace.root, media=[shared, {"template": "flat-lay-01", "colour": "moss"}]
    )
    built.add()

    options = built.get(f"options/{FIRST}")
    added = built.add(ok=False, slot=2, mockup=shared)
    changed = built.post(f"pins/{FIRST}/image", {"pattern": "mockup", "mockup": shared})

    assert [mockup["path"] for mockup in options["mockups"]] == [MOCKUP]
    assert fields(added["errors"]) == ["mockup"]
    assert changed.status_code == 422


# Fill


def test_fill_makes_a_plain_mockup_pin_with_the_next_unused_variant_and_a_matching_board(
    built: PinWorld,
) -> None:
    for name in ("New Years Eve Shirts", "Funny Shirts"):
        built.own_board(name, f"b-{name}")
    built.store.put_seo(FIXTURE_LISTING, (variant("v1", "NYE 2027 Tee", "Ring it in."),))

    pin = _fill(built, 3)

    assert (pin["pattern"], pin["source"]["mockup"]) == ("mockup", MOCKUP)
    assert (pin["title"], pin["description"]) == ("NYE 2027 Tee", "Ring it in.")
    assert pin["variant_id"] == "v1"
    assert (pin["board"], pin["new_board"]) == ("New Years Eve Shirts", False)
    assert (pin["slot_at"], pin["media"]["render"]) == ("2026-12-30T20:00:00-05:00", "done")
    assert pin["link"] == f"https://naturallyinkedstudio.etsy.com/listing/{HIKE}"
    taken = built.post(f"weeks/{WEEK}/fill", {"slot": 3, "listing": PARK_TEE})
    assert taken.status_code == 422


def test_fill_falls_back_to_the_etsy_title_and_a_new_board_named_for_the_section(
    built: PinWorld,
) -> None:
    built.own_board("New Years Eve Shirts")

    pin = _fill(built, 5, PARK_TEE)

    assert (pin["title"], pin["description"]) == ("National Park Tee", "National Park Tee")
    assert pin["variant_id"] is None  # the Etsy title is no SEO variant (PR 12 replaces P3)
    assert built.store.seo(PARK_TEE) == ()
    assert (pin["board"], pin["new_board"]) == ("National Parks", True)


def test_fill_never_proposes_a_board_named_for_the_sandbox(
    built: PinWorld,
) -> None:
    built.own_board("New Years Eve Shirts")
    section = {"section": "Sandbox · National Parks", "renewal": "manual"}
    etsy = {**NATIONAL_PARK, **section, "description": {"lead": ""}}
    edit_listing(built.workspace.root, PARK_TEE, etsy=etsy)

    refused = built.post(f"weeks/{WEEK}/fill", {"slot": 5, "listing": PARK_TEE})

    assert refused.status_code == 422
    assert "are for the app's test boards" in refused.json()["detail"]


def test_fill_skips_a_used_variant_and_one_another_pin_of_the_listing_holds(
    built: PinWorld,
) -> None:
    """Variant ids are the listing's own: another listing's "v2" holds nothing of this one."""
    hikes = (variant("v1", used_at=PREPARE), variant("v2", "Hike 2"), variant("v3", "Hike 3"))
    built.store.put_seo(FIXTURE_LISTING, hikes)
    built.store.put_seo(PARK_TEE, (variant("v2", "Park 2"),))

    filled = [_fill(built, 2, PARK_TEE), _fill(built, 3), _fill(built, 4)]

    taken = [(pin["variant_id"], pin["title"]) for pin in filled]
    assert taken == [("v2", "Park 2"), ("v2", "Hike 2"), ("v3", "Hike 3")]


def test_each_week_s_eligible_listings_put_its_own_shortlist_first(built: PinWorld) -> None:
    running = PinWeek(id=date(2026, 12, 21), status="running", created_at=PREPARE)
    built.store.put_week(running)

    listings = built.get(f"weeks/{WEEK}/listings")
    others = built.get("weeks/2026-12-21/listings")

    names = {FIXTURE_LISTING, PARK_TEE}
    assert {listing["name"] for listing in listings} == names
    assert listings[0]["shortlisted"] is True
    assert listings[0]["reasons"]["seasonal"][0]["id"] == "new-years-eve"
    found = built.get(f"weeks/{WEEK}/listings", q="park")
    assert [listing["name"] for listing in found] == [PARK_TEE]
    assert {listing["name"] for listing in others} == names
    assert not any(listing["shortlisted"] for listing in others)
    assert built.client.get("/api/pinterest/weeks/2026-12-14/listings").status_code == 404
