"""The simulator's pin weeks (plan, PR 5, P5; technical design, *Simulator and tests*): it starts
with a ready week seeded from its listings and rendered for real, so the review can be clicked
through, and it runs the pin-week jobs with a T3 client that records turns instead of starting
threads."""

from __future__ import annotations

import io
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from etsy_listings.core.application.follow_up_jobs import server_jobs
from etsy_listings.core.application.pinterest import live_stats
from etsy_listings.core.application.pinterest.auto_adjust import adjust_if_due
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.jobs import (
    BUILD_JOB,
    STATS_JOB,
    TURNS_JOB,
    PinterestPushes,
    pin_week_jobs,
)
from etsy_listings.core.application.pinterest.live_stats import LiveStats
from etsy_listings.core.application.pinterest.weeks import build_week
from etsy_listings.core.application.simulator.clients import simulator_clients
from etsy_listings.core.application.simulator.pin_week import RecordingT3, seed_sandbox_boards
from etsy_listings.core.application.simulator.state import RecordedTurn, SimulatorState
from etsy_listings.core.clients.etsy.fakes import FakeEtsyMarketClient, market_listing
from etsy_listings.core.clients.pinterest import Environment
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.pinterest.signals import refresh_signals
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.push.devices import DeviceStore
from etsy_listings.core.push.sender import RecordingSender
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app
from etsy_listings.server.api.simulator import SimulatorMode

from tests.support.builders import set_etsy_shop_id
from tests.support.cli_host import ScriptedCliHost
from tests.support.clients import FakeClients
from tests.support.listings import applied
from tests.support.pinterest import HIKE, MOCKUP, PREPARE, SHOP_ID, SynchronousPinRenders, photo

LABEL = (255, 0, 255)


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    set_etsy_shop_id(workspace_root, SHOP_ID)
    workspace = Workspace.discover(root_override=workspace_root)
    applied(workspace, etsy_listing_id=HIKE)
    mockup = workspace_root / MOCKUP
    mockup.parent.mkdir(parents=True, exist_ok=True)
    labelled = Image.new("RGB", (2048, 2048), (90, 110, 60))
    labelled.paste(LABEL, (60, 1873, 700, 1986))  # the colour name every template photo carries
    labelled.save(mockup)
    return workspace


def _simulator(workspace: Workspace, tmp_path: Path, **options: Any) -> TestClient:
    page = tmp_path / "simulator.html"
    page.write_text("<!doctype html>", encoding="utf-8")
    app = create_app(
        workspace,
        clients=FakeClients(cli_host=ScriptedCliHost(installed={})).factories(),
        simulator=SimulatorMode(base_url="http://localhost:8100", page=page, seed_pin_week=True),
        pin_renders=SynchronousPinRenders(workspace),
        **options,
    )
    return TestClient(app)


def _seeded(client: TestClient) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Next week, seeded for review, and its pins, a pin in every slot."""
    week: dict[str, Any] = client.get("/api/pinterest/weeks").json()[-1]
    pins = [slot["pin"] for slot in week["slots"]]
    assert None not in pins
    return week, pins


def _turns_at(workspace: Workspace, now: datetime) -> list[RecordedTurn]:
    """The turns recorded once the turns job has run at ``now``."""
    state = SimulatorState(workspace.root)
    clients = FakeClients(cli_host=ScriptedCliHost(installed={})).factories()
    pushes = PinterestPushes(DeviceStore(workspace), RecordingSender())
    connection = PinterestConnection(workspace, clients.pinterest)
    live = LiveStats(workspace, connection)
    t3 = RecordingT3(state)
    jobs = pin_week_jobs(workspace, clients, pushes, connection, live, clock=lambda: now, t3=t3)
    next(job.run for job in jobs if job.name == TURNS_JOB)()
    return list(state.read().pinterest_turns)


def test_the_simulator_starts_with_a_seeded_ready_week_rendered_for_real(
    workspace: Workspace, tmp_path: Path
) -> None:
    with _simulator(workspace, tmp_path) as client:
        week, pins = _seeded(client)

        assert (week["status"], len(pins)) == ("ready", 7)
        assert {"model", "flatlay", "mockup", "artwork"} <= {pin["pattern"] for pin in pins}
        assert sum(pin["new_board"] for pin in pins) == 1
        renders = [pin["media"]["render"] for pin in pins]
        assert (renders.count("failed"), renders.count("done")) == (1, 6)
        for pin in pins:
            if pin["media_url"] is not None:
                image = client.get(pin["media_url"])
                assert image.status_code == 200
                assert not _shows_label(image.content), pin["pattern"]
        # Each takes one of its listing's seeded variants, so the Details tab's versions list
        # has several to pick from (plan, PR 12).
        variants = client.get(f"/api/pinterest/options/{pins[0]['id']}").json()["variants"]
        assert len(variants) == 3
        chosen = next(v for v in variants if v["id"] == pins[0]["variant_id"])
        words = (pins[0]["title"], pins[0]["description"])
        assert (chosen["title"], chosen["description"]) == words


def test_a_pin_on_a_seeded_board_isn_t_held_when_approved(
    workspace: Workspace, tmp_path: Path
) -> None:
    with _simulator(workspace, tmp_path) as client:
        rendered = [p for p in _seeded(client)[1] if p["media"]["render"] == "done"]
        pin = next(p for p in rendered if not p["new_board"])
        client.patch(f"/api/pinterest/pins/{pin['id']}", json={"status": "approved"})
        [approved] = [p for p in _seeded(client)[1] if p["id"] == pin["id"]]
    with _simulator(workspace, tmp_path) as client:  # whose fake forgot its boards
        [later] = [p for p in _seeded(client)[1] if p["id"] == pin["id"]]

    for shown in (approved, later):
        assert (shown["status"], shown["posting"]) == ("approved", None)


def _shows_label(jpeg: bytes) -> bool:
    with Image.open(io.BytesIO(jpeg)) as image:
        pixels = image.convert("RGB").getdata()
        return any(r > 200 and g < 60 and b > 200 for r, g, b in pixels)


def test_a_listing_with_4_gallery_images_seeds_a_slideshow_with_its_cover(
    workspace: Workspace, tmp_path: Path
) -> None:
    for colour in ("black", "blue-jean", "ivory"):
        Image.new("RGB", (480, 480), (90, 110, 60)).save(
            workspace.render_file("take-a-hike", "flat-lay-01", colour)
        )

    with _simulator(workspace, tmp_path) as client:
        [video] = [pin for pin in _seeded(client)[1] if pin["pattern"] == "video"]
        assert video["media"]["render"] == "done", video["media"]["render_error"]
        assert client.get(video["media_url"]).headers["content-type"] == "video/mp4"
        assert client.get(video["cover_url"]).headers["content-type"] == "image/jpeg"


def test_four_posted_weeks_before_it_have_numbers_and_auto_adjust_s_values(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So Pin stats, Pin details' On Pinterest and Settings' automatic values can be clicked
    through and screenshotted (P2)."""
    monkeypatch.setattr(live_stats, "CALL_GAP_SECONDS", 0)
    with _simulator(workspace, tmp_path) as client:
        week = date.fromisoformat(client.get("/api/pinterest/weeks").json()[-1]["id"])
        live: LiveStats = client.app.state.services.live_stats  # type: ignore[attr-defined]  # -- TestClient types app as ASGIApp
        live.read_if_due()
        adjust_if_due(workspace, live)
        end = live.today()
        start = end - timedelta(days=89)
        stats = client.get(
            "/api/pinterest/stats", params={"from": start.isoformat(), "to": end.isoformat()}
        ).json()
        settings = client.get("/api/pinterest/settings").json()
        last = client.get(f"/api/pinterest/weeks/{(week - timedelta(weeks=2)).isoformat()}").json()

    assert stats["tiles"]["pins"] == 25
    assert stats["tiles"]["outbound_clicks"] > 0
    assert len(stats["pending_days"]) == 3
    assert stats["top"][0]["image_url"] is not None
    assert settings["automatic"] is not None
    posted = [slot["pin"] for slot in last["slots"] if slot["pin"] is not None]
    assert {pin["status"] for pin in posted} == {"posted"}
    assert all(pin["url"] and pin["stats"]["state"] == "ready" for pin in posted)


def test_this_week_shows_each_way_a_pin_s_time_can_pass(
    workspace: Workspace, tmp_path: Path
) -> None:
    """Posted with its link, "Didn't post" with Check again, and "Checking Pinterest…" (P2)."""
    with _simulator(workspace, tmp_path) as client:
        this_week = client.get("/api/pinterest/weeks").json()[0]
        posted, missed, checking = [slot["pin"] for slot in this_week["slots"]]
        again = client.post(f"/api/pinterest/pins/{missed['id']}/check").json()
        _turns_at(workspace, datetime.now(UTC))
        [now, _next] = client.get("/api/pinterest/weeks").json()

    assert (this_week["status"], this_week["didnt_post"]) == ("running", 1)
    assert posted["status"] == "posted"
    assert posted["url"].startswith("https://www.pinterest.com/pin/")
    assert missed["error"].startswith("Didn't post")
    assert (checking["status"], checking["error"]) == ("scheduled", None)
    assert datetime.fromisoformat(checking["slot_at"]) < datetime.now(UTC)
    assert (again["status"], again["checked_again_at"] is None) == ("scheduled", False)
    # The minute job keeps them so.
    assert [slot["pin"]["status"] for slot in now["slots"]] == ["posted", "scheduled", "scheduled"]


def test_this_week_shows_each_way_a_sandbox_test_can_go(
    workspace: Workspace, tmp_path: Path
) -> None:
    """Made, failed, and a slideshow skipped, while shadow posting runs (P2)."""
    for colour in ("black", "blue-jean", "ivory"):
        photo(workspace.render_file("take-a-hike", "flat-lay-01", colour))

    with _simulator(workspace, tmp_path) as client:
        pins = [slot["pin"] for slot in client.get("/api/pinterest/weeks").json()[0]["slots"]]
        until = client.get("/api/pinterest/connection").json()["sandbox_shadow_until"]
        _turns_at(workspace, datetime.now(UTC))
        after = client.get("/api/pinterest/weeks").json()

    assert [pin["sandbox"]["status"] for pin in pins] == ["made", "failed", "skipped"]
    assert pins[2]["pattern"] == "video"
    assert date.fromisoformat(until) >= date.fromisoformat(after[-1]["slots"][-1]["at"][:10])
    # The minute job adds nothing to them.
    assert [slot["pin"]["sandbox"] for slot in after[0]["slots"]] == [p["sandbox"] for p in pins]


def test_the_sandbox_keeps_its_boards_across_a_restart(workspace: Workspace) -> None:
    store = PinterestStore(workspace)
    store.put_sandbox_board("Sandbox · Trail Shirts", "sb-1", now=PREPARE)
    # From an earlier version: it would hold the pins of the account's board.
    store.put_sandbox_board("Trail Shirts", "sb-2", now=PREPARE)
    clients = simulator_clients(workspace.root, "http://localhost:8100")
    production, sandbox = (clients.pinterest(workspace, env) for env in Environment)

    assert isinstance(sandbox, FakePinterest)
    seed_sandbox_boards(workspace, sandbox)

    seeded = [(board.name, board.id) for board in sandbox.boards()]
    assert seeded == [("Sandbox · Trail Shirts", "sb-1")]
    # As Pinterest does, the account's own list has them too (D4).
    assert "sb-1" in {board.id for board in production.boards()}


def test_a_restart_keeps_the_seeded_week_as_it_is(workspace: Workspace, tmp_path: Path) -> None:
    with _simulator(workspace, tmp_path) as client:
        first, pins = _seeded(client)
        client.patch(f"/api/pinterest/pins/{pins[0]['id']}", json={"status": "skipped"})

    with _simulator(workspace, tmp_path) as client:
        again, pins = _seeded(client)

    assert (again["id"], pins[0]["status"]) == (first["id"], "skipped")


def test_the_simulator_runs_the_pin_week_jobs(workspace: Workspace, tmp_path: Path) -> None:
    client = _simulator(workspace, tmp_path, timed_jobs=server_jobs)
    jobs = client.app.state.services.scheduler.job_names  # type: ignore[attr-defined]  # -- TestClient types app as ASGIApp

    assert {BUILD_JOB, TURNS_JOB, STATS_JOB} <= jobs


def test_its_t3_records_a_week_s_turns_instead_of_starting_a_thread(
    workspace: Workspace,
) -> None:
    market = FakeEtsyMarketClient()
    created = int((PREPARE - timedelta(days=10)).timestamp())  # new, so it's shortlisted
    market.seed_listing(market_listing(HIKE, shop_id=SHOP_ID, original_creation_timestamp=created))
    refresh_signals(workspace, market, SHOP_ID, now=PREPARE)
    t3 = RecordingT3(SimulatorState(workspace.root))

    week = build_week(workspace, t3, now=PREPARE, refresh=lambda: None)
    sent = t3.send(week.thread_id if week else "", "Turn: remake")

    assert week is not None
    assert week.thread_id is not None
    assert sent.outcome == "started"
    [start, remake] = SimulatorState(workspace.root).read().pinterest_turns
    assert (start.thread, start.title) == (week.thread_id, "Pinterest pins · Dec 28 – Jan 3")
    assert "Turn: build" in start.message
    assert (remake.thread, remake.message) == (week.thread_id, "Turn: remake")


def test_the_seeded_week_s_approved_pins_get_a_recorded_post_turn(
    workspace: Workspace, tmp_path: Path
) -> None:
    with _simulator(workspace, tmp_path) as client:
        week, pins = _seeded(client)
        for pin in pins:
            ready = pin["media"]["render"] == "done" and pin["remaking"] is None
            if ready and pin["status"] == "pending":
                client.patch(f"/api/pinterest/pins/{pin['id']}", json={"status": "approved"})

    [turn] = _turns_at(workspace, datetime.now(UTC) + timedelta(minutes=11))

    assert turn.thread == week["thread_id"]
    assert "Turn: post" in turn.message
