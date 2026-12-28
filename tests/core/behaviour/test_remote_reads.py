"""How often a plan and an apply ask Etsy and Printify for the same thing."""

from __future__ import annotations

import shutil
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.engine.context import RunContext
from etsy_listings.core.engine.lock import Lockfile, hash_file
from etsy_listings.core.engine.run import apply_listings, plan_listings
from etsy_listings.core.engine.stages.etsy_listing import EtsyListingStage
from etsy_listings.core.engine.stages.printify_product import PrintifyProductStage
from etsy_listings.core.engine.stages.render import RenderStage
from etsy_listings.core.errors import UserFacingError

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.builders import set_copy
from tests.support.pipeline import a_deployable_context, real_stages

SECOND = "second-tee"
PRODUCT_ONLY = [RenderStage(), PrintifyProductStage()]
READS = ("get_listing", "get_product")
SHOP_LISTS = ("shipping_profiles", "return_policies")


def _copied(root: Path, name: str, *, title: str) -> None:
    shutil.copytree(root / "listings" / LISTING, root / "listings" / name)
    set_copy(root, title=title, description="A tee.", listing=name)


def _lock(ctx: RunContext, name: str) -> Lockfile:
    lock = Lockfile.read(ctx.workspace.lock_file(name))
    assert lock is not None
    return lock


@pytest.fixture
def ctx(workspace_root: Path) -> RunContext:
    return a_deployable_context(workspace_root)


@pytest.fixture
def calls(ctx: RunContext, monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    seen: Counter[str] = Counter()

    def counted(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            seen[name] += 1
            return real(*args, **kwargs)

        return call

    for client in (ctx.etsy, ctx.printify):
        for name in (*READS, *SHOP_LISTS, "product_ids_by_copy"):
            if hasattr(client, name):
                monkeypatch.setattr(client, name, counted(name, getattr(client, name)))
    return seen


def test_a_plan_reads_the_listing_and_its_product_once_each(
    ctx: RunContext, calls: Counter[str]
) -> None:
    assert not apply_listings(ctx, [LISTING], real_stages()).failed
    calls.clear()

    assert not plan_listings(ctx, [LISTING], real_stages()).failed

    assert {name: calls[name] for name in READS} == {"get_listing": 1, "get_product": 1}


def test_an_apply_of_new_listings_searches_the_shop_once(
    ctx: RunContext, calls: Counter[str]
) -> None:
    _copied(ctx.workspace.root, SECOND, title="Another Tee")

    assert not apply_listings(ctx, [LISTING, SECOND], PRODUCT_ONLY).failed

    assert calls["product_ids_by_copy"] == 1


def test_an_apply_reads_the_shop_s_settings_once(ctx: RunContext, calls: Counter[str]) -> None:
    assert not apply_listings(ctx, [LISTING], real_stages()).failed
    _copied(ctx.workspace.root, SECOND, title="Another Tee")
    calls.clear()

    assert not apply_listings(ctx, [LISTING, SECOND], [EtsyListingStage()]).failed

    assert {name: calls[name] for name in SHOP_LISTS} == dict.fromkeys(SHOP_LISTS, 1)


def test_copy_a_listing_gave_up_in_this_run_does_not_hand_over_its_product(
    ctx: RunContext,
) -> None:
    """The shop is searched for the first new listing, while the second one's title still
    belongs to a product that this run then renames."""
    root = ctx.workspace.root
    set_copy(root, title="Take A Hike", description="A tee.")
    assert not apply_listings(ctx, [LISTING], PRODUCT_ONLY).failed
    _copied(root, "first-new", title="Searches The Shop")
    _copied(root, SECOND, title="Take A Hike")
    for name in ("first-new", SECOND):
        ctx.workspace.lock_file(name).unlink()
    set_copy(root, title="A New Title", description="A tee.")

    order = ["first-new", LISTING, SECOND]
    assert not apply_listings(ctx, order, PRODUCT_ONLY).failed

    products = {_lock(ctx, name).remote["printify_product_id"] for name in order}
    assert len(products) == 3


def test_a_read_that_fails_is_its_own_listing_s_failure(
    ctx: RunContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not apply_listings(ctx, [LISTING], real_stages()).failed
    _copied(ctx.workspace.root, SECOND, title="Another Tee")
    lock = _lock(ctx, SECOND)
    remote = {**lock.remote, "etsy_listing_id": 99}
    lock.model_copy(update={"remote": remote}).write(ctx.workspace.lock_file(SECOND))
    etsy = ctx.require_etsy()
    real = etsy.get_listing

    def get_listing(listing_id: int, **includes: bool) -> Any:
        if listing_id == 99:
            raise UserFacingError("Etsy is down")
        return real(listing_id, **includes)

    monkeypatch.setattr(etsy, "get_listing", get_listing)

    report = plan_listings(ctx, [LISTING, SECOND], real_stages())

    assert [(o.listing, o.ok) for o in report.outcomes] == [(LISTING, True), (SECOND, False)]


def test_a_file_s_hash_follows_what_it_holds(tmp_path: Path) -> None:
    file = tmp_path / "design.png"
    file.write_bytes(b"one")
    before = hash_file(file)
    file.write_bytes(b"two")

    assert hash_file(file) != before
