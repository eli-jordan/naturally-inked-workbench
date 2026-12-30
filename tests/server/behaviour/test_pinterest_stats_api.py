"""``GET /api/pinterest/stats`` and each posted pin's numbers on the week routes (D2, ADR-0082;
interactions, *Pin stats*, *Pin details: stats*), from the numbers the app holds in memory."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.application.pinterest.live_stats import LiveStats
from etsy_listings.core.clients.pinterest import PinterestError
from etsy_listings.core.pinterest.model import PinMedia, PinWeek
from etsy_listings.core.pinterest.slots import EASTERN
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.clients import FakeClients
from tests.support.pinterest import make_pin
from tests.support.pinterest_stats import day, hold, sign_in


@pytest.fixture
def live(client: TestClient) -> LiveStats:
    found: LiveStats = client.app.state.services.live_stats  # type: ignore[attr-defined]  # -- TestClient types app as ASGIApp
    return found


@pytest.fixture
def today(live: LiveStats) -> date:
    return live.today()


def _put(workspace: Workspace, n: int, posted: date, **changes: Any) -> None:
    slot = datetime.combine(posted, time(12), EASTERN)
    week = posted - timedelta(days=posted.weekday())
    store = PinterestStore(workspace)
    created = datetime(2026, 1, 1, tzinfo=UTC)
    store.put_week(PinWeek(id=week, status="done", created_at=created, slots=(slot,)))
    media = PinMedia(file=f"m/{n}.jpg", render="done")
    given = {"status": "posted", "pinterest_id": f"id-{n}", "slot_at": slot, "media": media}
    store.put_pin(make_pin(n, week=week, **(given | changes)))


def _stats(client: TestClient, start: date, end: date) -> dict[str, Any]:
    params = {"from": start.isoformat(), "to": end.isoformat()}
    answer = client.get("/api/pinterest/stats", params=params)
    assert answer.status_code == 200, answer.text
    body: dict[str, Any] = answer.json()
    return body


def _shown(client: TestClient, posted: date) -> Any:
    """The numbers on the one pin of the week ``posted`` is in."""
    week = posted - timedelta(days=posted.weekday())
    [slot] = client.get(f"/api/pinterest/weeks/{week}").json()["slots"]
    return slot["pin"]["stats"]


def test_a_range_answers_its_tiles_bars_top_pins_and_pending_days(
    client: TestClient, workspace: Workspace, live: LiveStats, today: date
) -> None:
    posted = today - timedelta(days=5)
    _put(workspace, 1, posted)
    days = [
        day(posted, 4, impressions=100, saves=2),
        day(today, 1, impressions=9, pending=True),
    ]
    hold(workspace, live, {"id-1": days})

    stats = _stats(client, today - timedelta(days=6), today)

    tiles = {"pins": 1, "impressions": 109, "outbound_clicks": 5, "saves": 2}
    assert (stats["tiles"], stats["granularity"], len(stats["series"])) == (tiles, "day", 7)
    assert stats["series"][-1] == {
        "start": today.isoformat(),
        "app_made": 1,
        "scenes": 0,
        "videos": 0,
        "pending": True,
    }
    assert stats["pending_days"] == [today.isoformat()]
    [top] = stats["top"]
    assert top["clicks"] == 5
    assert top["image_url"].startswith("/api/pinterest/pins/")
    states = (stats["connected"], stats["loading"], stats["error"], stats["posted"])
    assert states == (True, False, None, True)


def test_a_range_starting_90_days_back_is_refused(client: TestClient, today: date) -> None:
    assert _stats(client, today - timedelta(days=89), today)["granularity"] == "week"

    start = (today - timedelta(days=90)).isoformat()
    params = {"from": start, "to": today.isoformat()}
    refused = client.get("/api/pinterest/stats", params=params)

    assert refused.status_code == 422
    assert "90 days" in refused.json()["detail"]


def test_the_first_read_loads_and_a_failed_one_says_why(
    client: TestClient,
    workspace: Workspace,
    fake_clients: FakeClients,
    live: LiveStats,
    today: date,
) -> None:
    _put(workspace, 1, today)
    empty = _stats(client, today, today)
    assert (empty["connected"], empty["loading"]) == (False, False)
    assert _shown(client, today) is None

    sign_in(workspace)
    loading = _stats(client, today, today)
    assert (loading["connected"], loading["loading"]) == (True, True)
    assert (loading["tiles"], loading["series"], loading["top"]) == (None, [], [])
    assert _shown(client, today)["state"] == "loading"
    assert client.get("/api/pinterest/connection").json()["stats_loading"] is True

    fake_clients.pinterest_production.fail(PinterestError("Pinterest is busy"))  # type: ignore[attr-defined]  # -- the default is FakePinterest
    live.read_if_due()

    failed = _stats(client, today, today)
    assert (failed["loading"], failed["error"]) == (False, "Pinterest is busy")
    assert _shown(client, today) is None


def test_no_pin_posted_in_90_days_is_told_apart_from_none_in_the_range(
    client: TestClient, workspace: Workspace, live: LiveStats, today: date
) -> None:
    _put(workspace, 1, today - timedelta(days=90))
    hold(workspace, live, {})
    assert _stats(client, today, today)["posted"] is False

    _put(workspace, 2, today - timedelta(days=89))
    assert _stats(client, today, today)["posted"] is True


def test_a_posted_pin_shows_its_90_day_totals(
    client: TestClient, workspace: Workspace, live: LiveStats, today: date
) -> None:
    posted, old = today - timedelta(days=30), today - timedelta(days=90)
    _put(workspace, 1, posted)
    _put(workspace, 2, old)
    counts = {"impressions": 600, "saves": 3, "pin_clicks": 8}
    hold(workspace, live, {"id-1": [day(posted, 4, **counts), day(today, 2, **counts)]})

    assert _shown(client, posted) == {
        "state": "ready",
        "impressions": 1200,
        "saves": 6,
        "pin_clicks": 16,
        "outbound_clicks": 6,
    }
    assert _shown(client, old)["state"] == "too_old"


def test_the_server_loads_the_file_as_it_starts_and_forget_empties_it(
    client: TestClient, workspace: Workspace, live: LiveStats, today: date
) -> None:
    _put(workspace, 1, today)
    hold(workspace, live, {"id-1": [day(today, 3)]})
    file = workspace.pinterest_stats_file().read_bytes()
    client.post("/api/pinterest/connection/forget")
    assert _stats(client, today, today)["tiles"] is None

    workspace.pinterest_stats_file().write_bytes(file)
    with client:  # runs the lifespan
        assert _stats(client, today, today)["tiles"]["outbound_clicks"] == 3
        read = client.get("/api/pinterest/connection").json()
    assert (read["stats_pins"], read["stats_read_at"] is not None) == (1, True)
