"""A scripted engine stage and a hand-built plan, for tests of what ``execute``
and ``apply_listings`` do around stages rather than what any real stage does; and
:class:`StageRun`, for tests of the real ones."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

from etsy_listings.core.engine.apply import execute
from etsy_listings.core.engine.change import Plan, StagePlan, StageWork, Verdict
from etsy_listings.core.engine.context import RunContext
from etsy_listings.core.engine.lock import Lockfile
from etsy_listings.core.engine.plan import PlannedRun, StageState, build_plan
from etsy_listings.core.engine.stage import Stage, StageApplyResult
from etsy_listings.core.errors import UserFacingError

from tests.support.builders import FIXTURE_LISTING, a_lock, edit_listing


@dataclass
class StageRun:
    """The fixture listing planned and applied through ``stages``, each apply's
    lockfile carried into whatever comes next."""

    ctx: RunContext
    stages: Sequence[Stage[Any, Any, Any]]
    lock: Lockfile = field(default_factory=a_lock)

    def edit(self, **fields: Any) -> None:
        edit_listing(self.ctx.workspace.root, **fields)

    def planned(self) -> PlannedRun:
        return build_plan(self.ctx, FIXTURE_LISTING, self.lock, self.stages)

    def plan(self) -> StagePlan:
        """What the last stage would do."""
        return self.planned().plan.stage_plans[-1]

    def apply(self, planned: PlannedRun | None = None) -> Lockfile:
        self.lock = execute(self.ctx, planned or self.planned(), self.lock)
        return self.lock


class ScriptedApplied(BaseModel, extra="ignore"):
    ok: bool = True


@dataclass
class ScriptedStage(Stage[Any, ScriptedApplied, Any]):
    """A stage that plans ``verdict`` and, when applied, reports ``remote``,
    refuses (``fails``) or raises a bare defect (``defect``).

    It implements the whole `Stage` protocol, so it runs through ``execute``
    with :func:`planned_run` or through ``apply_listings``'s real planning.
    """

    name: str
    local: bool = True
    applied_model: type[ScriptedApplied] = ScriptedApplied
    remote: dict[str, Any] = field(default_factory=dict)
    verdict: Literal["work", "refused", "idle"] = "work"
    fails: bool = False
    defect: bool = False

    def desired(
        self, ctx: RunContext, listing: str, applied: ScriptedApplied | None
    ) -> dict[str, Any]:
        return {"stage": self.name}

    def read_live(
        self, ctx: RunContext, listing: str, lock: Lockfile, applied: ScriptedApplied | None
    ) -> None:
        return None

    def plan(self, desired: Any, applied: Any, live: Any) -> Verdict:
        if self.verdict == "refused":
            return Verdict.refused(f"{self.name} cannot run")
        if self.verdict == "idle":
            return Verdict.no_work()
        return Verdict.work(f"{self.name} has work to do")

    def apply(
        self, ctx: RunContext, desired: Any, applied: Any, live: Any, lock: Lockfile
    ) -> StageApplyResult:
        if self.fails:
            raise UserFacingError(f"{self.name} refused")
        if self.defect:
            raise RuntimeError(f"connection to internal-db-host refused for {self.name}")
        return StageApplyResult(applied={"ok": True}, remote=self.remote)


def planned_run(
    *stages: ScriptedStage, listing: str = FIXTURE_LISTING, idle: bool = False
) -> PlannedRun:
    """A `PlannedRun` built by hand: ``execute`` never re-asks a stage
    anything, so it needs no real ``build_plan`` walk. Every stage has work,
    or with ``idle`` none does."""
    stage_plans = tuple(
        StagePlan.no_work(s.name)
        if idle
        else StagePlan.work(s.name, StageWork(f"{s.name} has work to do"))
        for s in stages
    )
    return PlannedRun(
        plan=Plan(listing=listing, is_live=False, etsy_listing_id=None, stage_plans=stage_plans),
        states=tuple(
            StageState(stage=s, desired={"stage": s.name}, applied=None, live=None, stage_plan=sp)
            for s, sp in zip(stages, stage_plans, strict=True)
        ),
    )
