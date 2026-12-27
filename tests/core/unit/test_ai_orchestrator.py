"""``ai/orchestrator.py``: the Codex-then-Claude chain, one same-provider
repair attempt, and the shared request deadline (AI SEO implementation
plan, PR4, item 3; ADR-0057 for the step and run limits).

Exercised entirely against `FakeAiProvider` (PR3) -- never a real Codex or
Claude adapter -- exactly as that double's own docstring says it exists for:
"fallback ordering, one same-provider repair, and deadline handling can all
be exercised entirely offline". This is also what keeps CI fake-provider-only
for this seam.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from etsy_listings.core.ai import orchestrator
from etsy_listings.core.ai.brief import BriefRequest, build_brief_task
from etsy_listings.core.ai.errors import (
    ProviderCancelledError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    SeoAllProvidersUnavailableError,
    SeoDeadlineExceededError,
    SeoTryAgainError,
)
from etsy_listings.core.ai.models import (
    AiLimits,
    GarmentContext,
    RunBudget,
    SeoRequest,
)
from etsy_listings.core.ai.prompt import build_seo_task
from etsy_listings.core.ai.providers import FakeAiProvider

_PROMPT = "Write SEO copy.\n"
"""Stands in for the seller's `prompts/seo.md`. The orchestrator takes the
text rather than a path (ADR-0003 moved prompt assembly out of the adapters),
so these tests need no workspace at all."""


def _request() -> SeoRequest:
    return SeoRequest(
        brief="A retro sunset tee.",
        product_type="t-shirt",
        etsy_category="Clothing",
        materials=("Comfort Colors 1717",),
        colors=("navy",),
        garment=GarmentContext(brand="Comfort Colors", model="1717"),
        design_image=Path("designs/front.png"),
    )


def _valid_payload() -> str:
    return json.dumps(
        {
            "titles": ["a" * 10, "b" * 10, "c" * 10],
            "tags": [f"tag{i}" for i in range(20)],
            "description_leads": ["lead one", "lead two", "lead three"],
            "rationale": [
                {
                    "phrase": f"phrase {i}",
                    "intent": "core_product",
                    "reason": "because",
                    "used_in": ["title"],
                }
                for i in range(7)
            ],
            "warnings": [],
            "observed_text": "",
        }
    )


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


class _Timed(FakeAiProvider):
    """A provider whose calls take scripted time, then answer or raise.

    ``script`` holds ``(minutes, outcome)`` per call; an outcome is a raw
    response or a class of exception to raise. ``remaining`` records the step
    deadline's remaining seconds when each call began."""

    def __init__(self, name: str, clock: _Clock, script: list[tuple[float, object]]) -> None:
        super().__init__(name=name)
        self.clock = clock
        self.script = script
        self.remaining: list[float] = []

    def generate(self, task, deadline, *, repair=None, cancel_event=None):
        self.remaining.append(deadline.remaining_seconds())
        minutes, outcome = self.script.pop(0)
        self.clock.now += minutes * 60
        if outcome is ProviderUnavailableError:
            raise ProviderUnavailableError(self.name, "usage limit reached")
        if isinstance(outcome, type):
            raise outcome(self.name)
        self.responses.append(str(outcome))
        return super().generate(task, deadline, repair=repair, cancel_event=cancel_event)


def _budget(clock: _Clock, step: int = 5, run: int = 20) -> RunBudget:
    return RunBudget.starting_now(AiLimits(step_minutes=step, run_minutes=run), clock=clock)


VALID = _valid_payload()
GONE = ProviderUnavailableError
TIMEOUT = ProviderTimeoutError
MINUTE = 60.0


@pytest.mark.parametrize(
    ("scripts", "limits", "remaining"),
    [
        ([[(0, VALID)], []], (5, 20), [[5], []]),
        ([[(0, GONE)], [(0, VALID)]], (5, 20), [[5], [5]]),
        ([[(4, GONE)], [(4, GONE)], [(1, VALID)]], (5, 20), [[5], [5], [5]]),
        ([[(4, GONE)], [(1, VALID)]], (5, 7), [[5], [3]]),
        ([[(3, "not json"), (1, VALID)], []], (5, 20), [[5, 2], []]),
    ],
    ids=[
        "the first answers",
        "the second answers for an unavailable first",
        "each fallback gets a fresh step",
        "a fallback's step is clipped to the run",
        "a repair spends what is left of its step",
    ],
)
def test_the_chain_answers_from_the_first_provider_that_can(
    scripts: list[list[tuple[float, object]]], limits: tuple[int, int], remaining: list[list[int]]
) -> None:
    clock = _Clock()
    chain = [_Timed(f"provider {i}", clock, script) for i, script in enumerate(scripts)]

    proposal = orchestrator.generate_proposal(
        _request(), _PROMPT, chain, budget=_budget(clock, *limits)
    )

    assert proposal.titles[0] == "a" * 10
    assert [[left / MINUTE for left in p.remaining] for p in chain] == remaining
    given = [task for provider in chain for task in provider.tasks]
    assert given == [build_seo_task(_PROMPT, _request())] * len(given)


@pytest.mark.parametrize(
    ("scripts", "limits", "error", "words"),
    [
        ([], (5, 20), SeoAllProvidersUnavailableError, "no provider was configured"),
        (
            [[(0, GONE)], [(0, GONE)]],
            (5, 20),
            SeoAllProvidersUnavailableError,
            "provider 0: usage limit reached; provider 1: usage limit reached",
        ),
        (
            [[(0, "not json"), (0, "still not json")], []],
            (5, 20),
            SeoTryAgainError,
            "provider 0: the repaired response was still invalid",
        ),
        (
            [[(0, "not json"), (0, GONE)], []],
            (5, 20),
            SeoTryAgainError,
            "provider 0 became unavailable during its repair attempt",
        ),
        ([[(0, ProviderCancelledError)], []], (5, 20), ProviderCancelledError, "provider 0"),
        ([[(3, TIMEOUT)], []], (3, 20), SeoDeadlineExceededError, "provider 0: .*3-minute step"),
        ([[(2, "not json")], []], (2, 20), SeoDeadlineExceededError, "2-minute step limit"),
        (
            [[(1, "not json"), (1, TIMEOUT)], []],
            (2, 20),
            SeoDeadlineExceededError,
            "the repair did not finish within the 2-minute step limit",
        ),
        ([[(7, GONE)], []], (5, 7), SeoDeadlineExceededError, "7-minute run limit"),
        ([[(4, GONE)], [(1, TIMEOUT)]], (5, 5), SeoDeadlineExceededError, "5-minute run limit"),
    ],
    ids=[
        "none configured",
        "all unavailable",
        "the repair is malformed too",
        "unavailable during the repair",
        "cancelled",
        "out of its step",
        "no time left for a repair",
        "the repair runs out of the step",
        "the run limit before the fallback",
        "the run limit during the fallback",
    ],
)
def test_a_chain_that_cannot_answer_says_why_and_tries_no_one_it_should_not(
    scripts: list[list[tuple[float, object]]],
    limits: tuple[int, int],
    error: type[Exception],
    words: str,
) -> None:
    """A provider whose script is empty must not be asked: only an unavailable one
    falls through, never a malformed, timed out or cancelled answer."""
    clock = _Clock()
    asked = [len(script) for script in scripts]
    chain = [_Timed(f"provider {i}", clock, script) for i, script in enumerate(scripts)]

    with pytest.raises(error, match=words) as raised:
        orchestrator.generate_proposal(_request(), _PROMPT, chain, budget=_budget(clock, *limits))

    assert type(raised.value) is error
    assert [len(provider.remaining) for provider in chain] == asked


def test_no_provider_is_tried_once_the_run_limit_has_passed() -> None:
    clock = _Clock()
    budget = _budget(clock)
    clock.now += 20 * MINUTE
    codex = _Timed("codex", clock, [])

    with pytest.raises(SeoDeadlineExceededError):
        orchestrator.generate_proposal(_request(), _PROMPT, [codex], budget=budget)

    assert codex.remaining == []


def test_without_a_budget_a_task_gets_the_default_five_minute_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _Clock()
    codex = _Timed("codex", clock, [(0, VALID)])
    monkeypatch.setattr(time, "monotonic", clock)

    orchestrator.generate_proposal(_request(), _PROMPT, [codex])

    assert codex.remaining == [300.0]
    assert (codex.repairs, codex.cancel_events) == ([None], [None])


def test_a_later_task_in_the_same_run_starts_with_what_the_run_has_left() -> None:
    clock = _Clock()
    budget = _budget(clock, step=5, run=6)
    codex = _Timed("codex", clock, [(4, '{"brief": "Drafted."}'), (0, VALID)])

    orchestrator.generate_brief(_brief_request(), "Describe it.", [codex], budget=budget)
    orchestrator.generate_proposal(_request(), _PROMPT, [codex], budget=budget)

    assert codex.remaining == [300.0, 120.0]


@pytest.mark.parametrize(
    ("malformed", "reason"),
    [
        ("not json", "JSON"),
        ("[1, 2, 3]", "Input should be an object"),
        ('{"titles": []}', "titles"),
    ],
)
def test_a_malformed_answer_gets_one_repair_told_what_was_wrong(
    malformed: str, reason: str
) -> None:
    """Both calls get the run's one cancel event, so a Cancel stops either."""
    codex = FakeAiProvider(name="codex", responses=[malformed, VALID])
    cancel_event = threading.Event()

    orchestrator.generate_proposal(_request(), _PROMPT, [codex], cancel_event=cancel_event)

    first, repair = codex.repairs
    assert first is None
    assert repair.prior_raw_output == malformed
    assert any(reason in given for given in repair.reasons)
    assert codex.cancel_events == [cancel_event, cancel_event]


def _brief_request() -> BriefRequest:
    return BriefRequest(design_image=Path("designs/front.png"))


def test_a_brief_is_the_same_chain_with_its_own_task_and_rules() -> None:
    codex = FakeAiProvider(name="codex", responses=['{"brief": ""}', '{"brief": "Mountains."}'])

    drafted = orchestrator.generate_brief(_brief_request(), "Describe it.", [codex])

    assert drafted.brief == "Mountains."
    assert codex.tasks == [build_brief_task("Describe it.", _brief_request())] * 2
    assert any("must not be empty" in reason for reason in codex.repairs[1].reasons)
