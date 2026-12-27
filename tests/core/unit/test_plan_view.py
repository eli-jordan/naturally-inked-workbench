"""What a run's page is sent of a plan: JSON at any depth, each stage's own snapshot."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import PureWindowsPath
from typing import Any

import pytest
from pydantic import ValidationError

from etsy_listings.core.application.deploy.events import PlanView
from etsy_listings.core.config.money import Money
from etsy_listings.core.engine.change import (
    Action,
    Drift,
    FieldChange,
    ListChange,
    MediaChange,
    Plan,
    PriceChange,
    StagePlan,
    StageWork,
)
from etsy_listings.core.engine.stages import STAGES
from etsy_listings.core.engine.stages.publish import PublishSnapshot

PRICE = Money(Decimal(349), "NOK")
RAISED = Money(Decimal(399), "NOK")


@dataclass(frozen=True)
class _Size:
    name: str
    price: Money


def _served(stage_plan: StagePlan) -> dict[str, Any]:
    plan = Plan("tee", is_live=False, etsy_listing_id=None, stage_plans=(stage_plan,))
    return PlanView.model_validate(plan).model_dump(mode="json")["stage_plans"][0]


def test_changes_actions_and_drift_are_served_as_json() -> None:
    changes = (
        FieldChange(
            "x",
            {"file": PureWindowsPath("a\\b.png"), "sizes": (_Size("M", PRICE),)},
            PublishSnapshot(),
        ),
        ListChange("colors", added=("navy",), removed=()),
        PriceChange("M", before=PRICE, after=RAISED),
        MediaChange(0, before="old.png", after="new.png"),
    )
    action = Action("render", inputs=("a.png",), outputs=("b.png",), missing_outputs=("b.png",))
    work = StageWork("changed", changes, (action,))
    drift = (Drift("section", 1, 2, last_applied_label="A", live_label="B"),)

    served = _served(StagePlan.work("etsy_listing", work, drift=drift))

    outcome = served["outcome"]
    assert [change["kind"] for change in outcome["changes"]] == ["field", "list", "price", "media"]
    sizes = [{"name": "M", "price": "349 NOK"}]
    assert outcome["changes"][0]["before"] == {"file": "a/b.png", "sizes": sizes}
    assert outcome["changes"][0]["after"] == {"below_cost": []}
    assert (outcome["changes"][2]["before"], outcome["changes"][2]["after"]) == (
        "349 NOK",
        "399 NOK",
    )
    assert outcome["actions"] == [
        {
            "description": "render",
            "inputs": ["a.png"],
            "outputs": ["b.png"],
            "missing_outputs": ["b.png"],
        }
    ]
    assert (served["drift"][0]["last_applied_label"], served["drift"][0]["live_label"]) == (
        "A",
        "B",
    )


def test_a_blocked_stage_is_served_with_its_reason() -> None:
    served = _served(StagePlan.block("publish", "no shop"))

    assert served["outcome"] == {"message": "no shop", "type": "blocked"}


@pytest.mark.parametrize("stage", [stage.name for stage in STAGES])
def test_every_stage_can_be_served(stage: str) -> None:
    assert _served(StagePlan.no_work(stage))["stage"] == stage


@pytest.mark.parametrize("stage", ["bogus", "retract", "render"])
def test_a_snapshot_or_stage_the_page_does_not_know_is_refused(stage: str) -> None:
    with pytest.raises(ValidationError):
        _served(StagePlan.no_work(stage, snapshot=PublishSnapshot()))
