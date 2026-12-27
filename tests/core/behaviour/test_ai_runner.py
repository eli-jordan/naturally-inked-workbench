"""One AI run end to end on its own thread (features/market-seo-20260924/spec.md, *The chain*,
*Failures* and *AI runs*; implementation plan, PR 5): brief, query
extraction and market search, then the proposal.

Every test drives :class:`~etsy_listings.core.application.ai.runner.AiRunner` against
the fixture workspace, a :class:`~tests.support.ai_runs.ChainProvider` and
the in-memory Etsy market, and reads the run back through its events and
steps -- the same things the SSE stream and the indicator read. The step
sequences are the *Scenarios* table in ``features/market-seo-20260924/interactions.md``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

import pytest
import yaml

from etsy_listings.core.ai.errors import SeoTryAgainError
from etsy_listings.core.ai.models import ProviderTask
from etsy_listings.core.ai.proposals import ProposalRecord, ProposalStore
from etsy_listings.core.application.ai.events import STEP_IDS, AiStepEvent, StepId
from etsy_listings.core.application.ai.registry import AiRun, AiRunRegistry, RunOrigin
from etsy_listings.core.application.ai.runner import CANCELLED, AiRunner, timeout_message
from etsy_listings.core.application.ai.t3_provider import T3Provider, t3_providers
from etsy_listings.core.clients.etsy.fakes import FakeEtsyMarketClient, server_error
from etsy_listings.core.errors import INTERNAL_ERROR_MESSAGE
from etsy_listings.core.listing_artifacts import remove_listing
from etsy_listings.core.market import snapshot as market_snapshot
from etsy_listings.core.market.block import MARKET_BEGIN
from etsy_listings.core.market.snapshot import MarketSnapshot
from etsy_listings.core.workspace.listing_documents import ListingDocuments
from etsy_listings.core.workspace.sqlite import cache_db
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.ai_runs import (
    DRAFTED_BRIEF,
    QUERIES,
    TODAY,
    ChainProvider,
    Task,
    seed_prompts,
    seeded_market,
    wait_for,
    wait_until_finished,
)
from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.builders import edit_listing, set_etsy_shop_id
from tests.support.cli_host import ScriptedCliHost
from tests.support.t3 import T3_PATH, THREAD, t3_waited

SELLER_BRIEF = "The seller's own words about the sunset design."
NOT_STARTED = "Not started"


class BlockingSearch(FakeEtsyMarketClient):
    """A market whose searches wait for the latest run's cancel event."""

    def __init__(self, registry: AiRunRegistry) -> None:
        super().__init__()
        self.registry = registry
        self.searching = threading.Event()

    def search_active(self, query: str, *, limit: int = 25):
        self.searching.set()
        self.registry.latest(LISTING).cancel_event.wait(10)
        return super().search_active(query, limit=limit)


class Chain:
    """A runner over the fixture workspace, and what it was given."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.workspace = Workspace.discover(root_override=root)
        self.settings = self.workspace.settings_file()
        self.registry = AiRunRegistry()
        self.documents = ListingDocuments(self.workspace)
        self.provider = ChainProvider()
        self.market: FakeEtsyMarketClient | None = seeded_market()
        self.seconds = 0.0
        self.proposals = ProposalStore(self.workspace)
        self.runner = AiRunner(
            workspace=self.workspace,
            registry=self.registry,
            providers=lambda _workspace, _ai: [self.provider],
            market_client=lambda _workspace: self.market,
            proposals=self.proposals,
            now=lambda: TODAY,
            monotonic=lambda: self.seconds,
            watch_interval=0.01,
        )

    def start(self, *, draft_brief: bool = False, origin: RunOrigin = "manual") -> AiRun:
        run = self.registry.create(LISTING, draft_brief=draft_brief, origin=origin)
        assert isinstance(run, AiRun)
        self.runner.start(run)
        return run

    def run(self, *, draft_brief: bool = False, origin: RunOrigin = "manual") -> AiRun:
        return wait_until_finished(self.start(draft_brief=draft_brief, origin=origin))

    def held(self, step: Task, *, draft_brief: bool = False) -> AiRun:
        """A run whose ``step`` call has begun and waits at its gate."""
        self.provider.gate(step)
        run = self.start(draft_brief=draft_brief)
        wait_for(self.provider.started[step].is_set)
        return run

    def edit(self, **changes: object) -> None:
        edit_listing(self.root, **changes)

    def limits(self, *, step: int, run: int) -> None:
        self.settings.write_text(
            f"ai:\n  providers: [{{name: codex}}]\n"
            f"  step_limit_minutes: {step}\n  run_limit_minutes: {run}\n",
            encoding="utf-8",
        )

    def break_search(self) -> None:
        assert self.market is not None
        self.market.fail("search_active", server_error(503), times=12)
        with cache_db(self.workspace).write() as conn:
            conn.execute("DELETE FROM derived WHERE key LIKE 'search:%'")

    def saved_brief(self) -> str:
        return self.workspace.load_listing(LISTING).brief

    def snapshot(self) -> MarketSnapshot | None:
        return market_snapshot.load(self.workspace, LISTING)

    def proposal(self) -> ProposalRecord | None:
        return self.proposals.load(LISTING)


@pytest.fixture
def chain(workspace_root: Path) -> Iterator[Chain]:
    seed_prompts(workspace_root)
    chain = Chain(workspace_root)
    yield chain
    chain.runner.shutdown()


def _histories(run: AiRun) -> list[list[str]]:
    steps = [event for event in run.events if isinstance(event, AiStepEvent)]
    return [[event.state for event in steps if event.id == step] for step in STEP_IDS]


def _types(run: AiRun) -> list[str]:
    return [event.type for event in run.events]


def _event(run: AiRun, type_: str) -> dict:
    return next(event for event in run.events if event.type == type_).model_dump()


def _message(run: AiRun) -> str:
    return run.events[-1].model_dump()["message"]


def _details(run: AiRun) -> list[str | None]:
    return [step.detail for step in run.steps]


def _states(run: AiRun) -> list[str]:
    return [step.state for step in run.steps]


def _stays(run: AiRun, predicate: Callable[[], bool], *, seconds: float) -> bool:
    with run.condition:
        return not run.condition.wait_for(lambda: not predicate(), timeout=seconds)


# ---------------------------------------------------------------- scenarios


def test_the_auto_chain_drafts_the_brief_then_researches_then_proposes(chain: Chain) -> None:
    chain.edit(brief="")

    run = chain.run(draft_brief=True)

    assert run.phase == "done"
    assert _histories(run) == [
        ["pending", "active", "done"],
        ["pending", "active", "active", "done"],
        ["pending", "active", "done"],
    ]
    assert _details(run) == [
        "Drafted from take-a-hike.png",
        "3 listings scored, from 3 found",
        "3 titles, 20 tags, 3 leads to review",
    ]
    assert _types(run)[:3] == ["step", "step", "step"]
    announced = [type_ for type_ in _types(run) if type_ != "step"]
    assert announced == ["brief", "queries", "market", "proposal", "phase"]
    brief, market, proposal = (_event(run, type_) for type_ in ("brief", "market", "proposal"))
    assert (brief["text"], brief["written"]) == (DRAFTED_BRIEF, True)
    assert _event(run, "queries")["queries"] == list(QUERIES)
    assert (market["snapshot"]["scored"], market["snapshot"]["searched_at"]) == (3, TODAY)
    assert proposal["proposal"]["titles"][0] == "Retro Sunset Hike Tee"
    assert proposal["snapshot"]["brief"] == DRAFTED_BRIEF
    assert chain.saved_brief() == DRAFTED_BRIEF
    assert chain.snapshot().model_dump() == market["snapshot"]

    assert chain.provider.calls == ["brief", "queries", "seo"]
    queries, seo = chain.provider.task("queries"), chain.provider.task("seo")
    assert DRAFTED_BRIEF in queries.prompt_text
    assert "Unisex Garment-Dyed T-shirt" in queries.prompt_text
    assert MARKET_BEGIN in seo.prompt_text
    assert "Retro Sunset Hiking Shirt Tee" in seo.prompt_text


@pytest.mark.parametrize("draft_brief", [False, True], ids=["the button", "the auto chain"])
def test_a_brief_the_seller_wrote_is_kept_and_its_step_skipped(
    chain: Chain, *, draft_brief: bool
) -> None:
    written = chain.saved_brief()

    run = chain.run(draft_brief=draft_brief)

    assert run.phase == "done"
    assert _histories(run) == [
        ["skipped"],
        ["pending", "active", "active", "done"],
        ["pending", "active", "done"],
    ]
    assert _details(run)[0] == "You wrote the brief, so it was kept"
    assert chain.provider.calls == ["queries", "seo"]
    assert chain.saved_brief() == written


def test_a_finished_run_caches_the_proposal_it_announced(chain: Chain) -> None:
    """ADR-0049: the record is written before the event, for every run, so the
    proposal outlives the run, the registry and the server."""
    announced = _event(chain.run(), "proposal")

    cached = chain.proposal()
    assert cached.origin == "manual"
    for part in ("generated_at", "proposal", "snapshot", "resolution"):
        assert cached.model_dump()[part] == announced[part]
    assert announced["stale"] == {"is_stale": False, "reasons": []}


def test_the_representative_design_is_sent_whatever_the_key_order(chain: Chain) -> None:
    """The one image is the representative artwork -- ``on-light`` before
    ``on-dark`` -- never whichever key a file happens to list first (ADR-0053)."""
    (chain.root / "designs" / "alternate.png").write_bytes(b"alternate")
    primary, secondary = "designs/take-a-hike.png", "designs/alternate.png"

    chain.edit(design={"on-dark": secondary, "on-light": primary})
    chain.run()
    chain.edit(design={"on-light": primary, "on-dark": secondary, "moss": secondary})
    chain.run()

    assert chain.provider.calls == ["queries", "seo"] * 2
    assert {task.design_image.name for task in chain.provider.tasks} == {"take-a-hike.png"}


def test_no_comparable_listings_is_a_warning_and_the_proposal_goes_ahead(chain: Chain) -> None:
    chain.market = seeded_market(comparable=False)

    run = chain.run()

    assert run.phase == "done"
    assert _histories(run)[1:] == [
        ["pending", "active", "active", "warning"],
        ["pending", "active", "done"],
    ]
    assert _details(run)[1] == "No comparable listings found, even with filters relaxed"
    writing = [e for e in run.events if isinstance(e, AiStepEvent) and e.state == "active"][-1]
    assert writing.detail == "Writing from the design and brief alone"
    assert MARKET_BEGIN not in chain.provider.task("seo").prompt_text
    assert chain.snapshot().empty is True


# ----------------------------------------------------------------- failures


def _fails(step: Task, error: Exception) -> Callable[[Chain], None]:
    return lambda chain: chain.provider.failures.update({step: error})


def _no_etsy_key(chain: Chain) -> None:
    chain.market = None


@pytest.mark.parametrize(
    ("break_step", "failed", "message", "calls"),
    [
        (_fails("brief", SeoTryAgainError("codex: no brief")), "brief", "codex: no brief", 1),
        (
            _fails("queries", SeoTryAgainError("codex: malformed queries")),
            "market",
            "codex: malformed queries",
            2,
        ),
        (Chain.break_search, "market", "Etsy market search failed: ", 2),
        (_no_etsy_key, "market", "Etsy market search failed: no Etsy API key is configured; ", 2),
        (
            _fails("seo", SeoTryAgainError("codex: still malformed")),
            "seo",
            "codex: still malformed",
            3,
        ),
        (_fails("seo", KeyError("internal detail")), "seo", INTERNAL_ERROR_MESSAGE, 3),
    ],
    ids=["brief", "queries", "search", "no Etsy key", "proposal", "defect"],
)
def test_a_failed_step_fails_the_run_and_nothing_after_it_starts(
    chain: Chain,
    break_step: Callable[[Chain], None],
    failed: StepId,
    message: str,
    calls: int,
) -> None:
    chain.edit(brief="")
    break_step(chain)

    run = chain.run(draft_brief=True)

    at = STEP_IDS.index(failed)
    after = len(STEP_IDS) - at - 1
    assert run.phase == "failed"
    assert _states(run) == ["done"] * at + ["failed"] + ["pending"] * after
    assert _histories(run)[at][:2] == ["pending", "active"]
    assert _message(run).startswith(message)
    assert _details(run)[at:] == [_message(run)] + [NOT_STARTED] * after
    assert chain.provider.calls == ["brief", "queries", "seo"][:calls]
    if "Etsy market search" not in message and failed != "seo":
        assert chain.market.calls == [], "nothing is searched without the three queries"
    assert ("market" in _types(run)) is (failed == "seo")
    assert "proposal" not in _types(run)
    assert chain.saved_brief() == ("" if failed == "brief" else DRAFTED_BRIEF)


@pytest.mark.parametrize(
    "break_step", [Chain.break_search, _fails("seo", SeoTryAgainError("codex: still malformed"))]
)
def test_a_failed_run_keeps_what_the_last_one_saved(
    chain: Chain, break_step: Callable[[Chain], None]
) -> None:
    assert chain.run().phase == "done"
    kept = chain.snapshot(), chain.proposal()
    assert None not in kept
    break_step(chain)

    assert chain.run().phase == "failed"

    assert (chain.snapshot(), chain.proposal()) == kept


def _breaks_in_capture(workspace: object, settings: object) -> list[ChainProvider]:
    raise RuntimeError("factory broke")


@pytest.mark.parametrize(
    ("spoil", "words"),
    [
        (
            lambda chain: chain.settings.write_text(
                "ai:\n  step_limit_minutes: 10\n  run_limit_minutes: 20\n", encoding="utf-8"
            ),
            ("settings.yaml", "ai.run_limit_minutes"),
        ),
        (
            lambda chain: chain.settings.write_text(
                "market_seo: {weights: {reviews: 0, favourites_per_day: 0, search_rank: 0, "
                "views_per_day: 0, shop_sales: 0, shop_rating: 0}}\n",
                encoding="utf-8",
            ),
            ("at least one market_seo weight must be above zero",),
        ),
        (
            lambda chain: chain.edit(design={"default": "../outside-artwork.png"}),
            ("../outside-artwork.png",),
        ),
        (
            lambda chain: setattr(chain.runner, "providers", _breaks_in_capture),
            (INTERNAL_ERROR_MESSAGE,),
        ),
    ],
    ids=["limits that clash", "weights all zero", "design outside", "no providers"],
)
def test_a_run_that_cannot_start_ends_with_the_reason_and_calls_no_provider(
    chain: Chain, spoil: Callable[[Chain], None], words: tuple[str, ...]
) -> None:
    """A run captures its limits and weights from ``settings.yaml`` at start (ADR-0057)."""
    spoil(chain)

    run = chain.run()

    assert run.phase == "failed"
    assert [word for word in words if word not in _message(run)] == []
    assert chain.provider.calls == []


# ------------------------------------------------- edits while a run is going


def test_a_listing_deleted_while_its_proposal_is_written_caches_nothing(chain: Chain) -> None:
    chain.provider.during["seo"] = lambda: remove_listing(chain.workspace, LISTING)

    chain.run()

    assert chain.proposal() is None


def test_a_stop_while_the_proposal_waits_for_the_lock_caches_nothing(chain: Chain) -> None:
    """A delete stops the run, then takes the listing's lock to clean up.
    A proposal that was already queued on that lock must not land
    after the cleanup."""
    run = chain.held("seo")

    with chain.documents.lock(LISTING):
        chain.provider.gates["seo"].set()
        threading.Event().wait(0.2)  # the chain reaches the lock and waits
        run.request_stop("cancelled")
    wait_until_finished(run)

    assert run.phase == "cancelled"
    assert chain.proposal() is None


def test_an_edit_during_generation_is_judged_against_the_prepared_inputs(chain: Chain) -> None:
    original = chain.saved_brief()
    chain.provider.during["seo"] = lambda: chain.edit(brief=SELLER_BRIEF)

    run = chain.run()

    assert run.phase == "done"
    announced = _event(run, "proposal")
    assert announced["snapshot"]["brief"] == original
    assert announced["stale"] == {"is_stale": True, "reasons": ["brief edited since"]}
    assert json.dumps(original) in chain.provider.task("seo").prompt_text
    assert chain.proposal().snapshot.brief == original


def test_a_brief_filled_in_mid_draft_is_kept_and_not_overwritten(chain: Chain) -> None:
    chain.edit(brief="")
    chain.provider.during["brief"] = lambda: chain.edit(brief=SELLER_BRIEF)

    run = chain.run(draft_brief=True)

    brief = _event(run, "brief")
    assert (brief["text"], brief["written"]) == (DRAFTED_BRIEF, False)
    assert chain.saved_brief() == SELLER_BRIEF
    assert _histories(run)[0] == ["pending", "active", "done"]
    assert SELLER_BRIEF in chain.provider.task("queries").prompt_text


def test_the_brief_write_waits_for_a_patch_holding_the_lock(chain: Chain) -> None:
    chain.edit(brief="")

    with chain.documents.lock(LISTING):
        run = chain.start(draft_brief=True)
        wait_for(chain.provider.started["brief"].is_set)
        assert _stays(run, lambda: "brief" not in _types(run), seconds=0.3)
        # The PATCH that held the lock writes the seller's brief.
        chain.edit(brief=SELLER_BRIEF)

    wait_until_finished(run)
    assert _event(run, "brief")["written"] is False
    assert chain.saved_brief() == SELLER_BRIEF


def _listings_tree(root: Path) -> dict[str, bytes]:
    files = (path for path in (root / "listings").rglob("*") if path.is_file())
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in files}


def test_the_brief_is_the_only_write_under_listings(chain: Chain) -> None:
    before = _listings_tree(chain.root)
    chain.run()
    assert _listings_tree(chain.root) == before

    chain.edit(brief="")
    before = _listings_tree(chain.root)
    chain.run(draft_brief=True)

    after = _listings_tree(chain.root)
    listing = f"listings/{LISTING}/listing.yaml"
    assert {path for path in before | after if before.get(path) != after.get(path)} == {listing}
    drafted = {**yaml.safe_load(before[listing]), "brief": DRAFTED_BRIEF}
    assert yaml.safe_load(after[listing]) == drafted


# ------------------------------------------------- cancellation and shutdown


@pytest.mark.parametrize(
    ("step", "states", "brief"),
    [
        ("brief", ["pending", "pending", "pending"], ""),
        ("queries", ["done", "pending", "pending"], DRAFTED_BRIEF),
        ("search", ["done", "pending", "pending"], DRAFTED_BRIEF),
        ("seo", ["done", "done", "pending"], DRAFTED_BRIEF),
    ],
)
def test_cancelling_kills_the_step_in_flight_and_starts_nothing_more(
    chain: Chain, step: str, states: list[str], brief: str
) -> None:
    chain.edit(brief="")
    if step == "search":
        chain.market = BlockingSearch(chain.registry)
        run = chain.start(draft_brief=True)
        wait_for(chain.market.searching.is_set)
    else:
        run = chain.held(step, draft_brief=True)

    assert run.request_stop("cancelled")
    wait_until_finished(run)

    assert run.phase == "cancelled"
    assert chain.provider.cancelled == ([] if step == "search" else [step])
    assert _states(run) == states
    stopped = states.index("pending")
    assert _details(run)[stopped:] == [CANCELLED] + [NOT_STARTED] * (2 - stopped)
    assert "proposal" not in _types(run)
    assert ("seo" in chain.provider.calls) is (step == "seo")
    assert chain.saved_brief() == brief
    assert (chain.snapshot() is not None) is (step == "seo")


def test_each_run_has_its_own_daemon_thread_and_shutdown_cancels_it(chain: Chain) -> None:
    run = chain.held("queries")
    threads = [t for t in threading.enumerate() if t.name.startswith("ai-run-")]
    assert threads
    assert all(thread.daemon for thread in threads)

    chain.runner.shutdown()

    assert (run.phase, run.stop_reason) == ("cancelled", "shutdown")
    assert not any(t.is_alive() for t in threads)


# ------------------------------------------------- captured limits (ADR-0057)


@pytest.mark.parametrize("minutes", [20, 7], ids=["the default limit", "the seller's limit"])
def test_the_watchdog_stops_a_run_at_its_limit_and_says_so(chain: Chain, minutes: int) -> None:
    if minutes == 7:
        chain.limits(step=2, run=7)
    run = chain.held("seo")

    chain.seconds = minutes * 60 - 1
    assert _stays(run, lambda: not run.finished, seconds=0.1)
    chain.seconds = minutes * 60
    wait_until_finished(run)

    assert run.phase == "failed"
    assert _states(run) == ["skipped", "done", "failed"]
    assert _message(run) == _details(run)[2] == timeout_message(minutes)
    assert chain.provider.cancelled == ["seo"]


def test_every_task_gets_the_configured_step_within_what_the_run_has_left(chain: Chain) -> None:
    """Brief drafting, query extraction and the proposal each start a fresh
    step, clipped to the run deadline that research also spends."""
    chain.limits(step=3, run=6)
    chain.edit(brief="")
    chain.provider.during["queries"] = lambda: setattr(chain, "seconds", 4 * 60)

    run = chain.run(draft_brief=True)

    assert run.phase == "done"
    assert chain.provider.remaining == [("brief", 180.0), ("queries", 180.0), ("seo", 120.0)]


def test_a_task_the_run_limit_cuts_short_fails_naming_the_run_limit(chain: Chain) -> None:
    chain.limits(step=3, run=6)
    chain.provider.during["queries"] = lambda: setattr(chain, "seconds", 6 * 60)
    chain.runner.watch_interval = 60.0  # the deadline, not the watchdog, ends it here

    run = chain.run()
    run.cancel_event.set()  # release the idle watchdog's long wait

    assert run.phase == "failed"
    assert "6-minute run limit" in _details(run)[2]
    assert "seo" not in chain.provider.calls


def test_a_running_job_keeps_its_limits_and_the_next_run_reads_the_edit(chain: Chain) -> None:
    chain.limits(step=3, run=6)
    chain.provider.during["queries"] = lambda: chain.limits(step=4, run=12)

    assert [chain.run().phase, chain.run().phase] == ["done", "done"]
    assert [left for _, left in chain.provider.remaining] == [180.0, 180.0, 240.0, 240.0]


def test_a_settings_file_broken_mid_run_does_not_reach_its_research(chain: Chain) -> None:
    """ADR-0057: a run keeps what it captured, market weights included, so a
    save landing while it runs is for the next one."""
    chain.provider.during["queries"] = lambda: chain.settings.write_text(
        "market_seo: {weights: {nope: 1}}\n", encoding="utf-8"
    )

    assert chain.run().phase == "done"


def test_limits_and_providers_are_captured_once_from_one_read_before_the_thread_starts(
    chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0057: "capture limits and provider configuration together". A save
    landing during capture must not pair one revision's limits with
    another's providers."""
    chain.limits(step=2, run=7)
    load = chain.workspace.capture_settings

    def load_then_save():
        loaded = load()
        # The seller's next save lands right after this read.
        chain.settings.write_text(
            "ai:\n  providers: [{name: claude}, {name: grok}]\n"
            "  step_limit_minutes: 3\n  run_limit_minutes: 9\n",
            encoding="utf-8",
        )
        return loaded

    monkeypatch.setattr(chain.workspace, "capture_settings", load_then_save)
    captured = []

    def factory(workspace, settings):
        built = t3_providers(workspace, settings)
        names = [provider.entry.name for provider in built if isinstance(provider, T3Provider)]
        captured.append((threading.current_thread(), names))
        return [chain.provider]

    chain.runner.providers = factory
    chain.edit(brief="")

    assert chain.run(draft_brief=True).phase == "done"
    assert captured == [(threading.current_thread(), ["codex"])]
    assert chain.provider.remaining[0] == ("brief", 120.0)
    assert chain.provider.calls == ["brief", "queries", "seo"]


@pytest.mark.parametrize("origin", ["manual", "batch"])
def test_run_tasks_and_repairs_keep_preferences_and_the_next_run_sees_edits(
    chain: Chain, origin: RunOrigin
) -> None:
    chain.edit(brief="")
    preferences = "ai:\n  providers: [{{name: codex, model: {}, effort: high}}]\n"
    chain.settings.write_text(preferences.format("old"))
    chain.provider.answers["brief"] = ["{}", json.dumps({"brief": DRAFTED_BRIEF})]
    models = []

    def execute(argv, **kwargs):
        if argv[2] == "send":
            models.append(f"repair in {argv[3]}")
        else:
            models.append(argv[argv.index("--model") + 1])
            assert argv[argv.index("--option") + 1] == "reasoningEffort=high"
        if len(models) == 1:
            chain.settings.write_text(preferences.format("new"))
        task = ProviderTask(
            prompt_text=kwargs["input_text"],
            response_schema=json.loads(Path(argv[argv.index("--output-schema") + 1]).read_text()),
            design_image=Path("design.png"),
        )
        raw = chain.provider.generate(task, kwargs["deadline"])
        return t3_waited(json.loads(raw.raw_output))

    host = ScriptedCliHost(installed={"t3": T3_PATH}, managed={(): execute})
    chain.runner.providers = partial(t3_providers, host=host)

    assert chain.run(draft_brief=True, origin=origin).phase == "done"

    repaired = ["old", f"repair in {THREAD}"]
    assert models == (repaired if origin == "batch" else [*repaired, "old", "old"])
    assert chain.provider.calls[:2] == ["brief", "brief"], "one repair stays in its thread"
    models.clear()
    assert chain.run().phase == "done"
    assert models == ["new", "new"], "query extraction and SEO use the next run's preferences"


def test_listings_from_the_sellers_own_shop_are_marked(chain: Chain) -> None:
    set_etsy_shop_id(chain.root, 1002)
    chain.runner.workspace = Workspace.discover(root_override=chain.root)

    chain.run()

    assert {listing.listing_id for listing in chain.snapshot().listings if listing.own_shop} == {2}
