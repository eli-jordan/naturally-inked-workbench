"""Up to three listings of one apply wait on Printify together, in one thread (ADR-0009)."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from etsy_listings.core.clients.printify.fakes import FakePrintifyClient
from etsy_listings.core.clients.printify.models import ProductExternal
from etsy_listings.core.engine.context import RunContext
from etsy_listings.core.engine.events import (
    EngineRunEvent,
    EngineStageApplied,
    EngineStageApplying,
    RunHooks,
)
from etsy_listings.core.engine.lock import Lockfile
from etsy_listings.core.engine.run import RunReport, apply_listings
from etsy_listings.core.engine.stage import AnyStage
from etsy_listings.core.engine.stages.printify_product import PrintifyProductStage
from etsy_listings.core.engine.stages.publish import PublishStage

from tests.support.builders import FIXTURE_LISTING, set_copy
from tests.support.pipeline import a_deployable_context

NAMES = ["tee-1", "tee-2", "tee-3", "tee-4"]


class Shop:
    """Four new listings, and a Printify that only finishes a publish while something waits
    for it: each wait finishes every publish sent so far."""

    def __init__(self, root: Path) -> None:
        self.ctx: RunContext = a_deployable_context(root)
        printify = self.ctx.printify
        assert isinstance(printify, FakePrintifyClient)
        self.printify = printify
        printify.publish_external.clear()
        for name in NAMES:
            shutil.copytree(root / "listings" / FIXTURE_LISTING, root / "listings" / name)
            set_copy(root, title=f"The {name}", description="A tee.", listing=name)
        self.waits = 0
        self.log: list[str] = []
        self.on_wait: Callable[[], None] = lambda: None

    def sleep(self, _seconds: float) -> None:
        self.waits += 1
        self.log.append("wait")
        self.on_wait()
        for number, (product_id, _) in enumerate(self.printify.published, start=1):
            product = self.printify.products[product_id]
            external = ProductExternal(id=str(number), handle="https://etsy.test")
            self.printify.products[product_id] = product.model_copy(
                update={"external": external, "is_locked": False}
            )

    def stages(self) -> list[AnyStage]:
        return [PrintifyProductStage(), PublishStage(sleep=self.sleep)]

    def apply(self, should_stop: Callable[[], bool] = lambda: False) -> RunReport:
        def note(event: EngineRunEvent) -> None:
            if isinstance(event, EngineStageApplying | EngineStageApplied):
                verb = "start" if isinstance(event, EngineStageApplying) else "end"
                self.log.append(f"{verb} {event.stage} {event.listing}")

        return apply_listings(
            self.ctx, NAMES, self.stages(), hooks=RunHooks(note, should_stop=should_stop)
        )

    def lock(self, name: str) -> Lockfile:
        lock = Lockfile.read(self.ctx.workspace.lock_file(name))
        assert lock is not None
        return lock

    def interrupted_at(self, name: str) -> str | None:
        incomplete = self.lock(name).incomplete
        return None if incomplete is None else incomplete.stage


@pytest.fixture
def shop(workspace_root: Path) -> Shop:
    return Shop(workspace_root)


def test_three_listings_publish_before_the_first_is_waited_for(shop: Shop) -> None:
    report = shop.apply()

    assert [(o.listing, o.ok) for o in report.outcomes] == [(name, True) for name in NAMES]
    assert shop.waits == 2, "one wait for the first three, one for the fourth"
    publishes = [line for line in shop.log if "publish" in line or line == "wait"]
    assert publishes == [
        *(f"start publish {name}" for name in NAMES[:3]),
        "wait",
        *(f"end publish {name}" for name in NAMES[:3]),
        "start publish tee-4",
        "wait",
        "end publish tee-4",
    ]
    ids = [shop.lock(name).remote["etsy_listing_id"] for name in NAMES]
    assert ids == [1, 2, 3, 4], "each listing keeps its own Etsy id"


def test_a_publish_that_fails_leaves_the_others_running(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = shop.printify.get_product
    monkeypatch.setattr(
        shop.printify,
        "get_product",
        lambda shop_id, product_id: (
            None if product_id == "fake-product-2" else real(shop_id, product_id)
        ),
    )
    clock = iter(range(0, 100_000, 400))
    monkeypatch.setattr(
        shop, "stages", lambda: [PrintifyProductStage(), _publish_with(shop, clock.__next__)]
    )

    report = shop.apply()

    assert [o.listing for o in report.failures] == ["tee-2"]
    assert shop.interrupted_at("tee-2") == "publish"
    kept = shop.lock("tee-2").remote["printify_product_id"]
    assert kept == "fake-product-2", "the next apply reuses it"


def _publish_with(shop: Shop, now: Callable[[], float]) -> PublishStage:
    return PublishStage(sleep=shop.sleep, now=now)


def test_a_stop_records_what_was_already_published_and_starts_nothing_more(shop: Shop) -> None:
    report = shop.apply(should_stop=lambda: len(shop.printify.published) >= 2)

    assert [o.listing for o in report.outcomes] == NAMES[:2]
    for name in NAMES[:2]:
        assert "etsy_listing_id" in shop.lock(name).remote
    assert not shop.ctx.workspace.lock_file("tee-3").exists()


def test_a_crash_marks_every_waiting_listing_and_the_next_apply_makes_no_second_product(
    shop: Shop,
) -> None:
    def crash() -> None:
        raise RuntimeError("the machine went away")

    shop.on_wait = crash
    with pytest.raises(RuntimeError):
        shop.apply()
    assert [shop.interrupted_at(name) for name in NAMES[:3]] == ["publish"] * 3

    shop.on_wait = lambda: None
    assert not shop.apply().failed

    assert len(shop.printify.created) == len(NAMES)
    assert [shop.interrupted_at(name) for name in NAMES] == [None] * 4
