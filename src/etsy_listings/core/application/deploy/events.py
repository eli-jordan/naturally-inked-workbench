"""What a deploy run's page is sent of a plan: the engine's own values, with each stage's
snapshot typed by its stage name."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from etsy_listings.core.engine.change import Drift, StageOutcome
from etsy_listings.core.engine.stages.etsy_listing import EtsyListingSnapshot
from etsy_listings.core.engine.stages.etsy_media import EtsyMediaSnapshot
from etsy_listings.core.engine.stages.etsy_videos import EtsyVideosSnapshot
from etsy_listings.core.engine.stages.printify_product import ProductSnapshot
from etsy_listings.core.engine.stages.publish import PublishSnapshot
from etsy_listings.core.engine.stages.render import RenderSnapshot

RunKind = Literal["plan", "apply"]
RunScope = Literal["listings", "workspace", "batch"]
PlanRunPhase = Literal[
    "queued", "planning", "planned", "previewing", "ready", "failed", "cancelled"
]
ApplyRunPhase = Literal["queued", "applying", "applied", "failed", "stale"]
RunPhase = PlanRunPhase | ApplyRunPhase
TERMINAL_PHASES: frozenset[RunPhase] = frozenset(
    {"ready", "applied", "failed", "stale", "cancelled"}
)


class StagePlanView[Name: str, Snapshot](BaseModel):
    model_config = ConfigDict(from_attributes=True, use_attribute_docstrings=True)

    stage: Name
    outcome: StageOutcome
    drift: tuple[Drift, ...] = ()
    group: str | None = None
    """The engine's answer, so the review nests ``etsy_videos`` under
    ``etsy_media`` without inferring it from a name."""
    snapshot: Snapshot | None = None


class RenderStagePlan(StagePlanView[Literal["render"], RenderSnapshot]): ...


class ProductStagePlan(StagePlanView[Literal["printify_product"], ProductSnapshot]): ...


class PublishStagePlan(StagePlanView[Literal["publish"], PublishSnapshot]): ...


class EtsyListingStagePlan(StagePlanView[Literal["etsy_listing"], EtsyListingSnapshot]): ...


class EtsyMediaStagePlan(StagePlanView[Literal["etsy_media"], EtsyMediaSnapshot]): ...


class EtsyVideosStagePlan(StagePlanView[Literal["etsy_videos"], EtsyVideosSnapshot]): ...


class RetractStagePlan(StagePlanView[Literal["retract"], None]): ...


class EtsyActivateStagePlan(StagePlanView[Literal["etsy_activate"], None]): ...


class EtsyDraftStagePlan(StagePlanView[Literal["etsy_draft"], None]): ...


class EtsyInventoryStagePlan(StagePlanView[Literal["etsy_inventory"], None]): ...


class EtsyPropertiesStagePlan(StagePlanView[Literal["etsy_properties"], None]): ...


class EtsyPersonalizationStagePlan(StagePlanView[Literal["etsy_personalization"], None]): ...


AnyStagePlanView = Annotated[
    RenderStagePlan
    | ProductStagePlan
    | PublishStagePlan
    | EtsyListingStagePlan
    | EtsyMediaStagePlan
    | EtsyVideosStagePlan
    | RetractStagePlan
    | EtsyActivateStagePlan
    | EtsyDraftStagePlan
    | EtsyInventoryStagePlan
    | EtsyPropertiesStagePlan
    | EtsyPersonalizationStagePlan,
    Field(discriminator="stage"),
]


class PlanView(BaseModel, use_attribute_docstrings=True, from_attributes=True):
    listing: str
    is_live: bool
    etsy_listing_id: int | None
    stage_plans: tuple[AnyStagePlanView, ...]
    publishable: bool = False
    """An apply that opts in to publishing would make this listing live on
    Etsy (``Plan.publishable``)."""
