"""The open listings of one apply send their images at the same time, each its own one after
another (ADR-0009). `FakeEtsyListingClient` refuses two at once for one listing, as Etsy does."""

from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from etsy_listings.core.clients.etsy.fakes import FakeEtsyListingClient
from etsy_listings.core.clients.etsy.transport import EtsyApiError
from etsy_listings.core.engine.background import InBackground
from etsy_listings.core.engine.context import RunContext
from etsy_listings.core.engine.lock import Lockfile
from etsy_listings.core.engine.run import LISTINGS_OPEN_TOGETHER, RunReport, apply_listings
from etsy_listings.core.engine.stages.etsy_media import EtsyMediaStage

from tests.support.builders import FIXTURE_LISTING, a_context, a_lock, set_etsy_shop_id
from tests.support.pipeline import ETSY_SHOP_ID, an_etsy_shop, write_renders

IDS = {"tee-1": 101, "tee-2": 102, "tee-3": 103, "tee-4": 104}
NAMES = list(IDS)
COLOURS = ["black", "blue-jean", "ivory", "moss"]
SOON = 10.0


class Shop:
    def __init__(self, root: Path) -> None:
        self.etsy: FakeEtsyListingClient = an_etsy_shop()
        set_etsy_shop_id(root, ETSY_SHOP_ID)
        write_renders(a_context(root).workspace, *COLOURS)
        for name, listing_id in IDS.items():
            shutil.copytree(root / "listings" / FIXTURE_LISTING, root / "listings" / name)
            self.etsy.seed_listing(listing_id, shop_id=ETSY_SHOP_ID)
        self.ctx: RunContext = a_context(root, etsy=self.etsy)
        for name, listing_id in IDS.items():
            write_renders(self.ctx.workspace, *COLOURS, listing=name)
            a_lock(remote={"etsy_listing_id": listing_id}).write(self.ctx.workspace.lock_file(name))

    def apply(self) -> RunReport:
        return apply_listings(self.ctx, NAMES, [EtsyMediaStage()])

    def lock(self, name: str) -> Lockfile:
        lock = Lockfile.read(self.ctx.workspace.lock_file(name))
        assert lock is not None
        return lock

    def on_etsy(self, name: str) -> list[int]:
        live = self.etsy.get_listing(IDS[name], include_images=True)
        assert live is not None
        return [image.listing_image_id for image in live.images]

    def recorded(self, name: str) -> list[int]:
        return list((self.lock(name).remote.get("etsy_image_ids") or {}).values())


@pytest.fixture
def shop(workspace_root: Path) -> Shop:
    return Shop(workspace_root)


def test_three_listings_have_an_image_on_its_way_at_once(shop: Shop) -> None:
    all_three = threading.Barrier(LISTINGS_OPEN_TOGETHER)
    counting = threading.Lock()
    seen: set[int] = set()
    now: set[int] = set()
    most = 0

    def during(listing_id: int) -> None:
        nonlocal most
        with counting:
            now.add(listing_id)
            most = max(most, len(now))
            first = listing_id not in seen
            seen.add(listing_id)
        if first and listing_id != IDS["tee-4"]:
            all_three.wait(SOON)
        with counting:
            now.discard(listing_id)

    shop.etsy.while_uploading(during)

    report = shop.apply()

    assert [(o.listing, o.ok) for o in report.outcomes] == [(name, True) for name in NAMES]
    assert most == LISTINGS_OPEN_TOGETHER
    for name in NAMES:
        assert len(shop.on_etsy(name)) == len(COLOURS)
        assert shop.recorded(name) == shop.on_etsy(name), "each listing keeps its own images"


def test_a_refused_image_stops_its_own_listing_only(shop: Shop) -> None:
    def refuse(listing_id: int) -> None:
        if listing_id == IDS["tee-2"] and len(shop.on_etsy("tee-2")) == 2:
            raise EtsyApiError(500, error="try later")

    shop.etsy.while_uploading(refuse)

    report = shop.apply()

    assert [o.listing for o in report.failures] == ["tee-2"]
    assert shop.recorded("tee-2") == shop.on_etsy("tee-2")
    assert len(shop.on_etsy("tee-2")) == 2
    assert all(len(shop.on_etsy(name)) == len(COLOURS) for name in ("tee-1", "tee-3", "tee-4"))


def test_a_run_that_dies_records_every_image_etsy_took(shop: Shop) -> None:
    dying = threading.Event()

    def die(listing_id: int) -> None:
        if listing_id == IDS["tee-1"]:
            dying.set()
            raise RuntimeError("a defect")
        assert dying.wait(SOON)

    shop.etsy.while_uploading(die)
    with pytest.raises(RuntimeError):
        shop.apply()

    for name in NAMES[:3]:
        incomplete = shop.lock(name).incomplete
        assert incomplete is not None
        assert incomplete.stage == "etsy_media"
        assert shop.recorded(name) == shop.on_etsy(name)

    shop.etsy.while_uploading(lambda _listing_id: None)
    assert not shop.apply().failed
    assert len(shop.etsy.uploads) == len(NAMES) * len(COLOURS), "no image is sent twice"


def test_giving_up_waits_for_the_write_on_its_way() -> None:
    landed: list[str] = []

    def work(ended: Callable[[], bool]) -> None:
        while not ended():
            time.sleep(0.001)
        landed.append("the last image")

    sending = InBackground("test", work)
    sending.give_up()

    assert landed == ["the last image"]
