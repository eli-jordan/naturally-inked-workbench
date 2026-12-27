"""``ai/models.py``: the request and the budget the AI tasks pass between their own
layers.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from etsy_listings.core.ai.models import Deadline, GarmentContext, SeoRequest


def test_seo_request_is_frozen() -> None:
    request = SeoRequest(
        brief="brief",
        product_type="t-shirt",
        etsy_category="cat",
        materials=(),
        colors=(),
        garment=GarmentContext(brand="", model=""),
        design_image=Path("designs/x.png"),
    )
    with pytest.raises(FrozenInstanceError):
        request.brief = "changed"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("passed", "remaining", "expired"),
    [(0, 60.0, False), (59.5, 0.5, False), (60, 0.0, True), (75, 0.0, True)],
    ids=["at the start", "just before the cutoff", "at the cutoff", "well past it"],
)
def test_a_deadline_counts_down_on_the_monotonic_clock_and_never_below_zero(
    passed: float, remaining: float, *, expired: bool
) -> None:
    now = 1_000.0
    deadline = Deadline.starting_now(seconds=60, clock=lambda: now)

    now += passed

    assert (deadline.remaining_seconds(), deadline.expired) == (remaining, expired)


def test_a_deadline_already_behind_the_real_clock_has_nothing_left() -> None:
    assert Deadline.starting_now(seconds=-5).remaining_seconds() == 0.0
