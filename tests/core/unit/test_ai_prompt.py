"""``ai/prompt.py``: the packaged default prompt, the setup seed and sync
operations, and the repair prompt (AI SEO implementation plan, PR3, items 2-4).

`seed_prompt` is the one seam `setup` needs (see
`test_setup_logic.py`'s own AI-prompt tests): create a prompt file when
absent, warn and leave a seller's file exactly alone otherwise. The assembled
prompt, with its context, delimiters and response schema, is
`tests/core/golden/test_ai_prompts.py`'s subject.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from etsy_listings.core.ai.prompt import (
    SeedResult,
    build_repair_prompt,
    default_seo_prompt_text,
    seed_prompt,
    sync_prompt,
)

DEFAULT = default_seo_prompt_text()


@pytest.fixture
def target(tmp_path: Path) -> Path:
    return tmp_path / "prompts" / "seo.md"


def test_the_default_prompt_asks_for_the_complete_proposal_and_is_no_template() -> None:
    """Item 2: three titles, 20 tags, three leads, seven rationale entries,
    warnings, and observed OCR text. The application appends context; the prompt
    itself supports no placeholders (implementation plan, "Prompt")."""
    asked = (
        "three independent title options",
        "exactly 20 tags",
        "three independent description-lead options",
        "exactly seven priority search phrases",
        '"titles"',
        '"tags"',
        '"description_leads"',
        '"rationale"',
        '"warnings"',
        '"observed_text"',
    )
    assert [words for words in asked if words not in DEFAULT] == []
    assert "{" not in DEFAULT.split("# Output", 1)[0]


def test_seed_prompt_creates_a_missing_file_once(target: Path) -> None:
    assert seed_prompt(target, DEFAULT) == SeedResult(created=True, path=target)
    assert target.read_text(encoding="utf-8") == DEFAULT
    assert seed_prompt(target, DEFAULT) == SeedResult(created=False, path=target)


def test_seed_prompt_leaves_a_sellers_file_exactly_alone(target: Path) -> None:
    target.parent.mkdir(parents=True)
    target.write_text("My own house style.\n", encoding="utf-8")

    assert seed_prompt(target, DEFAULT) == SeedResult(created=False, path=target)
    assert target.read_text(encoding="utf-8") == "My own house style.\n"


def test_sync_prompt_treats_a_file_that_is_not_utf8_as_different(target: Path) -> None:
    target.parent.mkdir(parents=True)
    target.write_bytes(b"caf\xe9 style")

    assert sync_prompt(target, DEFAULT, replace=False) == "differs"
    assert target.read_bytes() == b"caf\xe9 style"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_copy_of_the_default_is_current_and_keeps_the_last_real_backup(
    target: Path, newline: str
) -> None:
    target.parent.mkdir(parents=True)
    target.write_bytes(DEFAULT.replace("\n", newline).encode("utf-8"))
    backup = target.with_name("seo.md.bak")
    backup.write_text("the seller's last edit", encoding="utf-8")

    assert sync_prompt(target, DEFAULT, replace=True) == "current"
    assert backup.read_text(encoding="utf-8") == "the seller's last edit"


def test_the_repair_prompt_lists_every_reason_and_asks_for_json_only() -> None:
    reasons = ["tags: expected exactly 20 unique tags, got 19", "titles[1]: empty"]
    repair = build_repair_prompt(reasons)

    assert [reason for reason in reasons if reason not in repair] == []
    assert "JSON" in repair
