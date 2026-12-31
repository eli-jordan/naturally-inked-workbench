"""AI scenes (plan, PR 10; technical design, *Review* ``remake``, *Media and rendering*, *The
scene budget*): the seller's remake sends a ``remake`` turn into the week's thread, the agent
answers with ``pin replace --image``, and every accepted scene uses one of the month's budget.
When none are left, ``mix.json`` gives the AI slots to app-made pins and AI patterns are
refused (P2). Nothing reaches Kittl (:class:`~tests.support.pinterest.PinWorld`).

The routes stamp the wall clock, so the budget is read at ``datetime.now``; the month change is
driven through the application with the test's own clock."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from etsy_listings.core.application.pinterest import weeks
from etsy_listings.core.application.pinterest.jobs import BUILD_JOB
from etsy_listings.core.pinterest.scenes import SceneBudget, scene_budget, use_scene

from tests.support.builders import FIXTURE_LISTING
from tests.support.pinterest import (
    MOCKUP,
    NYE,
    PREPARE,
    WEEK,
    PinWorld,
    SynchronousPinRenders,
    fields,
    missing,
    pin_id,
    pin_shop,
    variant,
)

PROMPT = {
    "setting": "a pine forest trail at golden hour",
    "person": "a hiker in her 30s, laughing",
    "props": "a trail map",
    "mood": "warm and candid",
}
TITLE, WORDS = "Hiking Shirt on the Trail", "Take a hike."
SCENE_PROMPT = "Setting: a pine forest trail\nPerson: a hiker\nProps: a map\nMood: warm"
PIN = pin_id(1)
FAILED = "A Pinterest remake needs you"


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    return pin_shop(workspace_root, monkeypatch)


@pytest.fixture
def built(world: PinWorld) -> PinWorld:
    world.run(BUILD_JOB)
    return world


@pytest.fixture
def pinned(built: PinWorld) -> PinWorld:
    """A built week whose first slot has a mockup pin."""
    built.add()
    return built


def _scene(world: PinWorld, size: tuple[int, int] = (1365, 2048)) -> str:
    path = world.workspace.root.parent / f"scene-{size[0]}x{size[1]}.png"
    Image.new("RGB", size, (200, 170, 120)).save(path)
    return str(path)


def _remake(world: PinWorld, pin: str = PIN, **body: Any) -> dict[str, Any]:
    response = world.post(f"pins/{pin}/remake", {"pattern": "model", **body})
    assert response.status_code == 200, response.text
    remade: dict[str, Any] = response.json()
    return remade


def _replace_with_scene(world: PinWorld, title: str = TITLE) -> dict[str, Any]:
    pin: dict[str, Any] = world.replace(
        PIN,
        pattern="model",
        image=_scene(world),
        prompt=SCENE_PROMPT,
        title=title,
        description=WORDS,
        board="Hiking Shirts",
        **{"new-board": "yes"},
    )["pin"]
    return pin


def _budget(world: PinWorld, now: datetime | None = None) -> SceneBudget:
    return scene_budget(world.workspace, 15, now=now or datetime.now(UTC))


def _use_all(world: PinWorld, now: datetime) -> None:
    for _ in range(15):
        use_scene(world.workspace, now=now)


# The budget


def test_mix_json_has_no_ai_slots_once_the_month_s_scenes_are_used(world: PinWorld) -> None:
    _use_all(world, PREPARE)

    world.run(BUILD_JOB)

    mix = world.run_file("mix.json")
    assert (mix["scenes"], mix["app_made"], mix["videos"], mix["scenes_left"]) == (0, 6, 1, 0)


def test_no_scene_can_be_added_or_remade_once_the_budget_is_used(pinned: PinWorld) -> None:
    _use_all(pinned, datetime.now(UTC))

    [added] = pinned.add(ok=False, slot=2, pattern="model", image=_scene(pinned), prompt="p")[
        "errors"
    ]
    remade = pinned.post(f"pins/{PIN}/remake", {"pattern": "model"})

    assert added["field"] == "pattern"
    assert "No AI scenes left" in added["message"]
    assert remade.status_code == 422
    assert "No AI scenes left" in remade.text
    assert pinned.sent() == []


# pin add and pin replace with a scene


def test_pin_add_takes_an_ai_scene_and_uses_one_of_the_budget(built: PinWorld) -> None:
    pin = built.add(pattern="model", image=_scene(built), prompt=SCENE_PROMPT)["pin"]

    assert (pin["pattern"], pin["source"]["prompt"]) == ("model", SCENE_PROMPT)
    assert pin["source"]["scene"].startswith(f".state/pinterest/{WEEK}/scenes/")
    assert pin["media"]["render"] == "done"
    assert _budget(built).used == 1


def test_a_scene_that_isn_t_2_3_is_refused_and_uses_nothing(built: PinWorld) -> None:
    square = _scene(built, (1000, 1000))

    refused = built.add(ok=False, pattern="flatlay", image=square, prompt="p")

    assert fields(refused["errors"]) == ["image"]
    assert "2:3" in refused["errors"][0]["message"]
    assert _budget(built).used == 0


def test_a_replaced_scene_uses_one_too_and_the_count_resets_with_the_month(
    pinned: PinWorld,
) -> None:
    last_of_month = datetime(2026, 12, 31, 22, 0).astimezone()
    stored = weeks.store_scene(
        pinned.workspace, WEEK, "kittl.png", Path(_scene(pinned)).read_bytes()
    )
    flat_lay = weeks.PinFields(
        pattern="flatlay",
        image=stored.scene,
        prompt=SCENE_PROMPT,
        title="Flat lay",
        description="A tee laid flat.",
        board="Hiking Shirts",
        new_board=True,
    )
    renders = SynchronousPinRenders(pinned.workspace)

    answer = weeks.replace_pin(pinned.workspace, renders, PIN, flat_lay, now=last_of_month)

    assert answer.ok, answer.errors
    assert _budget(pinned, last_of_month).used == 1
    assert _budget(pinned, datetime(2027, 1, 1, 9, 0).astimezone()).used == 0


# Remakes


def test_a_remake_sends_a_turn_with_the_pin_the_pattern_and_the_prompt(pinned: PinWorld) -> None:
    pin = _remake(pinned, prompt=PROMPT)

    assert (pin["remaking"]["pattern"], pin["listing_title"]) == ("model", NYE["title"])
    [turn] = pinned.sent()
    assert not missing(
        turn,
        "pinterest-week skill",
        "Turn: remake",
        f"Pin: {PIN}",
        "Pattern: model",
        "Setting: a pine forest trail at golden hour",
        "Person: a hiker in her 30s, laughing",
        "designs/take-a-hike.png",  # the print, Kittl's reference image
        f"naturally-inked-workbench pinterest pin replace {PIN}",
        f"turn failed --week {WEEK} --pin {PIN}",
    )


def test_an_approved_pin_goes_back_to_review_when_remade(pinned: PinWorld) -> None:
    assert pinned.patch(PIN, status="approved").is_success

    pin = _remake(pinned, pattern="flatlay")

    assert (pin["status"], pin["remaking"]["pattern"]) == ("pending", "flatlay")
    assert pinned.patch(PIN, status="approved").status_code == 422  # the new scene first


def test_two_remakes_queue_as_two_turns(pinned: PinWorld) -> None:
    pinned.add(slot=2)

    _remake(pinned, prompt=PROMPT)
    _remake(pinned, pin_id(2), pattern="flatlay")

    first, second = pinned.sent()
    assert f"Pin: {PIN}" in first
    assert f"Pin: {pin_id(2)}" in second
    assert len(pinned.store.remaking()) == 2
    assert _budget(pinned).left == 13
    assert pinned.get(f"options/{PIN}")["scenes_left"] == 13


def test_the_agent_s_new_scene_ends_the_remake_and_uses_one(pinned: PinWorld) -> None:
    _remake(pinned, prompt=PROMPT)

    pin = _replace_with_scene(pinned)

    assert (pin["status"], pin["remaking"], pin["pattern"]) == ("pending", None, "model")
    assert pin["history"] == [{"mockup": MOCKUP}]
    assert pin["shows_model"] is True
    assert (_budget(pinned).used, _budget(pinned).left) == (1, 14)


def test_a_remake_that_keeps_the_words_keeps_the_pin_s_seo_variant(built: PinWorld) -> None:
    """The remake turn's ``pin replace`` gives the pin's words but no ``--variant``: the same
    words are the same variant, so it is still marked used at upload (plan, PR 12)."""
    built.store.put_seo(FIXTURE_LISTING, (variant("v1", TITLE, WORDS),))
    built.add(title=TITLE, description=WORDS, variant="v1")
    _remake(built, prompt=PROMPT)

    assert _replace_with_scene(built)["variant_id"] == "v1"
    reworded = _replace_with_scene(built, "My Own Title")
    assert (reworded["title"], reworded["variant_id"]) == ("My Own Title", None)


def test_turn_failed_for_a_pin_ends_its_remake_and_tells_the_seller(pinned: PinWorld) -> None:
    _remake(pinned)

    pinned.ends("turn", "failed", "--pin", PIN, "--reason", "Kittl warped the print twice")

    assert pinned.pin(PIN).remaking is None
    [push] = pinned.pushes
    assert (push.title, push.body) == (FAILED, "Kittl warped the print twice")
    assert push.path == f"/pinterest/pin/{PIN}"


def test_a_remake_past_its_deadline_ends_and_tells_the_seller(pinned: PinWorld) -> None:
    _remake(pinned)
    remaking = pinned.pin(PIN).remaking
    assert remaking is not None
    assert remaking.deadline is not None

    pinned.run(at=remaking.deadline + timedelta(minutes=1))

    assert pinned.pin(PIN).remaking is None
    assert [p.path for p in pinned.pushes if p.title == FAILED] == [f"/pinterest/pin/{PIN}"]
