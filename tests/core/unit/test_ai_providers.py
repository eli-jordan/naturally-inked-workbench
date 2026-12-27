"""``ai/providers.py``: the narrow `AiProvider` protocol the Codex and Claude
adapters implement (PR4), and `FakeAiProvider`, the scriptable double this
PR's own contract fixtures and every orchestration test use instead
(implementation plan, item 6: "no real CLI call is needed in unit or CI
tests").

What crosses that protocol is a `ProviderTask` -- assembled prompt text, a
response schema and one image -- and nothing that says which AI feature
asked. These tests build tasks directly rather than through
`build_seo_task`/`build_brief_task`, since a provider is exactly the layer
that cannot tell the difference.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from etsy_listings.core.ai.models import (
    Deadline,
    ProviderReadiness,
    ProviderTask,
    RawProviderResult,
)
from etsy_listings.core.ai.providers import AiProvider, FakeAiProvider


def _generate(provider: AiProvider) -> RawProviderResult:
    task = ProviderTask(
        prompt_text="do the thing",
        response_schema={"type": "object"},
        design_image=Path("designs/x.png"),
    )
    return provider.generate(task, Deadline.starting_now(seconds=60))


def test_the_fake_provider_is_ready_unless_told_otherwise() -> None:
    not_ready = ProviderReadiness(ready=False, reason="no CLI")
    assert FakeAiProvider(name="codex").readiness() == ProviderReadiness(ready=True)
    assert FakeAiProvider(name="codex", ready=not_ready).readiness() == not_ready


def test_the_fake_provider_answers_in_order_and_refuses_a_call_too_many() -> None:
    provider = FakeAiProvider(name="codex", responses=["malformed", "{}"])

    assert _generate(provider) == RawProviderResult(provider="codex", raw_output="malformed")
    assert _generate(provider).raw_output == "{}"
    with pytest.raises(AssertionError):
        _generate(provider)
