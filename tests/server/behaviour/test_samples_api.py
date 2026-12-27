"""A custom listing's samples through ``/api/listings/{name}/samples`` (interactions,
*Samples*; customizable designs plan, PR 19): pretend orders kept in the listing's
``samples/`` folder, each answering the current questions, and the ``samples`` design run
that makes their proofs."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from etsy_listings.core.orders.runs import load_run, save_run
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.custom_order import PHOTO, Api, custom_shop
from tests.support.t3 import key_design

NAME = {"id": "name", "type": "text", "label": "Name", "max_length": 12, "fills": "name"}
SIZE = {
    "id": "size",
    "type": "choice",
    "label": "Badge",
    "options": ["Round", "Oval"],
    "fills": "shape",
}


def _photo(kind: str = "JPEG") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), "#a07040").save(buffer, kind)
    return buffer.getvalue()


@dataclass(frozen=True)
class Samples:
    """The fixture listing's samples: over the API, and in its folder."""

    workspace: Workspace
    api: Api

    @property
    def folder(self) -> Path:
        return self.workspace.listing_dir(LISTING) / "samples"

    def save(
        self, label: str = "Golden", photo: bytes | None = None, **answers: str
    ) -> list[dict[str, Any]]:
        """A new sample, whose photo is a JPEG unless one is given."""
        return self._send("POST", "", photo or _photo(), label=label, **answers)

    def change(self, sample: str, **answers: str) -> None:
        self._send("PUT", f"/{sample}", None, label="Golden", **answers)

    def _send(
        self, method: str, path: str, photo: bytes | None, *, label: str, **answers: str
    ) -> list[dict[str, Any]]:
        files = {"photo": ("biscuit.jpg", photo, "image/jpeg")} if photo else None
        data = {"label": label, "answers": json.dumps(answers)}
        status = 201 if method == "POST" else 200
        return self.api.ask(method, path, status, data=data, files=files)["samples"]

    def all(self) -> list[dict[str, Any]]:
        return self.api.get()["samples"]

    def generate(self, status: int = 201, **body: str) -> dict[str, Any]:
        return self.api.post("/runs", body, status)

    def running(self) -> str:
        """A samples run whose agent is at work."""
        run = self.generate()["run"]["id"]
        record = load_run(self.workspace, run)
        save_run(self.workspace, record.model_copy(update={"state": "running"}))
        return run

    def proof(self, run: str, status: int, **data: str) -> None:
        """The agent saves a design for the sample ``data`` names."""
        self.api.ask(
            "POST",
            f"/api/design-runs/{run}/versions",
            status,
            files={"image": ("design.png", key_design(), "image/png")},
            data={"model": "gpt-image-2", "verdict": "Likeness close", **data},
        )


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    proofs = [{"model": "nano-banana-2.1"}, {"model": "gpt-image-2"}]
    return custom_shop(workspace_root, questions=[PHOTO, NAME, SIZE], proofs=proofs)


@pytest.fixture
def samples(workspace: Workspace, client: TestClient) -> Samples:
    return Samples(workspace, Api(client, f"/api/listings/{LISTING}/samples"))


def test_a_saved_sample_keeps_its_answers_and_photo_beside_listing_yaml(samples: Samples) -> None:
    [sample] = samples.save("Golden, BISCUIT", name="BISCUIT", size="Oval")

    assert (sample["id"], sample["label"], sample["proofs"]) == ("s1", "Golden, BISCUIT", [])
    assert sample["answers"] == {"photo": "photo.jpg", "name": "BISCUIT", "size": "Oval"}
    folder = samples.folder / "s1"
    assert (folder / "photo.jpg").read_bytes()[:2] == b"\xff\xd8"
    assert json.loads((folder / "sample.json").read_bytes())["label"] == "Golden, BISCUIT"
    assert samples.all() == [sample]


def test_removing_a_sample_deletes_its_folder(samples: Samples) -> None:
    samples.save()
    samples.save("Second")

    left = samples.api.ask("DELETE", "/s1")["samples"]

    assert [sample["id"] for sample in left] == ["s2"]
    assert not (samples.folder / "s1").exists()


@pytest.mark.parametrize(("kind", "kept"), [("JPEG", "photo.jpg"), ("WEBP", "photo.png")])
def test_a_sample_s_photo_can_be_shown_and_is_not_the_listing_s_media(
    samples: Samples, kind: str, kept: str
) -> None:
    [sample] = samples.save(photo=_photo(kind))

    assert sample["answers"]["photo"] == kept
    served = samples.api.client.get(f"/api/files/listings/{LISTING}/samples%2Fs1%2F{kept}")
    assert served.status_code == 200
    media = samples.api.get(f"/api/listings/{LISTING}/media-files")
    assert not [file for file in media if file["ref"].startswith("./samples/")]


def test_generate_queues_one_samples_run_with_the_spend_cap(samples: Samples) -> None:
    samples.save(name="BISCUIT")
    samples.save("Frenchie, no name")

    run = samples.generate(max_spend="0.45")["run"]

    assert (run["job"], run["state"]) == ("samples", "queued")
    folder = samples.folder / "runs" / run["id"]
    brief = (folder / "brief.txt").read_text(encoding="utf-8")
    assert "Job: samples" in brief
    assert f"Run: {run['id']}" in brief
    budget = json.loads((folder / "budget.json").read_bytes())
    assert (budget["max_spend"], budget["max_versions"]) == (0.45, 4)
    assert budget["allowed_models"] == ["nano-banana-2.1", "gpt-image-2"]
    # A second Generate while the first is queued is refused.
    samples.generate(status=409)


def test_the_agent_reads_the_samples_and_saves_a_proof_per_sample(samples: Samples) -> None:
    samples.save(name="BISCUIT")
    run = samples.running()

    found = samples.api.get(f"/api/design-runs/{run}/context")
    samples.proof(run, 201, sample="s1")
    samples.proof(run, 422)

    assert found["order"] is None
    assert found["samples"][0]["answers"]["name"] == "BISCUIT"
    [sample] = samples.all()
    assert [(proof["id"], proof["model"]) for proof in sample["proofs"]] == [("v1", "gpt-image-2")]
    assert sample["run"] == run


def test_a_sample_saved_again_while_its_run_works_takes_no_proof_of_its_old_inputs(
    samples: Samples,
) -> None:
    """interactions, *Samples*: a saved sample shows Not run until the next Generate."""
    samples.save(name="BISCUIT")
    run = samples.running()
    samples.change("s1", name="MAPLE")

    samples.proof(run, 409, sample="s1")

    [sample] = samples.all()
    assert sample["proofs"] == []
