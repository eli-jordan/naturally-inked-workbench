from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Annotated, Final

from etsy_listings.core.ai.answers import Answer, Exactly, Line, one_line, response_schema
from etsy_listings.core.ai.models import CustomListingNote, ProviderTask
from etsy_listings.core.ai.prompt import build_task_prompt, task_title


@dataclass(frozen=True)
class MarketQueriesRequest:
    brief: str
    garment_title: str
    design_image: Path
    custom: CustomListingNote | None = None
    listing: str = ""


class MarketQueries(Answer):
    """Etsy's search ignores case and spacing, so two queries differ by more than those."""

    queries: Annotated[list[Line], Exactly(3, unique_as=one_line)]


MARKET_QUERIES_RESPONSE_SCHEMA: Final = response_schema(MarketQueries)


def default_market_queries_prompt_text() -> str:
    return (
        resources.files("etsy_listings.core.ai.resources")
        .joinpath("market-queries.md")
        .read_text(encoding="utf-8")
    )


def build_market_queries_task(seller_prompt: str, request: MarketQueriesRequest) -> ProviderTask:
    context = {"listing": {"brief": request.brief, "garment": {"title": request.garment_title}}}
    return ProviderTask(
        prompt_text=build_task_prompt(
            seller_prompt, context, MARKET_QUERIES_RESPONSE_SCHEMA, custom=request.custom
        ),
        response_schema=MARKET_QUERIES_RESPONSE_SCHEMA,
        design_image=request.design_image,
        title=task_title(request.listing, "Etsy searches"),
    )
