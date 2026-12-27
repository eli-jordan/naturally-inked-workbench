"""The buyer simulator's order controls: a stock or custom order driven through Printify and
Etsy (approve, ship, deliver, review, cancel) and the follow-ups' waits skipped, each running
the jobs that notice it, so the follow-ups follow."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.application.custom_design_jobs import RECEIPTS_JOB, custom_design_jobs
from etsy_listings.core.application.dependencies import ClientFactories
from etsy_listings.core.application.follow_up_jobs import follow_up_jobs
from etsy_listings.core.application.scheduler import Scheduler, TimedJob
from etsy_listings.core.application.simulator.clients import (
    StoredPrintifyOrderClient,
    simulator_clients,
)
from etsy_listings.core.clients.printify.orders import Order, OrderLineItem, OrderMetadata
from etsy_listings.core.orders import transitions
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app
from etsy_listings.server.api.simulator import SimulatorMode

from tests.support.builders import FIXTURE_LISTING, set_shop_id
from tests.support.custom_order import Api, BoughtOrder
from tests.support.simulator import STOCK_LISTING, deployed_custom_listing, deployed_stock_listing

BASE = "http://localhost:8100"
PRINTIFY_SHOP = 7_000_001
JOBS = ("etsy_receipts", "printify_orders", "follow_ups")


def _jobs(workspace: Workspace, clients: ClientFactories) -> Sequence[TimedJob]:
    every = [*custom_design_jobs(workspace, clients), *follow_up_jobs(workspace, clients)]
    return [job for job in every if job.name in JOBS]


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    deployed_stock_listing(workspace_root)
    set_shop_id(workspace_root, PRINTIFY_SHOP)
    return deployed_custom_listing(workspace_root)


@dataclass(frozen=True)
class Simulator:
    """The simulator's controls, and the orders they drive in the app."""

    workspace: Workspace
    client: TestClient

    @property
    def services(self) -> Any:
        return self.client.app.state.services  # type: ignore[attr-defined]  # -- Starlette's untyped state

    def buy(self, listing: str, **fields: str) -> SimulatedOrder:
        sale = {"listing": listing, "buyer": "Sam Rivera", "country": "US"}
        form = {**sale, "colour": "Black", "size": "M", **fields}
        bought = Api(self.client).ask("POST", "/api/simulator/purchases", data=form)
        return SimulatedOrder(self.workspace, int(bought["receipt"]), api=Api(self.client))


@dataclass(frozen=True)
class SimulatedOrder(BoughtOrder):
    api: Api = field(kw_only=True)

    @property
    def controls(self) -> dict[str, Any]:
        return self.api.get(f"/api/simulator/orders/{self.receipt}")

    @property
    def label(self) -> str:
        """Where its follow-up stands."""
        return self.controls["follow_up"]["label"]

    @property
    def actions(self) -> list[str]:
        return [action["action"] for action in self.controls["actions"]]

    def do(self, *actions: str, **body: object) -> dict[str, Any]:
        """Each action in turn; the last one's answer."""
        for action in actions:
            answer = self.api.post(f"/api/simulator/orders/{self.receipt}/{action}", body or None)
        return answer

    def message_sent(self, kind: str) -> None:
        self.api.post(f"/api/follow-ups/{self.receipt}/sent", {"kind": kind})


@pytest.fixture
def simulator(workspace: Workspace, tmp_path: Path) -> Iterator[Simulator]:
    page = tmp_path / "simulator.html"
    page.write_text("<!doctype html>", encoding="utf-8")
    app = create_app(
        workspace,
        clients=simulator_clients(workspace.root, BASE),
        timed_jobs=_jobs,
        simulator=SimulatorMode(base_url=BASE, page=page),
    )
    with TestClient(app) as served:
        yield Simulator(workspace, served)


def test_both_kinds_of_listing_can_be_bought(simulator: Simulator) -> None:
    listings = Api(simulator.client).get("/api/simulator/listings")

    assert {item["name"]: item["custom"] for item in listings} == {
        FIXTURE_LISTING: True,
        STOCK_LISTING: False,
    }


def test_a_stock_order_is_driven_from_purchase_to_review(simulator: Simulator) -> None:
    order = simulator.buy(STOCK_LISTING)

    def on_its_page() -> dict[str, Any]:
        return order.api.get(f"/api/orders/{order.receipt}")["follow_up"]

    assert (order.controls["custom"], order.controls["etsy"]) == (False, "Paid")
    assert (order.label, order.actions) == ("Approve in Printify", ["approve", "cancel"])
    assert order.follow_up.items[0].listing == STOCK_LISTING
    held = on_its_page()
    assert held["group"] == "needs_you"
    url = held["printify_approval_url"]
    assert url.startswith(f"https://printify.com/app/store/{PRINTIFY_SHOP}/")
    step = order.api.rows()[order.receipt]["next_step"]
    assert (step["kind"], step["primary"]["url"]) == ("printify_approval", url)

    order.api.post(f"/api/simulator/orders/{order.receipt}/ship", status=422)
    order.do("approve")
    assert (order.label, order.actions) == ("Waiting to ship", ["ship", "cancel"])
    assert on_its_page()["printify_approval_url"] is None

    assert order.do("ship")["ran"] == ["printify_orders", "etsy_receipts", "follow_ups"]
    assert (order.label, order.actions) == ("Send shipped note", ["deliver", "review", "skip-wait"])

    order.do("deliver")
    assert order.follow_up.delivered_at is not None
    assert order.label == "Delivered"

    order.do("skip-wait")
    assert order.label == "Send check-in"
    moved = order.follow_up
    assert moved.shipped_at is not None
    assert moved.delivered_at is not None
    assert moved.ordered_at <= moved.shipped_at <= moved.delivered_at

    order.do("review", rating=4, text="Lovely")
    assert order.follow_up.review is not None
    assert order.label == "Reviewed"
    assert "review" not in order.actions


def test_the_reply_wait_and_the_delivery_wait_can_be_skipped(simulator: Simulator) -> None:
    lost, unanswered = simulator.buy(STOCK_LISTING), simulator.buy(STOCK_LISTING)
    lost.do("approve", "ship")
    lost.message_sent("shipped")
    unanswered.do("approve", "ship", "deliver", "skip-wait")
    unanswered.message_sent("delivered")

    lost.do("skip-wait")
    unanswered.do("skip-wait")

    assert (lost.label, unanswered.label) == ("No delivery reported", "No reply")


def test_a_cancelled_stock_order_is_done(simulator: Simulator) -> None:
    order = simulator.buy(STOCK_LISTING)

    cancelled = order.do("approve", "cancel")

    assert cancelled["text"] == "Etsy cancelled the order; Printify won't cancel one in-production."
    shown = order.controls
    assert (shown["etsy"], shown["printify"]) == ("Cancelled", "In production")
    assert (order.label, order.actions) == ("Cancelled", [])


@pytest.mark.parametrize("step", ["intake", "run_requested"])
def test_a_receipts_run_while_the_design_is_skipped_leaves_the_order_to_the_stand_in(
    simulator: Simulator, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The receipts job runs on its own schedule, first at start-up: one that reads the
    receipts while the stand-in is approving the order must not take it in as well."""
    scheduler: Scheduler = simulator.services.scheduler
    scheduler.run_now(RECEIPTS_JOB)
    real = getattr(transitions, step)
    ran: list[bool] = []

    def receipts_run_first(*args: object, **kwargs: object) -> object:
        monkeypatch.setattr(transitions, step, real)
        ran.append(scheduler.run_now(RECEIPTS_JOB))
        return real(*args, **kwargs)

    monkeypatch.setattr(transitions, step, receipts_run_first)
    order = simulator.buy(FIXTURE_LISTING, skip_design="true")

    assert ran == [True]
    assert order.status == "approved"


def test_a_custom_order_skips_its_design_and_ships_through_printify_and_the_app(
    simulator: Simulator,
) -> None:
    order = simulator.buy(FIXTURE_LISTING, skip_design="true")
    assert (order.status, order.part.current_version) == ("approved", "v1")
    assert (order.folder / "versions" / "v1.png").is_file()
    assert order.controls["custom"] is True

    _place_on_hold(simulator, order)

    assert order.actions == ["approve", "cancel"]
    order.do("approve")
    assert order.status == "in_production"
    order.do("ship")
    assert (order.status, order.label) == ("shipped", "Send shipped note")
    order.do("deliver")
    assert order.status == "closed"


def _place_on_hold(simulator: Simulator, order: SimulatedOrder) -> None:
    """What the print-file job does, without making a print file."""
    printify = simulator.services.clients.printify_orders(simulator.workspace)
    assert isinstance(printify, StoredPrintifyOrderClient)
    item = OrderLineItem(id="li-1", blueprint_id=1, print_provider_id=1, variant_id=1)
    held = Order(
        id="custom-1",
        app_order_id=f"{PRINTIFY_SHOP}.99",
        status="on-hold",
        line_items=(item,),
        metadata=OrderMetadata(order_type="api", shop_order_id=str(order.receipt)),
    )
    printify.seed_order(PRINTIFY_SHOP, held)
    at = order.store.require(order.receipt).ordered_at
    transitions.print_file_ready(order.store, order.receipt, at=at)
    transitions.printify_status(
        order.store, order.receipt, status="on_hold", printify_order_id=held.id, at=at
    )
