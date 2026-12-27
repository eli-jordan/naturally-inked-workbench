"""The custom-designs feature's timed jobs, their intervals, and what the
receipts job does with the app's clients."""

import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.custom_design_jobs import custom_design_jobs
from etsy_listings.core.application.orders.design_runs import request_run
from etsy_listings.core.application.scheduler import TimedJob
from etsy_listings.core.clients.etsy.receipts import Receipt
from etsy_listings.core.clients.printify import OrderLineItemSpec, OrderSpec, ShippingAddress
from etsy_listings.core.clients.printify.fakes import FakePrintifyClient, FakePrintifyOrderClient
from etsy_listings.core.orders import OrderStore, Parcel, transitions
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import set_etsy_shop_id, set_shop_id
from tests.support.clients import FakeClients
from tests.support.custom_order import BoughtOrder, custom_shop
from tests.support.etsy_cassettes import cassette
from tests.support.listings import applied
from tests.support.pipeline import a_catalog
from tests.support.print_files import approved_order, cut_design
from tests.support.t3 import THREAD, DesignAgent, name_t3_project, turn_asking

SHOP_ID = 67961328
PRINTIFY_SHOP_ID = 28877318
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def _job(workspace: Workspace, name: str, clients: FakeClients | None = None) -> TimedJob:
    jobs = custom_design_jobs(workspace, (clients or FakeClients()).factories())
    return next(job for job in jobs if job.name == name)


def test_the_seven_jobs_run_at_the_technical_design_s_intervals(workspace: Workspace) -> None:
    jobs = custom_design_jobs(workspace, FakeClients().factories())

    assert {job.name: job.every for job in jobs} == {
        "etsy_receipts": timedelta(hours=1),
        "printify_orders": timedelta(hours=1),
        "deadlines": timedelta(minutes=10),
        "design_runs": timedelta(minutes=1),
        "print_files": timedelta(minutes=1),
        "blocked_retry": timedelta(hours=1),
        "retention": timedelta(days=1),
    }
    labels = {job.label for job in jobs}
    assert all(labels), "each job names its work for the backup status"
    assert len(labels) == len(jobs)


def test_the_retention_job_clears_pin_weeks_older_than_8_weeks(workspace: Workspace) -> None:
    monday = datetime.now(UTC).date() - timedelta(weeks=9)
    old = workspace.pinterest_dir() / monday.isoformat()
    old.mkdir(parents=True)

    _job(workspace, "retention").run()

    assert not old.exists()


def test_the_receipts_job_takes_in_orders_through_the_app_s_etsy_clients(
    workspace_root: Path,
) -> None:
    set_etsy_shop_id(workspace_root, SHOP_ID)
    workspace = custom_shop(workspace_root)
    applied(workspace, etsy_listing_id=4630158848)
    # Changed now: the first run looks back only 30 days.
    receipt = Receipt.model_validate(
        cassette("receipt-paid.json") | {"updated_timestamp": int(time.time())}
    )
    clients = FakeClients()
    clients.etsy_receipts.seed_receipt(SHOP_ID, receipt)
    photos = receipt.transactions[0].photo_answers
    clients.uploads.update({photo.photo_url: b"jpeg" for photo in photos})

    _job(workspace, "etsy_receipts", clients).run()

    assert [o.receipt for o in OrderStore(workspace).all()] == [receipt.receipt_id]


def test_the_design_runs_job_starts_queued_runs_through_the_app_s_t3(
    workspace_root: Path,
) -> None:
    workspace = custom_shop(workspace_root)
    name_t3_project(workspace_root)
    order = BoughtOrder(workspace, 1)
    order.bought(NOW)
    record = request_run(workspace, 1, job="photo-check", at=NOW)
    agent = DesignAgent(workspace, {"photo-check": lambda _run: turn_asking()})
    clients = FakeClients()
    clients.cli_host = agent.host()
    design_runs = _job(workspace, "design_runs", clients)
    before = set(threading.enumerate())

    design_runs.run()

    # The queue looks at the thread every few seconds; the agent asks at the first look.
    for _ in range(300):
        if order.runs[0].state == "asking":
            break
        threading.Event().wait(0.05)
    assert agent.sent == [("start", THREAD)]
    assert [(run.id, run.state) for run in order.runs] == [(record.id, "asking")]

    # Left alone, the run's thread looks again in five seconds, when this folder is gone.
    started = set(threading.enumerate()) - before
    [watch] = [t for t in started if t.name == f"design-run-{record.id}"]
    transitions.cancelled(order.store, 1, at=NOW)
    design_runs.run()
    watch.join(timeout=10)
    assert not watch.is_alive()


@pytest.fixture
def order(workspace_root: Path) -> BoughtOrder:
    """An approved custom order in a shop that Etsy and Printify both know."""
    set_shop_id(workspace_root, PRINTIFY_SHOP_ID)
    set_etsy_shop_id(workspace_root, SHOP_ID)
    order = BoughtOrder(custom_shop(workspace_root), 1)
    approved_order(order.store, 1, cut_design())
    return order


@pytest.fixture
def clients() -> FakeClients:
    """The app's clients, whose Etsy has the order's receipt."""
    clients = FakeClients(catalog=a_catalog())
    paid = {**cassette("receipt-paid.json"), "receipt_id": 1}
    clients.etsy_receipts.seed_receipt(SHOP_ID, Receipt.model_validate(paid))
    return clients


def _on_hold(order: BoughtOrder, printify: FakePrintifyOrderClient) -> str:
    """Places the order on hold in Printify, and gives its id there."""
    address = ShippingAddress(
        first_name="T", last_name="B", country="US", address1="1", city="c", zip="z"
    )
    item = OrderLineItemSpec(706, 29, 1021, {"front": "https://images.printify.test/x.png"})
    spec = OrderSpec(external_id="1", line_items=(item,), address_to=address)
    placed = printify.create_order(PRINTIFY_SHOP_ID, spec)
    transitions.print_file_ready(order.store, 1, at=NOW)
    transitions.printify_status(order.store, 1, status="on_hold", printify_order_id=placed, at=NOW)
    return placed


def test_the_print_files_job_creates_the_printify_order_on_hold_through_the_app_s_clients(
    order: BoughtOrder, clients: FakeClients
) -> None:
    """Technical design, *Print files and fulfilment*: its steps follow approval."""
    _job(order.workspace, "print_files", clients).run()

    assert order.status == "on_hold_in_printify"
    assert order.store.require(1).printify_order_id == "fake-order-1"
    assert [spec.external_id for spec in clients.printify_orders.created] == ["1"]


def test_the_printify_orders_job_pushes_tracking_through_the_app_s_clients(
    order: BoughtOrder, clients: FakeClients
) -> None:
    printify = clients.printify_orders
    placed = _on_hold(order, printify)
    printify.submit(PRINTIFY_SHOP_ID, placed)
    printify.ship(PRINTIFY_SHOP_ID, placed, carrier="usps", number="9400")

    _job(order.workspace, "printify_orders", clients).run()

    assert order.status == "shipped"
    assert [(r, s.carrier_name) for r, s in clients.etsy_receipts.shipments_sent] == [(1, "USPS")]


def test_the_retention_job_clears_orders_delivered_90_days_ago_through_the_app_s_clients(
    order: BoughtOrder, clients: FakeClients
) -> None:
    """Technical design, *Retention and backups*: the buyer's photo goes and the order's
    Printify product is deleted."""
    products = FakePrintifyClient()
    clients.printify = products
    clients.printify_orders = FakePrintifyOrderClient(products=products)
    _on_hold(order, clients.printify_orders)
    parcel = Parcel(number="9400", carrier="USPS")
    transitions.shipment(order.store, 1, parcel=parcel, at=NOW)
    transitions.closed(order.store, 1, at=datetime.now(UTC) - timedelta(days=91))

    _job(order.workspace, "retention", clients).run()

    assert not (order.folder / layout.ORDER_VERSIONS_DIR).exists()
    assert products.deleted == ["fake-order-product-1-1"]
