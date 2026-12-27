"""Real queue, automatic masks, Save rebuild and CPU preview over HTTP."""

import base64
import time
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from PIL import Image

from etsy_listings.core.workspace import Workspace
from etsy_listings.core.workspace.template_state import template_state
from etsy_listings.server.api.app import create_app

from tests.support.marigold import PreparationRuntime, marigold_template

URL = "/api/templates/shirt"
STROKE = {"type": "stroke", "mode": "mask", "diameter_px": 24, "points": [[28, 28], [32, 32]]}
KINDS = pytest.mark.parametrize("kind", ["single", "colour-matrix", "multiple"])


@dataclass
class Shirt:
    """The `shirt` template's routes, with controlled predictions behind the real queue."""

    client: TestClient
    workspace: Workspace
    runtime: PreparationRuntime
    kind: str

    @property
    def mask_url(self) -> str:
        return f"{URL}/placements/left-shirt/mask" if self.kind == "multiple" else f"{URL}/mask"

    def status(self) -> dict:
        return self.client.get(f"{URL}/preparation").json()

    def config(self) -> dict:
        return self.client.get(f"{URL}/config").json()

    def saved(self) -> list[object]:
        """What a draft must leave as it is; the last job's own record settles after it is done."""
        status = self.status()
        return [status[key] for key in ("config_revision", "main_photo", "maps")]

    def submit(self, request_id: str, **action: object) -> Response:
        request = {
            "template": "shirt",
            "config_revision": self.status()["config_revision"],
            "request_id": request_id,
        }
        return self.client.post("/api/preparation/jobs", json=request | action)

    def settle(self) -> dict:
        """The status once the queue is idle, its last job done."""
        deadline = time.monotonic() + 20
        while (status := self.status())["active_job"]:
            assert time.monotonic() < deadline, "Controlled preparation did not finish"
            time.sleep(0.02)
        assert status["latest_job"]["phase"] == "completed", status
        return status

    def prepare(self) -> dict:
        submitted = self.submit("initial")
        assert submitted.status_code == 202, submitted.text
        return self.settle()

    def predictions(self) -> int:
        return sum(len(worker.calls) for worker in self.runtime.workers)

    def edits(self, *operations: dict) -> list[dict]:
        """The operations on every placement's mask."""
        placements = self.config().get("placements", [{"id": None}])
        return [{"placement_id": p["id"], "operations": operations} for p in placements]

    def save_mask(self, operation: dict) -> None:
        loaded = self.client.get(f"{URL}/config")
        saved = self.client.put(
            f"{URL}/config",
            headers={"If-Match": loaded.headers["etag"]},
            json={
                "request_id": operation["type"],
                "config": loaded.json(),
                "mask_edits": self.edits(operation)[:1],
            },
        )
        assert saved.status_code == 200, saved.text

    def draft(self, **changes: object) -> Response:
        """The editor's quick preview of unsaved changes."""
        revision = self.status()["config_revision"]
        body = {**self.config(), "design": "bundled-grid", "calibration_revision": revision}
        return self.client.post(f"{URL}/preview?scale=editor", json=body | changes)


@pytest.fixture
def shirt(workspace_root: Path, kind: str) -> Iterator[Shirt]:
    workspace, runtime = marigold_template(workspace_root, kind), PreparationRuntime()
    with TestClient(create_app(workspace, preparation_runtime=runtime)) as client:
        yield Shirt(client, workspace, runtime, kind)


def pixel(response: Response, at: tuple[int, int]) -> tuple[int, ...]:
    assert response.status_code == 200, response.text
    return Image.open(BytesIO(response.content)).convert("RGB").getpixel(at)


@KINDS
def test_mask_edits_save_undo_and_reset_without_predicting_again(shirt: Shirt) -> None:
    unprepared = shirt.client.get(f"{URL}/preparation")
    assert unprepared.headers["cache-control"] == "no-store"
    assert unprepared.json()["maps"]["state"] == "needs_preparation"
    ready = shirt.prepare()
    assert ready["maps"]["can_render"] is True
    assert all(item["mask_available"] for item in ready["placements"])
    assert ready["prepared_engine"] == "1.0.0"
    predictions = shirt.predictions()
    mask = shirt.mask_url
    automatic = shirt.client.get(mask, params={"source": "automatic"}).content

    shirt.save_mask(STROKE)
    assert pixel(shirt.client.get(mask), (30, 30)) == (0, 0, 0)
    history = shirt.client.get(f"{mask}-history")
    assert history.headers["cache-control"] == "no-store"
    assert history.json()["undo_count"] == 1
    assert base64.b64decode(history.json()["strokes"][0]["before"]) == automatic
    shirt.settle()

    shirt.save_mask({"type": "undo"})
    assert shirt.client.get(mask).content == automatic
    shirt.save_mask({"type": "reset"})
    assert shirt.settle()["maps"]["can_render"] is True

    colour = {"colour": "navy"} if shirt.kind == "colour-matrix" else {}
    body = {**shirt.config(), "design": "bundled-grid", **colour}
    preview = shirt.client.post(f"{URL}/preview", json=body)
    assert preview.status_code == 200, preview.text
    assert Image.open(BytesIO(preview.content)).size == (64, 64)
    assert shirt.predictions() == predictions


@KINDS
def test_a_changed_photo_needs_its_masks_reset_to_prepare_again(shirt: Shirt) -> None:
    shirt.prepare()
    predictions = shirt.predictions()
    state = template_state(shirt.workspace, "shirt").require()
    photo = shirt.workspace.template_main_photo("shirt", state)
    changed = Image.open(photo).convert("RGB")
    changed.putpixel((30, 30), (17, 23, 41))
    changed.save(photo)

    stale = shirt.status()
    assert stale["maps"]["reason"] == "photo_changed"
    assert not any(item["mask_available"] for item in stale["placements"])
    assert shirt.submit("ordinary").status_code == 409
    assert shirt.predictions() == predictions

    again = {"action": "prepare_again", "reset_masks_for_photo": True}
    recovery, retry = (shirt.submit("recovery", **again) for _ in range(2))
    assert (recovery.status_code, retry.status_code) == (202, 202)
    assert retry.json()["id"] == recovery.json()["id"]
    ready = shirt.settle()
    assert ready["maps"]["can_render"] is True
    assert all(item["mask_available"] for item in ready["placements"])
    assert len(shirt.client.get("/api/preparation/jobs").json()) == 2
    assert shirt.predictions() == predictions + 3


@pytest.mark.parametrize("kind", ["single", "multiple"])
def test_a_draft_shows_its_changes_and_saves_none(shirt: Shirt) -> None:
    shirt.prepare()
    saved = shirt.saved()
    white = BytesIO()
    Image.new("RGBA", (32, 32), "white").save(white, format="PNG")
    files = {"file": ("white.png", white.getvalue(), "image/png")}
    design = shirt.client.post("/api/designs", files=files).json()["id"]
    predictions, mask = shirt.predictions(), shirt.client.get(shirt.mask_url).content

    plain = shirt.draft(design=design)
    painted = shirt.draft(design=design, mask_edits=shirt.edits(STROKE))
    assert plain.headers["content-type"] == "image/webp"
    assert plain.headers["x-preview-quality"] == "interactive"
    assert "x-render-identity" not in plain.headers
    assert sum(pixel(plain, (32, 32))) > sum(pixel(painted, (32, 32))) + 200
    for operation in ("undo", "reset"):
        edits = shirt.edits(STROKE, {"type": operation})
        assert shirt.draft(design=design, mask_edits=edits).content == plain.content

    moved = shirt.config()
    for placement in moved.get("placements", [moved]):
        placement["bounding_box"][0]["x"] += 2
    adjusted = shirt.draft(design=design, **moved)
    assert adjusted.status_code == 200, adjusted.text
    assert adjusted.content != plain.content

    assert shirt.client.get(shirt.mask_url).content == mask
    assert shirt.saved() == saved
    assert shirt.predictions() == predictions


@pytest.mark.parametrize("kind", ["single"])
def test_a_draft_needs_the_saved_revision_and_the_kept_predictions(shirt: Shirt) -> None:
    shirt.prepare()
    unsaved = {**shirt.config(), "design": "bundled-grid", "mask_edits": shirt.edits(STROKE)}
    assert shirt.client.post(f"{URL}/preview", json=unsaved).status_code == 409
    assert shirt.draft(calibration_revision="stale").status_code == 409

    # Maps cached by a draft don't stand in for the predictions behind them.
    assert shirt.draft().status_code == 200
    shirt.workspace.preparation_prediction_current("shirt").unlink()
    assert shirt.draft().status_code == 409
    assert shirt.status()["maps"]["can_render"]


@pytest.mark.parametrize("kind", ["colour-matrix"])
def test_a_draft_in_another_colour_uses_that_colours_photo(shirt: Shirt) -> None:
    shirt.prepare()
    saved, predictions = shirt.saved(), shirt.predictions()

    colours = [pixel(shirt.draft(colour=c), (9, 32)) for c in ("navy", "ivory", "navy")]

    navy, ivory, navy_again = colours
    assert navy == navy_again
    assert max(navy[:2]) < 40 < 90 < navy[2]
    assert min(ivory) > 200
    assert shirt.saved() == saved
    assert shirt.predictions() == predictions

    Image.new("RGB", (65, 64), "navy").save(shirt.workspace.template_base_image("shirt", "navy"))
    mismatched = shirt.draft(colour="navy")
    assert mismatched.status_code == 409
    assert "dimensions" in mismatched.json()["detail"].lower()
