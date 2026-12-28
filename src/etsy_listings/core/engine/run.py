from __future__ import annotations

import threading
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import UTC, datetime
from itertools import batched
from typing import TYPE_CHECKING

from etsy_listings import __about__
from etsy_listings.core.ai import ProposalStore
from etsy_listings.core.batches import BatchStore
from etsy_listings.core.config.money import Money
from etsy_listings.core.engine.apply import execute_in_turns
from etsy_listings.core.engine.change import Plan
from etsy_listings.core.engine.context import RunContext
from etsy_listings.core.engine.events import (
    EngineEventSink,
    EngineListingFailed,
    EngineListingPlanned,
    EnginePreviewRendered,
    EngineRunEvent,
    RunHooks,
    ignore_engine_event,
)
from etsy_listings.core.engine.lifecycle import after_apply
from etsy_listings.core.engine.lock import Lockfile, canonical_hash
from etsy_listings.core.engine.plan import PlannedRun, build_plan
from etsy_listings.core.engine.preview import render_pending
from etsy_listings.core.engine.remote_reads import RemoteIds
from etsy_listings.core.engine.stage import AnyStage
from etsy_listings.core.engine.stages.etsy_target import etsy_listing_id
from etsy_listings.core.engine.stages.printify_product import PRODUCT_ID_KEY
from etsy_listings.core.engine.stages.render import ImageWork, LayerWork, SceneWork
from etsy_listings.core.errors import UserFacingError

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

LISTINGS_OPEN_TOGETHER = 3
"""The owner's limit (ADR-0009): a deploy that dies leaves at most this many part-way."""


@dataclass(frozen=True)
class ListingOutcome:
    """Exactly one of ``planned`` and ``error`` is set. A failure carries no
    plan even after planning: an apply that got partway is not described by
    the plan it started from. A defect is not an ``error``: it propagates."""

    listing: str
    planned: PlannedRun | None = None
    error: UserFacingError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class RunReport:
    outcomes: tuple[ListingOutcome, ...]

    @property
    def failed(self) -> bool:
        return any(not outcome.ok for outcome in self.outcomes)

    @property
    def failures(self) -> tuple[ListingOutcome, ...]:
        return tuple(outcome for outcome in self.outcomes if not outcome.ok)


def fully_applied(outcome: ListingOutcome, lock: Lockfile) -> bool:
    """ADR-0050's *full success*; ``lock`` is the lockfile the apply left."""
    if not outcome.ok or outcome.planned is None:
        return False
    if any(stage_plan.blocked for stage_plan in outcome.planned.plan.stage_plans):
        return False
    return lock.incomplete is None


def _never_stop() -> bool:
    return False


class StalePlanError(UserFacingError):
    def __init__(self, listing: str, planned: PlannedRun) -> None:
        self.listing = listing
        self.planned = planned
        super().__init__(
            f"{listing} changed since it was planned. Plan again to review the current version."
        )


def plan_fingerprint(plan: Plan) -> str:
    reviewed = replace(
        plan, stage_plans=tuple(sp for sp in plan.stage_plans if not sp.chosen_at_apply)
    )
    return canonical_hash(_canonical_dataclass(reviewed))


def _canonical_dataclass(value: DataclassInstance) -> dict[str, object]:
    return {
        f.name: _canonical(getattr(value, f.name))
        for f in fields(value)
        if not f.metadata.get("unhashed")
    }


def _canonical(value: object) -> object:
    """``value`` as the ``dict``/``list``/scalar tree ``canonical_hash`` hashes.
    ``Money`` is checked first: it is a dataclass too, and a plan shows the
    string a listing wrote, not its ``Decimal`` amount."""
    if isinstance(value, Money):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return _canonical_dataclass(value)
    if isinstance(value, list | tuple):
        return [_canonical(item) for item in value]
    return value


def plan_listings(
    ctx: RunContext,
    listings: Sequence[str],
    stages: list[AnyStage],
    *,
    hooks: RunHooks = RunHooks(),
) -> RunReport:
    with ctx.with_run_caches().reading_ahead(_remote_ids(ctx, listings)) as run_ctx:

        def work(listing: str) -> PlannedRun:
            planned = build_plan(
                run_ctx, listing, _read_lock(run_ctx, listing), stages, on_event=hooks.on_event
            )
            hooks.on_event(EngineListingPlanned(listing, planned.plan))
            return planned

        return _over(listings, work, hooks.on_event, should_stop=hooks.should_stop)


def _remote_ids(ctx: RunContext, listings: Iterable[str]) -> Iterator[RemoteIds]:
    for listing in listings:
        # A lockfile that can't be read is reported when its listing's turn comes.
        with suppress(OSError, ValueError):
            lock = _read_lock(ctx, listing)
            product_id = lock.remote.get(PRODUCT_ID_KEY)
            yield RemoteIds(etsy_listing_id(lock), str(product_id) if product_id else None)


def preview_listing(
    ctx: RunContext,
    planned: PlannedRun,
    on_event: EngineEventSink = ignore_engine_event,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    listing = planned.plan.listing
    render_pending(
        ctx,
        planned,
        should_stop=should_stop or _never_stop,
        on_ready=lambda work: on_event(_rendered(listing, work)),
    )


def _rendered(listing: str, work: ImageWork) -> EnginePreviewRendered:
    if isinstance(work, LayerWork):
        scene = work.scene
        # A canvas has no template: the waiting previews are matched by entry, not by scene.
        template, colour = (
            (scene.template, scene.colour) if isinstance(scene, SceneWork) else (scene.key, None)
        )
        return EnginePreviewRendered(listing, template, colour, (work.entry_id,), layers=True)
    return EnginePreviewRendered(listing, work.template, work.colour, work.entries)


class _StopLatch:
    """`execute_in_turns` breaks out the first time ``should_stop`` answers True, so
    remembering that answer is knowing it stopped."""

    def __init__(self, stop: Callable[[], bool]) -> None:
        self._stop = stop
        self.halted = False

    def __call__(self) -> bool:
        self.halted = self.halted or self._stop()
        return self.halted


@dataclass(frozen=True)
class _ApplyListing:
    ctx: RunContext
    stages: list[AnyStage]
    hooks: RunHooks
    expect: Mapping[str, str] | None

    def __call__(self, listing: str) -> Generator[None, None, PlannedRun]:
        ctx, on_event = self.ctx, self.hooks.on_event
        lock = _read_lock(ctx, listing)
        with ctx.reading_ahead(_remote_ids(ctx, [listing])) as plan_ctx:
            planned = build_plan(plan_ctx, listing, lock, self.stages, on_event=on_event)
        self._check_expected(listing, planned)
        on_event(EngineListingPlanned(listing, planned.plan))
        lock_file = ctx.workspace.lock_file(listing)
        stop_here = _StopLatch(self.hooks.should_stop)
        applied = yield from execute_in_turns(
            ctx,
            planned,
            lock,
            hooks=RunHooks(on_event, stop_here),
            record=lambda updated: updated.write(lock_file),
        )
        if stop_here.halted:
            return planned
        after_apply(ctx, listing, planned)
        if fully_applied(ListingOutcome(listing=listing, planned=planned), applied):
            ProposalStore(ctx.workspace).remove(listing)
            if ctx.workspace.listing_file(listing).is_file():
                BatchStore(ctx.workspace).mark_deployed(listing)
        return planned

    def _check_expected(self, listing: str, planned: PlannedRun) -> None:
        if self.expect is not None and listing in self.expect:
            fingerprint = plan_fingerprint(planned.plan)
            if fingerprint != self.expect[listing]:
                raise StalePlanError(listing, planned)


def apply_listings(
    ctx: RunContext,
    listings: Sequence[str],
    stages: list[AnyStage],
    *,
    hooks: RunHooks = RunHooks(),
    expect: Mapping[str, str] | None = None,
) -> RunReport:
    hooks = replace(hooks, on_event=_one_at_a_time(hooks.on_event))
    apply = _ApplyListing(ctx.with_run_caches(), stages, hooks, expect)
    turns = [_Turn(listing, apply(listing), hooks.on_event) for listing in listings]
    outcomes: list[ListingOutcome] = []
    for group in batched(turns, LISTINGS_OPEN_TOGETHER):
        outcomes += _together(group, hooks.should_stop)
    return RunReport(outcomes=tuple(outcomes))


def _one_at_a_time(on_event: EngineEventSink) -> EngineEventSink:
    """The images of the listings in a group report from threads of their own."""
    reporting = threading.Lock()

    def report(event: EngineRunEvent) -> None:
        with reporting:
            on_event(event)

    return report


@dataclass
class _Turn:
    listing: str
    work: Generator[None, None, PlannedRun]
    on_event: EngineEventSink
    outcome: ListingOutcome | None = None

    def until_it_waits(self) -> None:
        try:
            next(self.work)
        except StopIteration as ended:
            self.outcome = ListingOutcome(listing=self.listing, planned=ended.value)
        except UserFacingError as exc:
            self.on_event(EngineListingFailed(self.listing, exc))
            self.outcome = ListingOutcome(listing=self.listing, error=exc)


def _together(turns: Iterable[_Turn], should_stop: Callable[[], bool]) -> list[ListingOutcome]:
    """Each listing in turn up to where it next waits, round after round. A stop starts no
    more of them, and a defect in one closes the others where they wait."""
    started: list[_Turn] = []
    try:
        for turn in turns:
            if should_stop():
                break
            started.append(turn)
            turn.until_it_waits()
        while waiting := [turn for turn in started if turn.outcome is None]:
            for turn in waiting:
                turn.until_it_waits()
        return [turn.outcome for turn in started if turn.outcome is not None]
    finally:
        for turn in started:
            turn.work.close()


def _over(
    listings: Sequence[str],
    work: Callable[[str], PlannedRun],
    on_event: EngineEventSink,
    *,
    should_stop: Callable[[], bool] = _never_stop,
) -> RunReport:
    outcomes: list[ListingOutcome] = []
    for listing in listings:
        if should_stop():
            break
        try:
            planned = work(listing)
        except UserFacingError as exc:
            on_event(EngineListingFailed(listing, exc))
            outcomes.append(ListingOutcome(listing=listing, error=exc))
        else:
            outcomes.append(ListingOutcome(listing=listing, planned=planned))
    return RunReport(outcomes=tuple(outcomes))


def _read_lock(ctx: RunContext, listing: str) -> Lockfile:
    """An empty one is stamped now so it is well-formed; ``execute`` re-stamps
    it with the version and time that applied it."""
    existing = Lockfile.read(ctx.workspace.lock_file(listing))
    if existing is not None:
        return existing
    return Lockfile.empty(
        tool_version=__about__.VERSION,
        applied_at=datetime.now(UTC).isoformat(),
    )
