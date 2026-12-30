"""The etsy-listing-create skill's `setup.py create`, against the app it calls."""

from __future__ import annotations

import io
import json
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app

from tests.support.ai_runs import ChainProvider, seed_prompts, seeded_market
from tests.support.batch_review import LISTING_TEMPLATE, seed_review_batch
from tests.support.batches import png
from tests.support.clients import FakeClients
from tests.support.scripts import SKILLS, load_script

Create = Callable[..., None]
NEW = ("--template", LISTING_TEMPLATE, "--label", "New Year")


@pytest.fixture
def client(workspace_root: Path) -> TestClient:
    seed_prompts(workspace_root)
    seed_review_batch(workspace_root)
    workspace = Workspace.discover(root_override=workspace_root)
    return TestClient(
        create_app(
            workspace,
            seo_provider_factory=lambda _workspace, _ai: [ChainProvider()],
            clients=FakeClients(etsy_market=seeded_market()).factories(),
        )
    )


@pytest.fixture
def create(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Create:
    """Runs ``setup.py create`` for designs named by their file stem, each its own picture."""
    script = load_script(SKILLS / "etsy-listing-create/scripts/setup.py")

    def call(
        url: str,
        method: str = "GET",
        body: Any = None,
        raw: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        data = raw if raw is not None else json.dumps(body).encode()
        sent = headers or {"Content-Type": "application/json"}
        answer = client.request(method, url, content=data, headers=sent)
        if answer.is_error:
            raise HTTPError(url, answer.status_code, "", Message(), io.BytesIO(answer.content))
        return answer.json() if answer.content else None

    monkeypatch.setattr(script, "call", call)

    def run(*options: str, designs: dict[str, int]) -> None:
        files = []
        for stem, seed in designs.items():
            path = tmp_path / f"{stem}.png"
            path.write_bytes(png(seed))
            files.append(str(path))
        args = script.parser().parse_args(
            ["--url", "", "create", "--prefix", "ny-", *options, *files]
        )
        args.handlers[args.command](args)

    return run


def batch_id(client: TestClient, label: str) -> str:
    [found] = [b["id"] for b in client.get("/api/batches").json() if b["label"] == label]
    return str(found)


def names(client: TestClient, batch: str) -> list[str]:
    return [row["name"] for row in client.get(f"/api/batches/{batch}").json()["rows"]]


def test_a_later_round_joins_the_batch_the_first_one_started(
    client: TestClient, create: Create, capsys: pytest.CaptureFixture[str]
) -> None:
    create(*NEW, designs={"goose": 101})
    batch = batch_id(client, "New Year")
    capsys.readouterr()

    create("--batch", batch, designs={"sloth": 102, "snake": 103})

    assert names(client, batch) == ["ny-goose", "ny-sloth", "ny-snake"]
    assert batch_id(client, "New Year") == batch
    printed = capsys.readouterr().out
    assert f"/batches/{batch}/review" in printed
    assert "created ny-sloth" in printed
    assert "ny-goose" not in printed


def test_an_add_with_a_problem_adds_nothing_and_leaves_the_batch_open_to_the_next(
    client: TestClient, create: Create, capsys: pytest.CaptureFixture[str]
) -> None:
    create(*NEW, designs={"goose": 101})
    batch = batch_id(client, "New Year")

    create("--batch", batch, designs={"goose-again": 101})

    assert "Already in this batch as ny-goose" in capsys.readouterr().out
    assert client.get(f"/api/batches/{batch}").json()["pending_add"] is None
    create("--batch", batch, designs={"sloth": 102})
    assert names(client, batch) == ["ny-goose", "ny-sloth"]


def test_a_batch_that_has_gone_is_reported_and_starts_nothing(
    client: TestClient, create: Create
) -> None:
    before = client.get("/api/batches").json()

    with pytest.raises(SystemExit, match="NOT STAGED"):
        create("--batch", "0" * 32, designs={"goose": 101})

    assert client.get("/api/batches").json() == before


def test_a_new_batch_needs_a_template_and_a_label(create: Create) -> None:
    with pytest.raises(SystemExit, match="--template and --label"):
        create("--template", LISTING_TEMPLATE, designs={"goose": 101})
