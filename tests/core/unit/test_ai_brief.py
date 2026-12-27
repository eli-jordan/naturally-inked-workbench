"""``ai/brief.py``: the packaged default `prompts/brief.md`, the task a
provider is handed, and the hard validation a drafted brief passes before it
can reach a listing's Brief field.

Pure string/JSON assembly and validation, so it is tested directly against
fixtures rather than a workspace -- the same split `test_ai_prompt.py` draws
for the SEO side. What a *provider* does with the task is
`test_ai_codex.py`/`test_ai_claude.py`'s subject, and what the chain does
around it is `test_ai_orchestrator.py`'s.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from etsy_listings.core.ai import brief as brief_module
from etsy_listings.core.ai.answers import decode
from etsy_listings.core.ai.brief import (
    BRIEF_RESPONSE_SCHEMA,
    MAX_BRIEF_LENGTH,
    BriefRequest,
    DesignBrief,
    build_brief_task,
    default_brief_prompt_text,
)
from etsy_listings.core.ai.errors import OutputValidationError
from etsy_listings.core.ai.prompt import CONTEXT_BEGIN, CONTEXT_END, SCHEMA_BEGIN, SCHEMA_END

# ------------------------------------------------------------ packaged prompt


def test_the_packaged_prompt_is_plain_prose_that_asks_for_the_design_s_text_verbatim() -> None:
    """No placeholder syntax: the application *appends* delimited context, never
    substitutes into the seller's own text. The verbatim text is the one thing this
    brief exists to capture that OCR alone gets wrong."""
    text = default_brief_prompt_text()

    assert "exactly" in text.lower()
    assert "{{" not in text
    assert CONTEXT_BEGIN not in text


def test_the_packaged_prompt_is_read_fresh_each_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """Change the packaged resource between calls: a reader that cached its
    first answer would return it twice."""
    texts = iter(["first edition", "second edition"])
    reads: list[tuple[str, str]] = []

    class _Resource:
        def __init__(self, package: str) -> None:
            self._package = package

        def joinpath(self, name: str) -> _Resource:
            self._name = name
            return self

        def read_text(self, encoding: str) -> str:
            reads.append((self._package, self._name))
            return next(texts)

    monkeypatch.setattr(brief_module, "resources", SimpleNamespace(files=_Resource))

    assert default_brief_prompt_text() == "first edition"
    assert default_brief_prompt_text() == "second edition"
    assert reads == [("etsy_listings.core.ai.resources", "brief.md")] * 2


# ---------------------------------------------------------------------- task


def test_the_task_is_the_seller_prompt_the_schema_and_the_image_only() -> None:
    """A brief describes the artwork, so nothing about the listing goes in with it.
    There is no context block rather than an empty one: an empty delimited block is
    one more thing for a model to decide means something."""
    design = Path("designs/take-a-hike.png")
    task = build_brief_task("My house style.", BriefRequest(design_image=design))

    assert task.prompt_text.startswith("My house style.")
    assert SCHEMA_BEGIN in task.prompt_text
    assert SCHEMA_END in task.prompt_text
    assert CONTEXT_BEGIN not in task.prompt_text
    assert CONTEXT_END not in task.prompt_text
    assert (task.response_schema, task.design_image) == (BRIEF_RESPONSE_SCHEMA, design)


# ---------------------------------------------------------------- validation


def validate_brief(answer: object) -> DesignBrief:
    return decode(DesignBrief, json.dumps(answer))


@pytest.mark.parametrize(
    ("answered", "kept"),
    [
        # A leading newline, or a model that wrapped its paragraph, is a formatting
        # difference -- not something worth spending the one repair attempt on.
        ("\n  Retro sunset\n  mountains.  \n", "Retro sunset mountains."),
        # Quotes may be the design's own words.
        ('"TAKE A HIKE" in an arc over "EST. 1987"', '"TAKE A HIKE" in an arc over "EST. 1987"'),
        ("x" * MAX_BRIEF_LENGTH, "x" * MAX_BRIEF_LENGTH),
    ],
    ids=["whitespace", "quotes", "at the limit"],
)
def test_a_usable_answer_becomes_the_brief(answered: str, kept: str) -> None:
    assert validate_brief({"brief": answered}) == DesignBrief(brief=kept)


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (["brief"], "response: Input should be an object"),
        ({"brief": 12}, "brief: Input should be a valid string"),
        ({}, "brief: Field required"),
        ({"brief": "   \n "}, "brief: must not be empty"),
        # Cut short it would read as a complete one, and be silently wrong.
        ({"brief": "x" * (MAX_BRIEF_LENGTH + 1)}, f"over the {MAX_BRIEF_LENGTH}"),
    ],
)
def test_an_unusable_answer_is_refused_with_its_one_reason(answer: object, reason: str) -> None:
    with pytest.raises(OutputValidationError) as refused:
        validate_brief(answer)

    [given] = refused.value.reasons
    assert reason in given
