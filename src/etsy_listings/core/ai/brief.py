"""Drafting a listing `brief` from its design image: the request
shape, the packaged default `prompts/brief.md`, and the answer a draft must
be before it can reach an editor field.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Annotated, Final

from pydantic import AfterValidator

from etsy_listings.core.ai.answers import Answer, Line, response_schema
from etsy_listings.core.ai.models import CustomListingNote, ProviderTask
from etsy_listings.core.ai.prompt import build_task_prompt, task_title

MAX_BRIEF_LENGTH: Final = 1000
"""A ceiling, not a target -- `prompts/brief.md` asks for under 500
characters and two to five sentences. This refuses the failure mode that
ceiling exists to prevent: a model that answers with an essay, or with its
own reasoning transcript, filling the editor's Brief box with something the
seller has to delete before they can start. Generous enough that a genuinely
detailed brief about a busy design is never refused for being thorough."""


@dataclass(frozen=True)
class BriefRequest:
    design_image: Path
    custom: CustomListingNote | None = None
    listing: str = ""


def _within_limit(text: str) -> str:
    if len(text) > MAX_BRIEF_LENGTH:
        raise ValueError(f"is {len(text)} characters, over the {MAX_BRIEF_LENGTH}-character limit")
    return text


class DesignBrief(Answer):
    brief: Annotated[Line, AfterValidator(_within_limit)]


BRIEF_RESPONSE_SCHEMA: Final = response_schema(DesignBrief)


def default_brief_prompt_text() -> str:
    return (
        resources.files("etsy_listings.core.ai.resources")
        .joinpath("brief.md")
        .read_text(encoding="utf-8")
    )


def build_brief_task(seller_prompt: str, request: BriefRequest) -> ProviderTask:
    return ProviderTask(
        prompt_text=build_task_prompt(
            seller_prompt, context=None, schema=BRIEF_RESPONSE_SCHEMA, custom=request.custom
        ),
        response_schema=BRIEF_RESPONSE_SCHEMA,
        design_image=request.design_image,
        title=task_title(request.listing, "brief"),
    )
