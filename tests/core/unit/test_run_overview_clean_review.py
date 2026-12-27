"""Clean and blocked listings stay distinct in a finished review's work summary."""

from __future__ import annotations

import pytest

from etsy_listings.core.application.deploy.events import PlanView
from etsy_listings.core.application.deploy.run_overview import run_overview
from etsy_listings.core.application.deploy.run_view import ListingRunView, RunView
from etsy_listings.core.engine.change import Plan, StageBlocked, StageIdle, StagePlan

BLOCKED = StageBlocked(message="The design is missing.")
CLEAN = StageIdle()


@pytest.mark.parametrize(
    ("outcomes", "nothing_to_do"),
    [((BLOCKED,), False), ((CLEAN,), True), ((CLEAN, BLOCKED), False)],
    ids=["blocked-only", "clean", "clean-and-blocked"],
)
def test_only_a_clean_review_has_nothing_to_do(
    outcomes: tuple[StageBlocked | StageIdle, ...], *, nothing_to_do: bool
) -> None:
    plans = [
        PlanView.model_validate(
            Plan(
                listing=f"shirt-{index}",
                is_live=True,
                etsy_listing_id=1,
                stage_plans=(StagePlan("render", outcome=outcome),),
            )
        )
        for index, outcome in enumerate(outcomes)
    ]
    view = RunView(
        phase="ready",
        reviewed_listing_order=tuple(plan.listing for plan in plans),
        listings={plan.listing: ListingRunView(plan=plan, reviewed_plan=plan) for plan in plans},
    )

    overview = run_overview(view)

    assert overview.work.nothing_to_do is nothing_to_do
    assert overview.work_publishing.nothing_to_do is nothing_to_do
