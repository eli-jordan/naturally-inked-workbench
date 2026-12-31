"""The pinterest-week skill's command examples: each is one the CLI takes and sends as a body
its route accepts (technical design, *The agent skills*)."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from etsy_listings.cli import pinterest
from etsy_listings.cli.app import app
from etsy_listings.core.application.pinterest.posting import Uploaded
from etsy_listings.core.application.pinterest.weeks import NewPin, PinFields
from etsy_listings.server.api.pinterest_weeks import TurnFailedRequest

SKILL = Path(__file__).parents[1] / ".claude/skills/pinterest-week/SKILL.md"
EXAMPLE = re.compile(r"^ *```sh\n(.*?)^ *```", re.MULTILINE | re.DOTALL)
ROUTES: dict[str, type[BaseModel] | None] = {
    "/api/pinterest/weeks/2026-12-28/pins": NewPin,
    "/api/pinterest/pins/2026-12-28-1/replace": PinFields,
    "/api/pinterest/weeks/2026-12-28/ready": None,
    "/api/pinterest/weeks/2026-12-28/turn-failed": TurnFailedRequest,
    "/api/pinterest/weeks/2026-12-28/uploaded": Uploaded,
}
SCENE = ".state/pinterest/2026-12-28/scenes/scene.png"
runner = CliRunner()


def _examples() -> list[str]:
    text = SKILL.read_text(encoding="utf-8")
    return [match.group(1).strip() for match in EXAMPLE.finditer(text)]


def test_the_skill_shows_each_command_the_agent_ends_or_fills_a_turn_with() -> None:
    commands = {" ".join(shlex.split(example)[:4]) for example in _examples()}

    assert commands == {
        "naturally-inked-workbench pinterest pin add",
        "naturally-inked-workbench pinterest pin replace",
        "naturally-inked-workbench pinterest week ready",
        "naturally-inked-workbench pinterest week uploaded",
        "naturally-inked-workbench pinterest turn failed",
    }


@pytest.mark.parametrize("example", _examples())
def test_each_example_is_a_request_its_route_accepts(
    example: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sent: list[tuple[str, Any]] = []
    monkeypatch.chdir(tmp_path)
    (tmp_path / "scene.png").write_bytes(b"a Kittl scene")

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/scenes"):  # --image goes up first, as a file
            return httpx.Response(200, json={"ok": True, "scene": SCENE})
        sent.append((request.url.path, json.loads(request.content or b"null")))
        return httpx.Response(200, json={"ok": True, "errors": [], "render_errors": []})

    monkeypatch.setattr(
        pinterest,
        "connect",
        lambda url: httpx.Client(base_url=url, transport=httpx.MockTransport(answer)),
    )

    result = runner.invoke(app, shlex.split(example)[1:])

    assert result.exit_code == 0, result.output
    [(path, body)] = sent
    model = ROUTES[path]
    if model is not None:
        model.model_validate(body)


def test_ai_scenes_use_kittls_2k_nano_banana_not_the_1k_one() -> None:
    # Spike S5: Nano Banana 3 2K gives 1664 x 2496 at 2:3; Nano Banana 2.1 is a fixed 1K model,
    # below the 1000 x 1500 pin size.
    text = SKILL.read_text(encoding="utf-8")

    assert "Nano Banana 3 2K" in text
    assert "cmxera3wh0plk0hcmm81hymap" in text
    assert "with the Nano Banana 2.1 model" not in text


def test_the_app_looks_on_pinterest_itself() -> None:
    # D4, ADR-0082: the publish check and Monday's read-back are the app's, through the API.
    text = SKILL.read_text(encoding="utf-8")

    assert re.findall(r"^## Turn: (\w+)$", text, re.MULTILINE) == ["build", "remake", "post"]
    assert not re.search(r"verif|readback|read-back", text, re.IGNORECASE)


def test_the_build_section_explains_the_pinterest_rankings() -> None:
    # D3, ADR-0082: the agent gets rankings, never Pinterest numbers.
    text = SKILL.read_text(encoding="utf-8")
    build = text.split("## Turn: build", 1)[1].split("## Turn:", 1)[0]

    for word in ("strong", "weak", "unknown", "rankings"):
        assert word in build


def test_the_agent_says_when_a_slideshow_shows_a_model() -> None:
    # D7, ADR-0082: Pinterest is told of an AI-made person, and only the agent sees the photos.
    text = SKILL.read_text(encoding="utf-8")
    [video] = re.findall(r"^ *- `video`: .*$", text, re.MULTILINE)

    assert "`--shows-model`" in video
