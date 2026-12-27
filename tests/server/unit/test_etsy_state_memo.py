"""`server/api/etsystate`'s memo: how often the listings UI is allowed to ask Etsy
which of its listings are published.

The memo is the reason the status badge can be resolved on every read.
``GET /api/listings/{name}`` is also what every autosave PATCH answers with,
so without it a keystroke burst in the editor would be a round trip apiece.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

import pytest

from etsy_listings.core.clients.etsy.fakes import FakeEtsyListingClient
from etsy_listings.core.clients.etsy.models import ShopSection
from etsy_listings.core.clients.etsy.tokens import EtsyAuthError, EtsyRefreshBusyError
from etsy_listings.core.config.secrets import MissingCredentialError
from etsy_listings.server.api import etsystate

from tests.support.gates import Gate, workers

ROOT = Path("/workspace")
EXPIRED = etsystate.TTL_SECONDS + 1
SECTIONS_EXPIRED = etsystate.SECTIONS_TTL_SECONDS + 1
HIKING = ShopSection(shop_section_id=1, title="Hiking")


class Etsy(FakeEtsyListingClient):
    """Etsy with these listings, recording each request for their states."""

    def __init__(self, states: dict[int, str]) -> None:
        super().__init__()
        self.has(states)
        self.asked: list[list[int]] = []
        self.failure: Exception | None = None

    def has(self, states: dict[int, str]) -> None:
        for listing_id, state in states.items():
            self.seed_listing(listing_id, state=state)

    def listing_states(self, listing_ids: Sequence[int]) -> dict[int, str]:
        self.asked.append(list(listing_ids))
        if self.failure is not None:
            raise self.failure
        return super().listing_states(listing_ids)


class Deferred:
    """A `Background` that keeps the refresh until the test runs it."""

    def __init__(self) -> None:
        self.pending: list[Callable[[], None]] = []

    def __call__(self, work: Callable[[], None]) -> None:
        self.pending.append(work)

    def run(self) -> None:
        work, self.pending = self.pending, []
        for item in work:
            item()


class Remembering:
    """A `StateStore` held in memory: what an earlier process left in ``cache.db``."""

    def __init__(self, states: dict[int, str | None] | None = None) -> None:
        self.states: dict[int, str | None] = dict(states or {})

    def load(self, listing_ids: Iterable[int]) -> dict[int, str | None]:
        return {i: self.states[i] for i in listing_ids if i in self.states}

    def save(self, states: Mapping[int, str | None]) -> None:
        self.states.update(states)


@pytest.fixture(autouse=True)
def _clean() -> None:
    etsystate.forget()


@pytest.fixture
def later() -> Deferred:
    return Deferred()


def decided(
    etsy: Etsy, listing_ids: list[int], at: float = 0.0, store: Remembering | None = None
) -> dict[int, str | None]:
    """The states a caller that decides on them is given at ``at``."""
    return etsystate.etsy_states(
        ROOT, listing_ids, client_for=lambda _root: etsy, now=lambda: at, store=store
    )


def drawn(
    etsy: Etsy,
    listing_ids: list[int],
    at: float,
    background: Deferred,
    store: Remembering | None = None,
) -> dict[int, str | None]:
    """What the listings table draws at ``at`` (``stale_ok``)."""
    return etsystate.etsy_states(
        ROOT,
        listing_ids,
        client_for=lambda _root: etsy,
        now=lambda: at,
        stale_ok=True,
        background=background,
        store=store,
    )


def test_asks_once_and_answers_the_rest_from_the_memo() -> None:
    """A listing deleted on Etsy must not re-ask every time the table is
    drawn -- "no answer" is an answer worth keeping for the TTL."""
    etsy = Etsy({111: "active", 222: "draft"})
    states = {111: "active", 222: "draft", 999: None}

    assert decided(etsy, [111, 222, 999]) == states
    assert decided(etsy, [111, 222, 999], at=1.0) == states
    assert decided(etsy, []) == {}
    assert etsy.asked == [[111, 222, 999]]


def test_a_caller_that_decides_asks_again_once_the_memo_has_expired() -> None:
    """A listing published in another tab is badged `deployed` for at most
    this long, which is the whole cost of the memo. The published-deletion
    refusal must not act on a ten-minute-old "draft"."""
    etsy = Etsy({111: "draft"})
    decided(etsy, [111])
    etsy.has({111: "active"})

    assert decided(etsy, [111], at=EXPIRED) == {111: "active"}
    assert etsy.asked == [[111], [111]]


def test_only_the_ids_it_has_no_answer_for_are_fetched() -> None:
    etsy = Etsy({111: "active", 222: "active"})

    decided(etsy, [111])
    decided(etsy, [111, 222], at=1.0)

    assert etsy.asked == [[111], [222]]


@pytest.mark.parametrize(
    "failure",
    [
        MissingCredentialError("ETSY_KEYSTRING", ROOT / ".env", "read Etsy", "Run `auth etsy`."),
        EtsyAuthError("No Etsy tokens."),
        EtsyRefreshBusyError("Refresh still running. Try again shortly."),
    ],
    ids=["no-credentials", "signed-out", "refresh-busy"],
)
def test_an_etsy_read_failure_is_silence_not_a_500(failure: Exception) -> None:
    """A workspace with no Etsy credentials is an ordinary state well short
    of Phase 3: the listings page must still open, with every listing
    reported as not-live. Nothing is kept of it."""
    etsy, store = Etsy({111: "active"}), Remembering()
    etsy.failure = failure

    assert decided(etsy, [111], store=store) == {111: None}
    assert store.states == {}


@pytest.mark.parametrize("expired", [EXPIRED, 3600.0])
def test_an_expired_answer_is_drawn_and_refreshed_behind_the_read(
    expired: float, later: Deferred
) -> None:
    """The table polls, so the refreshed badge follows within a poll, and
    however often it polls there is one refresh."""
    etsy = Etsy({111: "draft"})
    drawn(etsy, [111], 0.0, later)
    etsy.has({111: "active"})

    for tick in range(3):
        assert drawn(etsy, [111], expired + tick, later) == {111: "draft"}
    assert (len(etsy.asked), len(later.pending)) == (1, 1)

    later.run()
    assert len(etsy.asked) == 2
    assert drawn(etsy, [111], expired + 3, later) == {111: "active"}


def test_one_stale_read_refreshes_every_expired_answer_in_one_request(later: Deferred) -> None:
    etsy = Etsy({111: "draft", 222: "active", 333: "draft"})
    drawn(etsy, [111, 222, 333], 0.0, later)

    for listing_id in (111, 222, 333):
        drawn(etsy, [listing_id], EXPIRED, later)
    later.run()

    assert etsy.asked == [[111, 222, 333]] * 2


def test_every_stale_id_is_refreshed_even_past_one_batch(later: Deferred) -> None:
    stale = list(range(1, 119))
    etsy = Etsy(dict.fromkeys(stale, "active"))
    decided(etsy, stale)
    etsy.asked.clear()

    drawn(etsy, stale, EXPIRED, later)
    later.run()

    assert sorted(i for batch in etsy.asked for i in batch) == stale


def test_a_new_id_is_fetched_now_with_the_stale_ones_in_the_same_request(later: Deferred) -> None:
    etsy = Etsy({111: "draft", 222: "active"})
    drawn(etsy, [111], 0.0, later)

    drawn(etsy, [111, 222], EXPIRED, later)

    assert etsy.asked == [[111], [111, 222]]
    assert later.pending == []


def test_a_failed_refresh_keeps_the_answer_it_was_refreshing(later: Deferred) -> None:
    etsy = Etsy({111: "active"})
    drawn(etsy, [111], 0.0, later)
    etsy.failure = EtsyRefreshBusyError("Refresh still running. Try again shortly.")

    drawn(etsy, [111], EXPIRED, later)
    later.run()

    assert len(etsy.asked) == 2
    assert drawn(etsy, [111], EXPIRED + 1, later) == {111: "active"}


def test_a_fresh_process_draws_the_kept_state_and_refreshes_behind(later: Deferred) -> None:
    etsy, store = Etsy({111: "active"}), Remembering({111: "draft"})

    assert drawn(etsy, [111], 0.0, later, store) == {111: "draft"}
    assert etsy.asked == []
    later.run()
    assert store.states == {111: "active"}


def test_a_caller_that_decides_never_reads_the_kept_state() -> None:
    store = Remembering({111: "draft"})

    assert decided(Etsy({111: "active"}), [111], store=store) == {111: "active"}
    assert store.states == {111: "active"}


def test_what_is_remembered_is_the_memo_and_then_the_kept_state() -> None:
    decided(Etsy({111: "active"}), [111])
    store = Remembering({111: "draft", 222: "expired"})

    found = etsystate.remembered_states(ROOT, [111, 222, 333], store)

    assert found == {111: "active", 222: "expired"}


def test_states_are_kept_in_the_workspace_cache_db(tmp_path: Path) -> None:
    cache_db = tmp_path / ".cache" / "cache.db"
    etsystate.CachedStates(cache_db).save({111: "active", 222: None})

    assert etsystate.CachedStates(cache_db).load([111, 222, 333]) == {111: "active", 222: None}


def test_an_unreadable_cache_db_is_empty(tmp_path: Path) -> None:
    (tmp_path / "cache.db").mkdir()
    store = etsystate.CachedStates(tmp_path / "cache.db")
    store.save({111: "active"})

    assert store.load([111]) == {}


class Shop:
    """The shop's sections, counting how often they are fetched."""

    def __init__(self) -> None:
        self.fetches = 0

    def fetch(self) -> list[ShopSection]:
        self.fetches += 1
        return [HIKING]

    def sections(self, at: float, *, root: Path = ROOT, shop_id: int = 5) -> list[ShopSection]:
        return etsystate.shop_sections(root, shop_id, self.fetch, now=lambda: at)


def test_sections_are_asked_once_within_the_ttl_and_again_after_it_or_a_forget() -> None:
    shop = Shop()

    assert [shop.sections(at) for at in (0.0, 1.0)] == [[HIKING]] * 2
    assert shop.fetches == 1
    assert shop.sections(SECTIONS_EXPIRED) == [HIKING]
    assert shop.fetches == 2

    etsystate.forget_sections(ROOT, 5)
    shop.sections(SECTIONS_EXPIRED + 1)
    assert shop.fetches == 3


def test_another_workspace_or_shop_never_shares_sections() -> None:
    shop = Shop()

    shop.sections(0.0)
    shop.sections(0.0, root=Path("/other"))
    shop.sections(0.0, shop_id=6)

    assert shop.fetches == 3


def test_a_forget_while_sections_are_fetched_keeps_nothing_from_that_fetch() -> None:
    def fetch_then_forget() -> list[ShopSection]:
        etsystate.forget_sections(ROOT, 5)
        return [HIKING]

    etsystate.shop_sections(ROOT, 5, fetch_then_forget, now=lambda: 0.0)

    assert etsystate.shop_sections(ROOT, 5, list, now=lambda: 1.0) == []


def test_the_sections_ttl_runs_from_when_the_fetch_answered() -> None:
    clock = [0.0]
    shop = Shop()

    def slow_fetch() -> list[ShopSection]:
        clock[0] = 100.0
        return shop.fetch()

    etsystate.shop_sections(ROOT, 5, slow_fetch, now=lambda: clock[0])
    shop.sections(etsystate.SECTIONS_TTL_SECONDS + 50)

    assert shop.fetches == 1


def test_callers_arriving_together_share_one_fetch_of_the_sections() -> None:
    held = Gate("the first fetch")
    shop = Shop()

    def slow_fetch() -> list[ShopSection]:
        held.hold()
        return shop.fetch()

    def read() -> list[ShopSection]:
        return etsystate.shop_sections(ROOT, 5, slow_fetch, now=lambda: 0.0)

    with workers(held) as start:
        readers = [start("first reader", read)]
        held.wait_entered()
        readers += [start(f"reader {n}", read) for n in range(2, 6)]
        held.release()
        answers = [reader.outcome() for reader in readers]

    assert answers == [[HIKING]] * 5
    assert shop.fetches == 1
