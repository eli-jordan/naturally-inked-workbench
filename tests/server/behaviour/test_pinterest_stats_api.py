"""``GET /api/pinterest/stats`` (technical design, *Read-back and stats*; interactions, *Pin
stats*): totals and a weekly clicks series for a range of whole weeks, from the read-backs'
snapshots. A snapshot holds a pin's counts to its ``range_end``, so a week's numbers are what
each pin gained since its snapshot before."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.pinterest.model import Pattern, PinMedia, PinStats, PinWeek
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest import make_pin

WEEK = date(2026, 11, 30)
SUNDAYS = [date(2026, 12, 6), date(2026, 12, 13), date(2026, 12, 20)]


def _pin(workspace: Workspace, n: int, pattern: Pattern, **read: tuple[int, int, int]) -> None:
    """Pin ``n`` of the week, with ``(clicks, impressions, saves)`` read to each of ``w1`` to
    ``w3``'s Sunday."""
    store = PinterestStore(workspace)
    store.put_week(PinWeek(id=WEEK, status="done", created_at=datetime(2026, 11, 28, tzinfo=UTC)))
    ends = {f"w{number}": sunday for number, sunday in enumerate(SUNDAYS, start=1)}
    stats = tuple(
        PinStats(
            read_at=datetime.combine(ends[week] + timedelta(days=1), time(9), UTC),
            range_end=ends[week],
            impressions=impressions,
            saves=saves,
            outbound_clicks=clicks,
        )
        for week, (clicks, impressions, saves) in read.items()
    )
    picture = f".state/pinterest/m/{n}.jpg"
    media = PinMedia(file=picture, cover=picture if pattern == "video" else None, render="done")
    pin = make_pin(n, week=WEEK, status="posted", pattern=pattern, media=media, stats=stats)
    store.put_pin(pin)


@pytest.fixture
def pins(workspace: Workspace) -> None:
    _pin(workspace, 1, "mockup", w1=(2, 100, 1), w2=(5, 250, 3))
    _pin(workspace, 2, "video", w2=(4, 80, 2), w3=(9, 90, 2))
    _pin(workspace, 3, "model", w3=(1, 10, 0))


def _stats(client: TestClient, start: str, end: str) -> dict[str, Any]:
    answer = client.get("/api/pinterest/stats", params={"from": start, "to": end})
    assert answer.status_code == 200, answer.text
    body: dict[str, Any] = answer.json()
    return body


def test_before_any_read_back_the_stats_say_so(client: TestClient) -> None:
    stats = _stats(client, "2026-12-01", "2026-12-27")

    assert (stats["read"], stats["outbound_clicks"]) == (False, 0)


@pytest.mark.usefixtures("pins")
def test_a_week_counts_what_each_pin_gained_since_its_last_snapshot(client: TestClient) -> None:
    stats = _stats(client, "2026-11-30", "2026-12-20")

    assert (stats["read"], stats["pins"], stats["outbound_clicks"]) == (True, 3, 15)
    assert (stats["impressions"], stats["saves"]) == (350, 5)
    weeks = [(w["start"], w["app_made"], w["scenes"], w["videos"]) for w in stats["weeks"]]
    assert weeks == [("2026-11-30", 2, 0, 0), ("2026-12-07", 3, 0, 4), ("2026-12-14", 0, 1, 5)]
    top = [(pin["id"], pin["clicks"]) for pin in stats["top"]]
    assert top == [(f"{WEEK}-2", 9), (f"{WEEK}-1", 5), (f"{WEEK}-3", 1)]
    assert stats["top"][0]["image_url"].startswith("/api/pinterest/pins/")


@pytest.mark.usefixtures("pins")
@pytest.mark.parametrize(
    ("start", "clicks", "weeks"),
    [
        ("2026-12-14", 6, 1),  # last week
        ("2026-12-07", 13, 2),
        ("2026-09-21", 15, 13),  # last 3 months
        ("2025-12-22", 15, 52),  # last year
    ],
)
def test_each_range_totals_its_own_weeks(
    client: TestClient, start: str, clicks: int, weeks: int
) -> None:
    stats = _stats(client, start, "2026-12-20")

    assert (stats["outbound_clicks"], len(stats["weeks"])) == (clicks, weeks)
    assert stats["weeks"][-1]["start"] == "2026-12-14"


def test_a_count_that_drops_adds_nothing(client: TestClient, workspace: Workspace) -> None:
    # An older pin's 4-week window loses its first clicks: its total can fall.
    _pin(workspace, 1, "mockup", w1=(6, 0, 0), w2=(4, 0, 0))

    assert _stats(client, "2026-12-07", "2026-12-13")["outbound_clicks"] == 0
