"""The pin render queue's worker runs for the server's lifespan (technical design, *Media and
rendering*): a pin queued while the server runs is rendered, and once it has stopped nothing more
is."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from etsy_listings.core.application.pinterest.renders import PinRenders
from etsy_listings.core.pinterest.model import ArtworkSource, PinWeek
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app

from tests.support.pinterest import WEEK, make_pin, pin_id

ARTWORK = ArtworkSource(artwork="designs/take-a-hike.png", colour="#2f4f2f")


def test_the_render_queue_runs_while_the_server_does(workspace_root: Path) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    store = PinterestStore(workspace)
    store.put_week(PinWeek(id=WEEK, status="building", created_at=datetime.now(UTC)))
    app = create_app(workspace)
    renders: PinRenders = app.state.services.pin_renders

    for n in (1, 2):
        store.put_pin(make_pin(n, pattern="artwork", source=ARTWORK))

    with TestClient(app):
        renders.submit(pin_id(1))
        assert renders.wait_idle(timeout=30)
    renders.submit(pin_id(2))

    assert renders.wait_idle(timeout=1)
    assert [p.media.render for p in store.pins(WEEK)] == ["done", "pending"]
