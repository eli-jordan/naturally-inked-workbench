"""A listing's Pinterest SEO variants (plan, PR 12; technical design, *The CLI*, *Data model*;
spec, *Wording*): the ``pinterest-seo`` skill reads and replaces them through
``naturally-inked-workbench pinterest seo``, against the real API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.pinterest.model import PinStatus, PinWeek

from tests.support.builders import FIXTURE_LISTING
from tests.support.pinterest import (
    PREPARE,
    WEEK,
    PinWorld,
    make_pin,
    missing,
    pin_id,
    pin_world,
    variant,
)


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    return pin_world(workspace_root, monkeypatch)


def _words(n: int, **changes: Any) -> dict[str, Any]:
    return {
        "title": f"Hiking Shirt for Trail Lovers {n}",
        "description": f"A retro mountain tee for hikers, take {n}.",
        "keywords": ["hiking shirt", "trail gift"],
        **changes,
    }


THREE = [_words(1), _words(2), _words(3)]


def _set(world: PinWorld, variants: list[dict[str, Any]], listing: str = FIXTURE_LISTING) -> Any:
    file = world.workspace.root / "seo.json"
    file.write_bytes(json.dumps({"variants": variants}).encode("utf-8"))
    return world.cli("seo", "set", listing, "--file", str(file))


def _pin(world: PinWorld, n: int, status: PinStatus, held: str) -> None:
    if world.store.week(WEEK) is None:
        world.store.put_week(PinWeek(id=WEEK, status="ready", created_at=PREPARE))
    world.store.put_pin(make_pin(n, status=status, variant_id=held))


def test_seo_set_replaces_the_listing_s_variants_and_seo_show_reads_them(world: PinWorld) -> None:
    world.store.put_seo(FIXTURE_LISTING, (variant("old", used_at=PREPARE),))

    result = _set(world, THREE)

    assert result.exit_code == 0, result.output
    answer = json.loads(result.stdout)
    assert (answer["ok"], answer["errors"]) == (True, [])
    stored = world.store.seo(FIXTURE_LISTING)
    assert [v.title for v in stored] == [words["title"] for words in THREE]
    assert all(v.used_at is None for v in stored)
    assert stored[0].keywords == ("hiking shirt", "trail gift")
    assert len({v.id for v in stored} | {"old"}) == 4  # fresh ids, never an old one again
    shown = world.agent("seo", "show", FIXTURE_LISTING)
    assert [v["id"] for v in shown["variants"]] == [v.id for v in stored]


@pytest.mark.parametrize(
    ("variants", "refused"),
    [
        (
            [
                _words(1, title="t" * 100, description="d" * 500),
                _words(2, title="t" * 101),
                _words(3, description="d" * 501),
            ],
            [("variants[2].title", "101"), ("variants[3].description", "501")],
        ),
        ([_words(1), _words(2)], [("variants", "2")]),
        ([_words(n) for n in range(1, 7)], [("variants", "6")]),
        ([_words(1, title=" "), _words(2), _words(3)], [("variants[1].title", "0")]),
    ],
    ids=["too long", "two", "six", "blank title"],
)
def test_seo_set_refuses_variants_that_don_t_fit_and_keeps_the_old_ones(
    world: PinWorld, variants: list[dict[str, Any]], refused: list[tuple[str, str]]
) -> None:
    old = (variant("old"),)
    world.store.put_seo(FIXTURE_LISTING, old)

    result = _set(world, variants)

    assert result.exit_code == 1
    answer = json.loads(result.stdout)
    assert answer["ok"] is False
    # Each message ends with how many there were.
    assert [(e["field"], e["message"].split()[-1]) for e in answer["errors"]] == refused
    assert world.store.seo(FIXTURE_LISTING) == old


def test_seo_refuses_a_listing_the_workspace_doesn_t_have(world: PinWorld) -> None:
    shown = world.cli("seo", "show", "no-such-listing")

    assert (shown.exit_code, _set(world, THREE, "no-such-listing").exit_code) == (1, 1)
    assert "no-such-listing" in shown.stderr


def test_seo_set_refuses_while_a_pin_not_yet_uploaded_holds_a_variant(world: PinWorld) -> None:
    """Replacing it would leave that pin no keywords and no checked version (plan, PR 12)."""
    held = (variant("v1"), variant("v2"), variant("v3"))
    world.store.put_seo(FIXTURE_LISTING, held)
    _pin(world, 1, "pending", "v1")
    _pin(world, 2, "skipped", "v2")
    _pin(world, 3, "approved", "v3")
    _pin(world, 4, "uploading", "v3")  # uploaded: its variant is used, free to replace
    _pin(world, 5, "removed", "v1")

    refused = _set(world, THREE)

    assert (refused.exit_code, refused.stdout) == (1, "")
    assert missing(refused.stderr, *map(pin_id, range(1, 6))) == [pin_id(4), pin_id(5)]
    assert world.store.seo(FIXTURE_LISTING) == held
    answer = world.client.put(f"/api/pinterest/seo/{FIXTURE_LISTING}", json={"variants": THREE})
    assert answer.status_code == 409
    assert pin_id(1) in answer.json()["detail"]


def test_seo_set_replaces_variants_only_uploaded_pins_hold(world: PinWorld) -> None:
    world.store.put_seo(FIXTURE_LISTING, (variant("v1", used_at=PREPARE),))
    uploaded: tuple[PinStatus, ...] = ("uploading", "scheduled", "posted", "dropped")
    for n, status in enumerate(uploaded, start=1):
        _pin(world, n, status, "v1")

    result = _set(world, THREE)

    assert result.exit_code == 0, result.output
    assert len(world.store.seo(FIXTURE_LISTING)) == 3
