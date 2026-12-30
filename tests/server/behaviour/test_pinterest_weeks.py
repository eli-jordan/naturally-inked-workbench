"""Pin weeks and their agent (plan, PR 4; technical design, *Building a pin week*, *The CLI*,
*Timeout*, *Notifications*): the build job writes the run folder and starts the week's T3
thread, and the agent fills the week (:class:`~tests.support.pinterest.PinWorld`)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.application.follow_up_jobs import server_jobs
from etsy_listings.core.application.pinterest.jobs import BUILD_JOB, TURNS_JOB
from etsy_listings.core.clients.etsy.fakes import FakeEtsyMarketClient, market_listing
from etsy_listings.core.config.pinterest import Shares
from etsy_listings.core.pinterest.adjust import AutoValues, MixShares, write_auto
from etsy_listings.core.pinterest.model import Board, Pattern, PinWeek
from etsy_listings.core.push.sender import RecordingSender
from etsy_listings.server.api.app import create_app

from tests.support.builders import FIXTURE_LISTING
from tests.support.cli_host import ScriptedCliHost
from tests.support.pinterest import (
    HIKE,
    MOCKUP,
    PARK,
    PARK_TEE,
    PREPARE,
    SHOP_ID,
    WEEK,
    PinWorld,
    fields,
    make_pin,
    missing,
    photo,
    pin_id,
    pin_shop,
    variant,
)
from tests.support.pinterest_stats import day, hold
from tests.support.t3 import THREAD


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    return pin_shop(workspace_root, monkeypatch)


@pytest.fixture
def built(world: PinWorld) -> PinWorld:
    world.run(BUILD_JOB)
    return world


def _entry(world: PinWorld) -> dict[str, Any]:
    """The fixture listing in the week's ``shortlist.json``."""
    entries = world.run_file("shortlist.json")["entries"]
    [entry] = [e for e in entries if e["listing_name"] == FIXTURE_LISTING]
    found: dict[str, Any] = entry
    return found


# Building the week


def test_the_build_waits_for_the_prepare_time_and_starts_one_thread(world: PinWorld) -> None:
    world.run(BUILD_JOB, at=PREPARE - timedelta(minutes=1))
    assert world.starts == []

    world.run(BUILD_JOB, at=PREPARE)
    world.run(BUILD_JOB, at=PREPARE + timedelta(minutes=5))

    [argv] = world.starts
    assert argv[3] == "shop-workspace"
    assert argv[argv.index("--title") + 1] == "Pinterest pins · Dec 28 – Jan 3"
    assert argv[argv.index("--provider") + 1] == "claudeAgent"
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5"
    assert "effort=medium" in argv
    week = world.week
    assert (week.status, week.thread_id, len(week.slots)) == ("building", THREAD, 7)
    assert week.turn is not None
    assert (week.turn.kind, week.turn.deadline) == ("build", PREPARE + timedelta(minutes=60))
    # The signals cache was empty, so the build read Etsy before the shortlist.
    assert world.market.count("shop_active_listings") == 1
    assert FIXTURE_LISTING in {entry.listing_name for entry in week.shortlist.entries}


def test_the_brief_and_the_run_files(built: PinWorld) -> None:
    brief = (built.run_folder / "brief.txt").read_text(encoding="utf-8")
    # The thread joins the seller's Pinterest group first, as an order's joins Etsy Orders.
    assert brief.startswith("First, unless this thread is already grouped, call `t3_thread_group`")
    assert not missing(
        brief,
        '"name":"Listings • Pinterest"',
        "pinterest-week skill",
        "Turn: build",
        f"Week: {WEEK}",
        str(built.run_folder),
        "etsy-listings pinterest week ready",
    )
    [sent] = [c.input_text for c in built.host.run_calls if c.argv[1:3] == ["thread", "start"]]
    assert sent is not None
    assert sent.startswith(brief)
    # The skill files, which the workspace doesn't link: the week's, and the SEO one it calls.
    hosted = sent.removeprefix(brief).replace("\\", "/")
    assert not missing(hosted, "skills/pinterest-week/SKILL.md", "skills/pinterest-seo/SKILL.md")

    entry = _entry(built)
    assert (entry["etsy_id"], entry["taken_as"]) == (HIKE, "seasonal")
    assert (entry["mockups"], entry["design"]) == ([MOCKUP], "designs/take-a-hike.png")
    assert entry["pinterest"] == "unknown"
    # No variants yet: the agent runs pinterest-seo.
    assert (entry["variants"], entry["needs_variants"]) == ([], True)
    assert built.run_file("boards.json") == []
    mix = built.run_file("mix.json")
    # At 7 a week the mix's default 2 AI scenes, from 15 left this month, and 1 video.
    assert (mix["app_made"], mix["scenes"], mix["videos"], mix["scenes_left"]) == (4, 2, 1, 15)
    assert mix["rankings"] == {"app_made": "unknown", "scenes": "unknown", "videos": "unknown"}
    assert len(mix["slots"]) == 7


def _seed_ranked_history(world: PinWorld) -> tuple[str, ...]:
    """Three listings across three pin types, 5 weeks old (past rest, inside the 8-week window),
    with distinctive LiveStats numbers and board metadata that must not reach the agent."""
    world.store.put_board(
        Board(
            name="Hiking Shirts",
            id="b-77123",
            url="https://www.pinterest.com/shop/hiking-shirts/",
            pin_count=88421,
            seen_at=PREPARE - timedelta(days=2),
        )
    )
    world.store.put_board(Board(name="Camping Shirts", id="b-77124", pin_count=55192))
    own = {"b-77123": "Hiking Shirts", "b-77124": "Camping Shirts"}
    world.store.put_own_boards(own, now=PREPARE)
    earlier = date(2026, 11, 16)
    world.store.put_week(
        PinWeek(id=earlier, status="done", created_at=PREPARE - timedelta(days=40))
    )
    slot = PREPARE - timedelta(days=35)
    groups: list[tuple[str, Pattern, tuple[int, int, int, int]]] = [
        (FIXTURE_LISTING, "mockup", (7319, 91827, 6431, 5129)),
        ("camp-tee", "video", (3851, 72911, 5103, 4091)),
        (PARK_TEE, "model", (1237, 84113, 4217, 3917)),
    ]
    stats_days = {}
    seq = 0
    for listing, pattern, (clicks, impressions, saves, pin_clicks) in groups:
        for _ in range(3):
            seq += 1
            pid = f"p-live-{seq}"
            world.store.put_pin(
                make_pin(
                    seq,
                    week=earlier,
                    listing_name=listing,
                    status="posted",
                    pattern=pattern,
                    pinterest_id=pid,
                    slot_at=slot,
                )
            )
            stats_days[pid] = [
                day(
                    date(2026, 11, 25),
                    clicks,
                    impressions=impressions,
                    saves=saves,
                    pin_clicks=pin_clicks,
                )
            ]
    hold(world.workspace, world.live, stats_days)
    return (
        *(str(n) for _, _, nums in groups for n in nums),
        "88421",
        "55192",
        "b-77123",
        "https://www.pinterest.com/shop/hiking-shirts/",
        "pin_count",
        "impressions",
        "outbound_clicks",
    )


def test_the_run_folder_carries_rankings_and_board_names_without_pinterest_numbers(
    world: PinWorld,
) -> None:
    """D3, ADR-0082: the agent receives rankings and board names, never numbers from LiveStats."""
    created = int((PREPARE - timedelta(days=10)).timestamp())
    world.market.seed_listing(
        market_listing(PARK, shop_id=SHOP_ID, original_creation_timestamp=created)
    )
    forbidden = _seed_ranked_history(world)

    world.run(BUILD_JOB)

    by_listing = {
        entry["listing_name"]: entry["pinterest"]
        for entry in world.run_file("shortlist.json")["entries"]
    }
    assert (by_listing[FIXTURE_LISTING], by_listing[PARK_TEE]) == ("strong", "weak")
    assert world.run_file("mix.json")["rankings"] == {
        "app_made": "strong",
        "scenes": "weak",
        "videos": "average",
    }
    assert world.run_file("boards.json") == ["Camping Shirts", "Hiking Shirts"]

    [sent] = [
        c.input_text or "" for c in world.host.run_calls if c.argv[1:3] == ["thread", "start"]
    ]
    run_texts = [
        path.read_text(encoding="utf-8")
        for path in sorted(world.run_folder.rglob("*"))
        if path.is_file()
    ]
    everything = "\n".join([*run_texts, sent])
    for leaked in forbidden:
        assert leaked not in everything


@pytest.mark.parametrize(("switch", "mix"), [("true", (2, 1, 4)), ("false", (4, 2, 1))])
def test_the_build_takes_auto_adjust_s_mix_while_auto_is_on(
    world: PinWorld, switch: str, mix: tuple[int, int, int]
) -> None:
    """After a read-back the automatic mix replaces the hand-set one (technical design,
    *Auto-adjust*); with auto-adjust off the hand-set one stays."""
    write_auto(
        world.workspace,
        AutoValues(
            at=PREPARE - timedelta(days=5),
            clicks=40,
            shares=Shares(seasonal=10, new=20, best=70),
            balance_reason="Best sellers earned 4× the clicks of seasonal pins in 8 weeks",
            mix=MixShares(app_made=30, scenes=10, videos=60),
            mix_reason="Videos earned 3× the clicks of app-made pins in 8 weeks",
        ),
    )
    with (world.workspace.root / "pinterest.yaml").open("ab") as file:
        file.write(f"mix:\n  auto: {switch}\n".encode())

    world.run(BUILD_JOB)

    found = world.run_file("mix.json")
    assert (found["app_made"], found["scenes"], found["videos"]) == mix


USED = PREPARE - timedelta(days=30)


@pytest.mark.parametrize(("v2_used_at", "offered"), [(None, ["v2"]), (USED, [])])
def test_the_shortlist_offers_unused_variants_and_flags_a_listing_with_none_left(
    world: PinWorld, v2_used_at: datetime | None, offered: list[str]
) -> None:
    """A variant used at upload is never offered again; a listing whose variants are all used
    is reported as needing new ones (plan, PR 12)."""
    variants = (variant("v1", used_at=USED), variant("v2", used_at=v2_used_at))
    world.store.put_seo(FIXTURE_LISTING, variants)

    world.run(BUILD_JOB)

    entry = _entry(world)
    assert [v["id"] for v in entry["variants"]] == offered
    assert entry["needs_variants"] is (offered == [])


def test_a_build_with_nothing_to_pin_or_no_thread_leaves_no_week_so_the_next_tries_again(
    world: PinWorld,
) -> None:
    host, market = world.host, world.market
    world.market = FakeEtsyMarketClient()  # no active listings: nothing is eligible
    world.run(BUILD_JOB)
    assert (world.starts, world.store.week(WEEK)) == ([], None)

    world.host, world.market = ScriptedCliHost(installed={}), market
    world.run(BUILD_JOB)
    assert world.store.week(WEEK) is None

    world.host = host
    world.run(BUILD_JOB)
    assert world.week.status == "building"


def test_the_week_jobs_run_with_the_server_s_jobs(world: PinWorld) -> None:
    live = create_app(world.workspace, timed_jobs=server_jobs, push_sender=RecordingSender())

    assert {BUILD_JOB, TURNS_JOB} <= live.state.services.scheduler.job_names


# pin add and pin replace


def test_pin_add_fills_a_slot_and_renders_its_image(built: PinWorld) -> None:
    answer = built.add()

    assert (answer["errors"], answer["render_errors"]) == ([], [])
    pin = answer["pin"]
    assert (pin["id"], pin["status"]) == (pin_id(1), "pending")
    assert (pin["listing_name"], pin["media"]["render"]) == (FIXTURE_LISTING, "done")
    assert pin["slot_at"] == "2026-12-28T20:00:00-05:00"
    assert pin["link"] == f"https://naturallyinkedstudio.etsy.com/listing/{HIKE}"
    assert (pin["board"], pin["new_board"]) == ("New Years Eve Shirts", True)
    assert pin["reasons"]["seasonal"][0]["id"] == "new-years-eve"
    # Wording given without --variant is the agent's own: no SEO variant (PR 12 replaces P3).
    assert pin["variant_id"] is None
    assert built.store.seo(FIXTURE_LISTING) == ()


def test_pin_add_takes_an_unused_variant_and_refuses_a_used_one(built: PinWorld) -> None:
    built.store.put_seo(FIXTURE_LISTING, (variant("used", used_at=PREPARE), variant("fresh")))

    [refused] = built.add(variant="used", ok=False)["errors"]

    assert refused["field"] == "variant"
    assert "used" in refused["message"]
    assert built.add(variant="fresh")["pin"]["variant_id"] == "fresh"


def test_pin_add_returns_every_refusal_at_once(built: PinWorld) -> None:
    built.own_board("New Years Eve Shirts")
    built.add(ok=False)
    built.add(**{"new-board": ""})

    taken = built.add(
        ok=False,
        listing="no-such-listing",
        mockup=".cache/renders/take-a-hike/flat-lay-01/black.png",
        title="t" * 101,
        description="d" * 501,
    )
    photo(built.workspace.root / "elsewhere.png")
    not_its_gallery = built.add(
        ok=False, slot=2, mockup="elsewhere.png", board="Party Shirts", **{"new-board": ""}
    )

    every = ["description", "listing", "mockup", "new_board", "slot", "title"]
    assert sorted(fields(taken["errors"])) == every
    assert fields(not_its_gallery["errors"]) == ["mockup", "new_board"]


def test_a_render_error_comes_back_on_the_agent_s_next_call(built: PinWorld) -> None:
    (built.workspace.root / MOCKUP).write_bytes(b"not an image")
    built.add()

    [failed] = built.ends("week", "ready")["render_errors"]

    assert failed["pin"] == pin_id(1)
    assert failed["error"]


def test_pin_replace_keeps_the_slot_and_returns_the_pin_to_pending(built: PinWorld) -> None:
    built.add()

    pin = built.replace(
        pin_id(1),
        pattern="artwork",
        colour="#1d3b2a",
        title="Retro Hiking Shirt",
        description="Take a hike.",
        board="New Years Eve Shirts",
        **{"new-board": "yes"},
    )["pin"]

    assert (pin["id"], pin["status"]) == (pin_id(1), "pending")
    assert pin["slot_at"] == "2026-12-28T20:00:00-05:00"
    assert pin["source"] == {"artwork": "designs/take-a-hike.png", "colour": "#1d3b2a"}
    assert pin["history"] == [{"mockup": MOCKUP}]
    assert pin["media"]["render"] == "done"


# Ending the build


def test_week_ready_marks_the_week_ready_and_pushes_once(built: PinWorld) -> None:
    built.add()

    built.ends("week", "ready")
    built.ends("week", "ready")

    week = built.week
    assert (week.status, week.timed_out, week.turn) == ("ready", False, None)
    [push] = built.pushes
    assert (push.body, push.path) == ("Next week's 1 pin is ready", "/pinterest")


def test_the_build_timeout_marks_the_week_ready_with_the_days_left_to_fill(
    built: PinWorld,
) -> None:
    built.add()
    built.add(slot=2)

    built.run(at=PREPARE + timedelta(minutes=59))
    assert built.pushes == []
    built.run(at=PREPARE + timedelta(minutes=60))
    built.run()
    built.ends("week", "ready")  # late, and accepted

    assert (built.week.status, built.week.timed_out) == ("ready", True)
    [push] = built.pushes
    assert (push.body, push.path) == ("2 of 7 pins ready, 5 days to fill", "/pinterest")


def test_turn_failed_pushes_the_agent_s_reason(built: PinWorld) -> None:
    built.ends("turn", "failed", "--reason", "Chrome is signed out")

    [push] = built.pushes
    assert (push.body, push.path) == ("Chrome is signed out", "/pinterest")


def test_pinterest_pushes_follow_their_notification_switch(built: PinWorld) -> None:
    (built.workspace.root / "settings.yaml").write_bytes(b"notifications:\n  pinterest: false\n")

    built.ends("week", "ready")

    assert built.pushes == []


def test_a_week_the_app_never_built_is_refused(world: PinWorld) -> None:
    result = world.cli("week", "ready", "--week", WEEK.isoformat())

    assert result.exit_code == 1
    assert "2026-12-28" in result.output
