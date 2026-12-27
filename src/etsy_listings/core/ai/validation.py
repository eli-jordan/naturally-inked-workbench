"""The SEO proposal a provider answers with: harmless formatting is fixed, Etsy's limits and
claims of affiliation are refused, and a trademark only becomes a warning on the proposal."""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator

from etsy_listings.core.ai.answers import Answer, Exactly, not_empty
from etsy_listings.core.ai.proposals import ProposalChoices, SeoRationaleEntry, SeoWarningEntry
from etsy_listings.core.config.listing import MAX_TAG_LENGTH, MAX_TITLE_LENGTH

AFFILIATION_TERMS = frozenset(
    {
        "official",
        "officially",
        "authentic",
        "authentically",
        "licensed",
        "licenced",
        "certified",
        "endorsed",
        "endorsement",
        "sponsored",
        "affiliated",
        "affiliate",
        "authorized",
        "authorised",
    }
)
"""Words `seo_prompt.md` already tells a model never to use "simply to
increase search traffic," and never to use at all unless affiliation status
is explicitly supplied. Nothing in `SeoRequest` carries such a supplied
status (there is no listing fact for "we are an authorized reseller"), so
any occurrence is unconditionally wrong for this feature and is refused
outright rather than only warned about."""

TRADEMARK_WATCHLIST = frozenset(
    {
        "disney",
        "marvel",
        "star wars",
        "pokemon",
        "pokémon",
        "harry potter",
        "hogwarts",
        "nike",
        "adidas",
        "gucci",
        "hello kitty",
        "minecraft",
        "nintendo",
        "pixar",
        "barbie",
    }
)
"""A small, curated set of well-known third-party names -- not garment
brands, and not exhaustive. Its only job is to catch the common case and
prompt a human second look; it is not a trademark-clearance system."""

_WORD_RE = re.compile(r"[A-Za-z']+")
_WRAPPING_QUOTE_PAIRS: dict[str, str] = {
    '"': '"',
    "'": "'",
    "“": "”",
    "‘": "’",
}
_QUOTE_PAIR_LENGTH = 2


def _normalize_text(value: str) -> str:
    """Trim, drop one wrapping pair of matching quotes, and collapse
    whitespace runs, newlines included, to one space."""
    trimmed = value.strip()
    if len(trimmed) >= _QUOTE_PAIR_LENGTH and _WRAPPING_QUOTE_PAIRS.get(trimmed[0]) == trimmed[-1]:
        trimmed = trimmed[1:-1].strip()
    return re.sub(r"\s+", " ", trimmed)


def _sellable(limit: int | None = None) -> AfterValidator:
    """Words a buyer will read: within Etsy's ``limit``, and claiming no affiliation."""

    def check(text: str) -> str:
        problems: list[str] = []
        if limit is not None and len(text) > limit:
            problems.append(f"{len(text)} characters, over Etsy's {limit}-character limit")
        claims = {word.casefold() for word in _WORD_RE.findall(text)} & AFFILIATION_TERMS
        if claims:
            problems.append(
                f"claims affiliation/authenticity ({', '.join(sorted(claims))}) "
                f"without it being supplied"
            )
        if problems:
            raise ValueError("; ".join(problems))
        return text

    return AfterValidator(check)


_Text = Annotated[str, AfterValidator(_normalize_text), AfterValidator(not_empty)]


class RationaleAnswer(SeoRationaleEntry, Answer):
    phrase: _Text
    reason: _Text


class SeoAnswer(Answer):
    titles: Annotated[list[Annotated[_Text, _sellable(MAX_TITLE_LENGTH)]], Exactly(3)]
    tags: Annotated[
        list[Annotated[_Text, _sellable(MAX_TAG_LENGTH)]], Exactly(20, unique_as=_normalize_text)
    ]
    description_leads: Annotated[list[Annotated[_Text, _sellable()]], Exactly(3)]
    rationale: Annotated[list[RationaleAnswer], Exactly(7)]
    warnings: list[_Text]
    observed_text: Annotated[str, AfterValidator(str.strip)]

    def choices(self) -> ProposalChoices:
        warnings = [SeoWarningEntry(message=message) for message in self.warnings]
        return ProposalChoices(
            titles=self.titles,
            tags=self.tags,
            description_leads=self.description_leads,
            rationale=[*self.rationale],
            warnings=warnings + _trademarks([*self.titles, *self.tags, *self.description_leads]),
            observed_text=self.observed_text,
        )


def _trademarks(texts: list[str]) -> list[SeoWarningEntry]:
    """Whole words only: ``marvel`` is not in ``marvelous``."""
    copy = "\n".join(texts).casefold()
    return [
        SeoWarningEntry(
            message=f"mentions {term.title()!r} -- on the trademark watch list; double-check "
            f"this is accurate and does not imply affiliation, sponsorship, or endorsement.",
            kind="trademark",
        )
        for term in sorted(TRADEMARK_WATCHLIST)
        if re.search(rf"\b{re.escape(term)}\b", copy)
    ]
