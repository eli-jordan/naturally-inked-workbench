"""`setup` and the workspace's AI prompts (features/market-seo-20260924/spec.md, *Prompts and
`setup --replace-prompts`*; ADR-0044's exception to "setup never overwrites").

Three packaged prompts, three outcomes each: a missing prompt is seeded; an
existing one is kept byte for byte, with a warning when it differs from its
packaged default; and under ``--replace-prompts`` a differing one is replaced,
the old file kept as ``<name>.md.bak``.

Driven through the whole wizard, of which the prompts are one step; the flag's
CLI spelling gets one test through the Typer app.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from etsy_listings.cli.app import app
from etsy_listings.core.ai.brief import default_brief_prompt_text
from etsy_listings.core.ai.market_queries import default_market_queries_prompt_text
from etsy_listings.core.ai.prompt import default_seo_prompt_text
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.setup_wizard import SetupWizard

SEO, BRIEF = layout.SEO_PROMPT_FILE, layout.BRIEF_PROMPT_FILE
QUERIES = layout.MARKET_QUERIES_PROMPT_FILE
DEFAULTS = {
    SEO: default_seo_prompt_text(),
    BRIEF: default_brief_prompt_text(),
    QUERIES: default_market_queries_prompt_text(),
}
SEEDED = {name: text.replace("\n", os.linesep).encode() for name, text in DEFAULTS.items()}
"""As `setup` writes them, with the platform's line endings."""

PROMPTS = layout.PROMPTS_DIR


def _write(wizard: SetupWizard, prompts: dict[str, bytes]) -> None:
    folder = wizard.root / PROMPTS
    folder.mkdir(parents=True)
    for name, data in prompts.items():
        (folder / name).write_bytes(data)


def _prompts(wizard: SetupWizard) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in (wizard.root / PROMPTS).iterdir()}


def _warnings(output: str) -> list[str]:
    return [line.strip() for line in output.splitlines() if line.strip().startswith("warning:")]


def test_a_fresh_workspace_gets_all_three_packaged_prompts_and_a_re_run_is_quiet(
    wizard: SetupWizard, capsys: pytest.CaptureFixture[str]
) -> None:
    wizard.run()

    assert _prompts(wizard) == SEEDED
    queries = Workspace.discover(root_override=wizard.root).market_queries_prompt_file()
    assert queries == wizard.root / PROMPTS / QUERIES
    assert f"seeded {PROMPTS}/seo.md with the default AI SEO prompt" in capsys.readouterr().out

    wizard.run()

    assert _warnings(capsys.readouterr().out) == []


def test_an_existing_workspace_keeps_every_prompt_byte_for_byte(
    wizard: SetupWizard, capsys: pytest.CaptureFixture[str]
) -> None:
    """The plan's success condition: prompts kept exactly, and one warning
    per prompt that differs -- naming the file and the flag."""
    edited = {
        SEO: b"My own house style.\r\nNo trailing newline",
        BRIEF: "Brief, café style.\n".encode(),
    }
    _write(wizard, edited)

    wizard.run()

    assert _prompts(wizard) == {**SEEDED, **edited}
    assert _warnings(capsys.readouterr().out) == [
        f"warning: {PROMPTS}/{name} differs from the packaged default; "
        f"`naturally-inked-workbench setup --replace-prompts` replaces it and keeps yours as "
        f"{PROMPTS}/{name}.bak"
        for name in edited
    ]


def test_a_prompt_saved_with_windows_line_endings_is_not_a_difference(
    wizard: SetupWizard, capsys: pytest.CaptureFixture[str]
) -> None:
    """An editor on Windows rewrites every line ending; the instructions are
    the same, and a warning about them would teach the seller to ignore it."""
    _write(wizard, {name: text.replace("\n", "\r\n").encode() for name, text in DEFAULTS.items()})

    wizard.run()

    assert _warnings(capsys.readouterr().out) == []


def test_replacing_keeps_only_a_differing_prompt_as_its_bak(
    wizard: SetupWizard, capsys: pytest.CaptureFixture[str]
) -> None:
    """The latest edit overwrites an older `.bak`. A prompt already equal to its
    default has nothing to back up, and writing a `.bak` for it would overwrite
    the one that holds the seller's last real edit. A missing prompt is seeded,
    and one `setup` does not ship is left alone."""
    _write(
        wizard,
        {
            SEO: b"the last edit\r\n",
            "seo.md.bak": b"the edit before last",
            BRIEF: DEFAULTS[BRIEF].encode(),
            "brief.md.bak": b"an edit worth keeping",
            "house-notes.md": b"not a packaged prompt",
        },
    )

    wizard.run(replace_prompts=True)

    assert _prompts(wizard) == {
        **SEEDED,
        BRIEF: DEFAULTS[BRIEF].encode(),
        "seo.md.bak": b"the last edit\r\n",
        "brief.md.bak": b"an edit worth keeping",
        "house-notes.md": b"not a packaged prompt",
    }
    out = capsys.readouterr().out
    assert _warnings(out) == []
    replaced = f"replaced {PROMPTS}/seo.md with the default AI SEO prompt"
    assert f"{replaced}; yours is {PROMPTS}/seo.md.bak" in out


def test_the_cli_flag_reaches_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_run_setup(root: Path, *, replace_prompts: bool = False, **_: object) -> None:
        seen.update(root=root, replace_prompts=replace_prompts)

    monkeypatch.setattr("etsy_listings.cli.app.run_setup", fake_run_setup)

    result = CliRunner().invoke(app, ["setup", "--root", str(tmp_path), "--replace-prompts"])

    assert result.exit_code == 0, result.output
    assert seen == {"root": tmp_path, "replace_prompts": True}
