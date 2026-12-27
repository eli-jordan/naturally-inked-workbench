"""The ranked phrase list (features/market-seo-20260924/spec.md, *What the proposal sees*, part 1).

Each tag the scored listings use, with how many listings use it and a phrase
score: the sum of those listings' scores, normalised so the best phrase is 1.
Code does this counting because models are unreliable at it.
"""

from __future__ import annotations

import pytest

from etsy_listings.core.market.models import ScoredListing
from etsy_listings.core.market.phrases import rank_phrases

from tests.support.ai_runs import scored_listing


def _scored(listing_id: int, score_raw: float, *tags: str) -> ScoredListing:
    return scored_listing(listing_id, score_raw=score_raw, tags=tags)


def _table(*listings: ScoredListing) -> list[tuple[str, int, float]]:
    return [(p.phrase, p.listings, p.score) for p in rank_phrases(listings)]


def test_a_phrase_scores_the_sum_of_its_listings_normalised_to_the_best() -> None:
    ranked = _table(
        _scored(1, 0.8, "hiking shirt", "retro sunset"),
        _scored(2, 0.6, "hiking shirt", "camping tee"),
        _scored(3, 0.2, "retro sunset"),
    )
    # hiking shirt 0.8 + 0.6 = 1.4 (best, so 1); retro sunset 0.8 + 0.2 = 1.0;
    # camping tee 0.6.
    assert ranked == pytest.approx(
        [("hiking shirt", 2, 1.0), ("retro sunset", 2, 1.0 / 1.4), ("camping tee", 1, 0.6 / 1.4)]
    )


def test_a_phrase_used_by_more_weaker_listings_can_rank_below_fewer_stronger_ones() -> None:
    """The mockup's *hiker gift* (14 listings, 0.94) under *retro hiking
    shirt* (12, 1): the score, not the count, orders the list."""
    weak = [_scored(n, 0.1, "weak") for n in (2, 3, 4)]
    assert [row[:2] for row in _table(_scored(1, 0.9, "strong"), *weak)] == [
        ("strong", 1),
        ("weak", 3),
    ]


def test_tags_differing_only_in_case_or_spacing_are_one_phrase_counted_once_a_listing() -> None:
    assert _table(_scored(1, 0.5, "Hiking  Shirt"), _scored(2, 0.5, " hiking shirt ")) == [
        ("hiking shirt", 2, 1.0)
    ]
    assert _table(_scored(1, 0.5, "tee", "Tee"), _scored(2, 0.4, "shirt")) == pytest.approx(
        [("tee", 1, 1.0), ("shirt", 1, 0.8)]
    )


def test_ties_order_by_listing_count_then_alphabetically() -> None:
    ranked = _table(
        _scored(1, 0.5, "zebra", "apple"),
        _scored(2, 0.25, "mango"),
        _scored(3, 0.25, "mango"),
        _scored(4, 0.0, "blank"),
    )
    # apple, zebra and mango all sum to 0.5; mango has two listings.
    assert [row[0] for row in ranked] == ["mango", "apple", "zebra", "blank"]


def test_only_the_top_forty_are_listed() -> None:
    ranked = _table(
        _scored(1, 1.0, *(f"phrase {n:02d}" for n in range(13))),
        *(_scored(n, 1.0 - n / 100, *(f"tag {n} {k}" for k in range(13))) for n in range(2, 5)),
    )
    assert len(ranked) == 40
    assert ranked[0][0] == "phrase 00"


def test_blank_tags_and_scoreless_sets_are_handled() -> None:
    assert _table() == []
    assert _table(_scored(1, 0.0, "tee", "  ")) == [("tee", 1, 0.0)]
