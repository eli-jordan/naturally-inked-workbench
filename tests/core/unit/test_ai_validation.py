"""``ai/validation.py``: normalize harmless formatting, then hard-validate a
provider's raw JSON output against the agreed proposal contract before any
UI response ever sees it (AI SEO implementation plan, PR3, item 5).

Every hard-validation reason is collected, not just the first -- the one
allowed same-provider repair (implementation plan, "Timeout and retries")
gets the best chance of fixing everything at once only if it is told
everything that was wrong. Trademark findings never raise: they attach as
warnings on the built proposal (settled decision: "Trademark findings are
warnings, not a hard refusal").
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import pytest

from etsy_listings.core.ai.answers import decode
from etsy_listings.core.ai.errors import OutputValidationError
from etsy_listings.core.ai.proposals import ProposalChoices, SeoWarningEntry
from etsy_listings.core.ai.validation import SeoAnswer
from etsy_listings.core.config.listing import MAX_TAG_LENGTH, MAX_TITLE_LENGTH


def _rationale(phrase: str) -> dict[str, Any]:
    return {
        "phrase": phrase,
        "intent": "core_product",
        "reason": "names the product and its style directly",
        "used_in": ["title", "tags"],
    }


def _valid_raw() -> dict[str, Any]:
    return {
        "titles": [
            "Retro Hiking Tee: Take a Hike Graphic T-Shirt",
            "Mountain Trail T-Shirt for Hikers",
            "Take a Hike Vintage Style Hiking Shirt",
        ],
        "tags": [f"hiking tag {i}" for i in range(20)],
        "description_leads": [
            "A relaxed heavyweight tee printed with a retro hiking graphic for the trail.",
            "This hiking t-shirt features a bold vintage-style mountain design on the chest.",
            "A soft cotton tee printed with a hand-drawn take a hike graphic for trail lovers.",
        ],
        "rationale": [_rationale(f"phrase {i}") for i in range(7)],
        "warnings": [],
        "observed_text": "TAKE A HIKE",
    }


REMOVED = object()


def _raw_with(path: tuple[str | int, ...], value: object) -> dict[str, Any]:
    """A valid answer with the one entry at ``path`` replaced, or REMOVED."""
    raw = _valid_raw()
    *parents, last = path
    holder: Any = raw
    for key in parents:
        holder = holder[key]
    if value is REMOVED:
        del holder[last]
    else:
        holder[last] = value
    return raw


def validate_proposal(raw: Mapping[str, Any]) -> ProposalChoices:
    return decode(SeoAnswer, json.dumps(raw)).choices()


def _reasons(raw: Mapping[str, Any]) -> tuple[str, ...]:
    with pytest.raises(OutputValidationError) as refused:
        validate_proposal(raw)
    assert str(refused.value) == "; ".join(refused.value.reasons)
    return refused.value.reasons


# ---------------------------------------------------- valid, or made valid


def test_a_valid_answer_is_the_proposal_with_its_ranking_order_kept() -> None:
    """Ranking is the tags array's own order -- there is no separate rank
    field to keep in sync with it."""
    assert validate_proposal(_valid_raw()).model_dump() == _valid_raw()


@pytest.mark.parametrize(
    ("path", "answered", "kept"),
    [
        (("titles", 0), '  "Retro Hiking Tee: Take a Hike"  ', "Retro Hiking Tee: Take a Hike"),
        (("description_leads", 0), "A relaxed   tee\n  for trails.", "A relaxed tee for trails."),
        (("observed_text",), "  TAKE A\nHIKE  ", "TAKE A\nHIKE"),
    ],
    ids=["wrapping quotes", "whitespace runs", "observed line breaks"],
)
def test_cosmetic_faults_are_fixed_without_a_repair(
    path: tuple[str | int, ...], answered: str, kept: str
) -> None:
    proposal = validate_proposal(_raw_with(path, answered))
    assert proposal.model_dump() == _raw_with(path, kept)


# ----------------------------------------------------------- hard failures


def _tags(count: int, *more: str) -> list[str]:
    return [*(f"tag {i}" for i in range(count)), *more]


@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        (("titles",), ["only one"], "titles: expected exactly 3 entries, got 1"),
        (("description_leads",), ["a", "b"], "description_leads: expected exactly 3 entries, got"),
        (("tags",), _tags(19), "tags: expected exactly 20 entries, got 19"),
        (("rationale",), [_rationale("p")] * 6, "rationale: expected exactly 7 entries, got 6"),
        (
            ("titles", 0),
            "x" * (MAX_TITLE_LENGTH + 1),
            "titles[0]: 141 characters, over Etsy's 140-character limit",
        ),
        (
            ("tags", 0),
            "x" * (MAX_TAG_LENGTH + 1),
            "tags[0]: 21 characters, over Etsy's 20-character limit",
        ),
        (("titles", 0), "   ", "titles[0]: must not be empty"),
        (("tags",), _tags(18, "Hiking Tee", "hiking tee"), "tags: entries must be unique"),
        (("tags",), _tags(18, "c", "c"), "tags: entries must be unique ignoring case ('c' "),
        (("rationale", 0, "intent"), "clickbait", "rationale[0].intent: "),
        (("rationale", 0, "used_in"), ["homepage"], "rationale[0].used_in[0]: "),
        (("rationale", 0, "phrase"), REMOVED, "rationale[0].phrase: "),
        (("rationale", 0, "reason"), "   ", "rationale[0].reason: must not be empty"),
        (("rationale", 0), "just a phrase, not an object", "rationale[0]: "),
        (("titles", 0), 12345, "titles[0]: Input should be a valid string"),
        (("tags", 0), 42, "tags[0]: Input should be a valid string"),
        (("observed_text",), REMOVED, "observed_text: "),
        (("observed_text",), None, "observed_text: "),
        *(
            ((field,), "not a list", f"{field}: ")
            for field in ("titles", "tags", "description_leads", "warnings", "rationale")
        ),
    ],
)
def test_a_broken_rule_is_the_one_reason_given(
    path: tuple[str | int, ...], value: object, reason: str
) -> None:
    [given] = _reasons(_raw_with(path, value))
    assert given.startswith(reason)


@pytest.mark.parametrize(
    "path", [("titles", 0), ("tags", 0), ("description_leads", 1)], ids=lambda path: path[0]
)
@pytest.mark.parametrize(
    "term", ["official", "OFFICIALLY", "Licensed", "endorsed", "authentic", "sponsored"]
)
def test_a_word_claiming_affiliation_is_refused_wherever_a_buyer_reads_it(
    path: tuple[str, int], term: str
) -> None:
    assert _reasons(_raw_with(path, f"{term} hike tee")) == (
        f"{path[0]}[{path[1]}]: claims affiliation/authenticity ({term.casefold()}) "
        "without it being supplied",
    )


def test_the_one_repair_hears_of_every_bad_entry_and_a_bad_list_together() -> None:
    tags = ["x" * 20 + " official", "Hiking Tee", '"hiking tee"', 42, " ", "licensed trail shirt"]
    claims = "claims affiliation/authenticity"

    assert _reasons(_raw_with(("tags",), tags) | {"titles": "not a list"}) == (
        "titles: Input should be a valid list",
        "tags: expected exactly 20 entries, got 6",
        "tags: entries must be unique ignoring case ('hiking tee' repeats 'Hiking Tee')",
        "tags[0]: 29 characters, over Etsy's 20-character limit; "
        f"{claims} (official) without it being supplied",
        "tags[3]: Input should be a valid string",
        "tags[4]: must not be empty",
        f"tags[5]: {claims} (licensed) without it being supplied",
    )


# ------------------------------------------------- trademarks: warnings only


def test_trademark_names_are_warnings_beside_the_provider_s_own() -> None:
    raw = _raw_with(("titles", 0), "Disney Hiking Tee: Take a Hike Graphic T-Shirt")
    raw["tags"][0] = "nike style tee"
    raw["warnings"] = ["the intended recipient is not stated in the brief"]

    given, disney, nike = validate_proposal(raw).warnings

    assert given == SeoWarningEntry(message=raw["warnings"][0], kind="general")
    assert (disney.kind, nike.kind) == ("trademark", "trademark")
    assert disney.message.startswith("mentions 'Disney' ")
    assert nike.message.startswith("mentions 'Nike' ")


def test_trademark_matching_ignores_a_word_that_merely_contains_a_watchlisted_term() -> None:
    """`marvel` must not match inside `marvelous`: a plain substring test
    would flag ordinary descriptive copy."""
    raw = _raw_with(("description_leads", 0), "A heavyweight tee with a marvelous graphic.")
    assert validate_proposal(raw).warnings == []
