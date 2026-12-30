"""``pinterest.yaml`` over HTTP (technical design, *Configuration: pinterest.yaml*, *Review*'s
settings and occasions routes): defaults with no file, seeding on the first save, and saves
that keep the seller's comments (ADR-0055)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from httpx import Response

from etsy_listings.core.config.pinterest import SEEDED_OCCASIONS, Shares
from etsy_listings.core.pinterest.adjust import AutoValues, MixShares, write_auto
from etsy_listings.core.pinterest.model import PinWeek, ShortlistReasons
from etsy_listings.core.pinterest.scenes import use_scene
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest import WEEK, make_pin
from tests.support.pinterest_stats import day, hold


def test_with_no_file_the_settings_are_the_specs_defaults(
    client: TestClient, workspace_root: Path
) -> None:
    answer = client.get("/api/pinterest/settings")

    assert answer.status_code == 200, answer.text
    settings = answer.json()
    assert settings["revision"] == "absent"
    assert settings["schedule"]["pins_per_week"] == 7
    assert settings["schedule"]["post_at"] == "20:00"
    assert settings["balance"]["shares"] == {"seasonal": 60, "new": 20, "best": 20}
    assert settings["scenes"]["monthly_budget"] == 15
    assert not (workspace_root / "pinterest.yaml").exists()


def _save(client: TestClient, changes: dict[str, object]) -> Response:
    revision = client.get("/api/pinterest/settings").json()["revision"]
    return client.patch("/api/pinterest/settings", json=changes, headers={"If-Match": revision})


def _yaml(root: Path) -> dict[str, Any]:
    loaded = yaml.safe_load((root / "pinterest.yaml").read_bytes())
    assert isinstance(loaded, dict)
    return loaded


def test_the_first_save_writes_the_seeded_occasions_and_the_design_agent(
    client: TestClient, workspace_root: Path
) -> None:
    (workspace_root / "settings.yaml").write_bytes(
        b"custom_designs:\n  design_runs:\n    t3_project: shop-workspace\n"
        b"    provider: claudeAgent\n    model: claude-opus-5-5\n    options:\n"
        b"      effort: medium\n"
    )

    saved = _save(client, {"schedule": {"pins_per_week": 10}})

    assert saved.status_code == 200, saved.text
    assert saved.json()["schedule"]["pins_per_week"] == 10
    assert saved.json()["agent"] == {
        "t3_project": "shop-workspace",
        "provider": "claudeAgent",
        "model": "claude-opus-5-5",
        "options": {"effort": "medium"},
        "timeout_minutes": 60,
    }
    written = _yaml(workspace_root)
    assert written["schedule"]["pins_per_week"] == 10
    assert len(written["occasions"]) == len(SEEDED_OCCASIONS)
    assert written["occasions"][0]["name"] == "New Year's Eve"
    assert written["agent"]["provider"] == "claudeAgent"


def test_a_save_keeps_the_files_comments(client: TestClient, workspace_root: Path) -> None:
    before = (
        "# The shop's Pinterest settings.\n"
        "schedule:\n"
        "  pins_per_week: 7  # one a day\n"
        "  post_at: '20:00'\n"
        "occasions:\n"
        "  # Pi Day sells the geek shirts.\n"
        "  - id: pi-day\n"
        "    name: Pi Day\n"
        "    rule: {kind: fixed, month: 3, day: 14}\n"
        "    lead_days: 21  # three weeks\n"
    )
    (workspace_root / "pinterest.yaml").write_bytes(before.encode())

    saved = _save(client, {"schedule": {"post_at": "12:00"}})

    assert saved.status_code == 200, saved.text
    after = (workspace_root / "pinterest.yaml").read_text(encoding="utf-8")
    assert after == before.replace("20:00", "12:00")


@pytest.mark.parametrize(
    ("changes", "field", "why"),
    [
        (
            {"balance": {"auto": False, "shares": {"seasonal": 70, "new": 20, "best": 20}}},
            "balance.shares",
            "total 110%",
        ),
        # A second pin at the posting time.
        ({"schedule": {"post_at": "12:00"}}, "schedule.second_pin_at", "own time"),
    ],
)
def test_settings_that_don_t_fit_together_save_nothing(
    client: TestClient, workspace_root: Path, changes: dict[str, object], field: str, why: str
) -> None:
    saved = _save(client, changes)

    assert saved.status_code == 422, saved.text
    assert why in saved.json()["field_errors"][field]
    assert not (workspace_root / "pinterest.yaml").exists()


def test_a_save_against_an_old_revision_is_refused(client: TestClient) -> None:
    assert _save(client, {"scenes": {"monthly_budget": 20}}).status_code == 200

    stale = client.patch(
        "/api/pinterest/settings",
        json={"scenes": {"monthly_budget": 10}},
        headers={"If-Match": "absent"},
    )

    assert stale.status_code == 412, stale.text
    assert client.get("/api/pinterest/settings").json()["scenes"]["monthly_budget"] == 20


def test_the_settings_meter_the_month_s_ai_scenes(client: TestClient, workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    now = datetime.now(UTC)
    for _ in range(4):
        use_scene(workspace, now=now)

    scenes = client.get("/api/pinterest/settings").json()["scene_use"]

    assert (scenes["used"], scenes["left"]) == (4, 11)
    assert scenes["month"] == now.astimezone().strftime("%Y-%m")
    assert scenes["renews"].endswith("-01")


def test_the_settings_carry_auto_adjust_s_values_and_reasons(
    client: TestClient, workspace_root: Path
) -> None:
    assert client.get("/api/pinterest/settings").json()["automatic"] is None
    workspace = Workspace.discover(root_override=workspace_root)
    at = datetime(2026, 12, 28, 14, tzinfo=UTC)
    write_auto(
        workspace,
        AutoValues(
            at=at,
            shares=Shares(seasonal=55, new=25, best=20),
            mix=MixShares(app_made=57, scenes=29, videos=14),
        ),
    )
    _two_measured_pins(client, workspace, at - timedelta(days=3))
    _save(client, {"schedule": {"pins_per_week": 14}})

    automatic = client.get("/api/pinterest/settings").json()["automatic"]

    assert automatic["shares"] == {"seasonal": 55, "new": 25, "best": 20}
    assert automatic["balance_reason"] == (
        "New listings earned 3× the clicks of best sellers in 8 weeks"
    )
    # The mix's shares, as slots of this week's 14 pins.
    assert (automatic["scenes_per_week"], automatic["videos_per_week"]) == (4, 2)
    assert automatic["mix_reason"] == "Videos earned 3× the clicks of app-made pins in 8 weeks"
    assert automatic["at"].startswith("2026-12-28")

    client.post("/api/pinterest/connection/forget")
    forgotten = client.get("/api/pinterest/settings").json()["automatic"]
    assert forgotten["shares"] == automatic["shares"]
    assert "3×" not in forgotten["balance_reason"] + forgotten["mix_reason"]


def _two_measured_pins(client: TestClient, workspace: Workspace, posted: datetime) -> None:
    """A new listing's slideshow with 30 clicks and a best seller's mockup with 10."""
    store = PinterestStore(workspace)
    store.put_week(PinWeek(id=WEEK, status="done", created_at=posted))
    given = {"status": "posted", "slot_at": posted}
    new = ShortlistReasons(created_at=posted)
    best = ShortlistReasons(units_sold=3)
    store.put_pin(make_pin(1, reasons=new, pattern="video", pinterest_id="p-1", **given))
    store.put_pin(make_pin(2, reasons=best, pinterest_id="p-2", **given))
    live = client.app.state.services.live_stats  # type: ignore[attr-defined]  # -- TestClient types app as ASGIApp
    on = posted.date()
    hold(workspace, live, {"p-1": [day(on, 30)], "p-2": [day(on, 10)]})
