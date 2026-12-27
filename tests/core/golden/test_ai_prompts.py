"""The assembled text each provider call is handed, against golden files
(features/market-seo-20260924/plan.md, PR 4): the query-extraction prompt, and
the proposal prompt with and without a market block.

A short stand-in replaces the seller's prompt file, so these goldens pin the
*assembly* -- which blocks appear, in what order, inside which delimiters --
and do not churn every time the packaged prose is edited. What the packaged
prompts say is `tests/core/unit/test_ai_packaged_prompts.py`'s subject.

Regenerate with ``--update-goldens`` after reading the diff.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from etsy_listings.core.ai.market_queries import MarketQueriesRequest, build_market_queries_task
from etsy_listings.core.ai.models import GarmentContext, SeoRequest
from etsy_listings.core.ai.prompt import build_seo_task
from etsy_listings.core.market import MARKET_BEGIN, MARKET_END

from tests.support.goldens import check_text

GOLDENS = Path(__file__).parent / "ai"
SELLER_PROMPT = "The seller's own instructions.\n"
BLOCK = f'{MARKET_BEGIN}\n{{\n  "ranked_phrases": []\n}}\n{MARKET_END}\n'
"""Stands in for `market.market_block()`'s output, whose own golden is
`market/market_block.txt`: this file only cares where the block lands."""


def _seo_request(market_block: str) -> SeoRequest:
    return SeoRequest(
        brief="Retro 70s sunset over mountains; the text reads TAKE A HIKE.",
        product_type="Unisex Heavy Cotton Tee",
        etsy_category="Clothing > Unisex Adult Clothing > Tops & Tees > T-shirts",
        materials=("cotton",),
        colors=("Black", "Natural"),
        garment=GarmentContext(brand="Gildan", model="5000"),
        design_image=Path("designs/take-a-hike.png"),
        market_block=market_block,
    )


def test_the_query_extraction_prompt(*, update_goldens: bool) -> None:
    task = build_market_queries_task(
        SELLER_PROMPT,
        MarketQueriesRequest(
            brief="Retro 70s sunset over mountains; the text reads TAKE A HIKE.",
            garment_title="Unisex Heavy Cotton Tee",
            design_image=Path("designs/take-a-hike.png"),
        ),
    )
    check_text(GOLDENS / "market_queries_prompt.txt", task.prompt_text, update=update_goldens)


@pytest.mark.parametrize(
    ("golden", "block"), [("seo_prompt.txt", ""), ("seo_prompt_with_market.txt", BLOCK)]
)
def test_the_proposal_prompt(golden: str, block: str, *, update_goldens: bool) -> None:
    """The listing context first, as the data the claims come from; then any
    market data; then the contract the answer must meet, last, where a model
    reads it just before it starts writing."""
    task = build_seo_task(SELLER_PROMPT, _seo_request(block))
    check_text(GOLDENS / golden, task.prompt_text, update=update_goldens)
