"""The clients a simulator server runs with: Etsy and Printify faked and kept in the simulator
workspace, so a restart keeps every fake order; Printify's read-only catalog and the local
commands (T3 Code, Real-ESRGAN) stay real, so design runs and print files are made for real."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import override
from urllib.parse import urlsplit

from etsy_listings.core import connections
from etsy_listings.core.application.dependencies import DEFAULT_CLIENTS, ClientFactories
from etsy_listings.core.application.simulator.state import SimRecords, SimulatorState
from etsy_listings.core.clients.etsy.fakes import (
    FakeEtsyListingClient,
    FakeEtsyReceiptClient,
    FakeEtsyShopClient,
)
from etsy_listings.core.clients.etsy.receipts import Receipt
from etsy_listings.core.clients.etsy.reviews import EtsyReviewClient, ShopReview
from etsy_listings.core.clients.etsy.uploads import fetch_upload
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    Environment,
    PinterestTokens,
    TokenResponse,
)
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.clients.printify.fakes import FakePrintifyClient, FakePrintifyOrderClient
from etsy_listings.core.clients.printify.orders import Order, OrderLineItem, OrderMetadata
from etsy_listings.core.engine.context import EventSink, RunContext
from etsy_listings.core.workspace.atomic import write_bytes_atomic
from etsy_listings.core.workspace.workspace import Workspace

UPLOADS_PATH = "/simulator/uploads/"


def upload_url(base_url: str, name: str) -> str:
    return f"{base_url.rstrip('/')}{UPLOADS_PATH}{name}"


class StoredReceiptClient(FakeEtsyReceiptClient):
    """The fake buyers' receipts, read from the simulator's records on every call, so a
    purchase made through the simulator pages is seen by the next intake run."""

    def __init__(self, state: SimulatorState, *, clock: Callable[[], float] = time.time) -> None:
        super().__init__(clock=clock)
        self._state = state

    @override
    def held(self, shop_id: int) -> list[Receipt]:
        del shop_id
        return [Receipt.model_validate(r) for r in self._state.read().receipts]

    @override
    def seed_receipt(self, shop_id: int, receipt: Receipt) -> None:
        del shop_id
        with self._state.change() as records:
            stored = records.receipt(receipt.receipt_id)
            if stored is not None:
                stored.update(receipt.model_dump(mode="json"))


class StoredReviewClient(EtsyReviewClient):
    """The reviews fake buyers left through the simulator's controls."""

    def __init__(self, state: SimulatorState) -> None:
        self._state = state

    @override
    def reviews_since(self, shop_id: int, since: int) -> list[ShopReview]:
        del shop_id
        reviews = [ShopReview.model_validate(r) for r in self._state.read().reviews]
        return [r for r in reviews if (r.created_timestamp or 0) >= since]


class StoredPrintifyOrderClient(FakePrintifyOrderClient):
    """Printify's orders held as the in-memory fake holds them, written to the simulator's
    records after every change and read back when the server starts."""

    def __init__(self, state: SimulatorState) -> None:
        super().__init__()
        self._state = state
        records = state.read()
        for stored in records.printify_orders:
            shop_id = int(stored["shop_id"])
            super().seed_order(shop_id, Order.model_validate(stored["order"]))
        self._next = records.printify_next

    @override
    def seed_order(self, shop_id: int, order: Order) -> None:
        super().seed_order(shop_id, order)
        self._save()

    def deliver(self, shop_id: int, order_id: str, *, at: str) -> Order:
        """The carrier reports every package delivered; ``at`` is Printify's time format."""
        order = self._order(shop_id, order_id)
        shipments = tuple(s.model_copy(update={"delivered_at": at}) for s in order.shipments)
        delivered = order.model_copy(update={"shipments": shipments})
        self.seed_order(shop_id, delivered)
        return delivered

    def add_synced(self, shop_id: int, receipt: int, *, quantity: int) -> Order:
        """A stock order imported into Printify with manual approval."""
        self._next += 1
        order = Order(
            id=f"fake-order-{self._next}",
            app_order_id=f"{shop_id}.{self._next}",
            status="on-hold",
            line_items=(
                # The simulator never reads which garment a stock order is.
                OrderLineItem(
                    id=f"fake-line-item-{self._next}-1",
                    blueprint_id=0,
                    print_provider_id=0,
                    variant_id=0,
                    quantity=quantity,
                    status="on-hold",
                ),
            ),
            metadata=OrderMetadata(order_type="api", shop_order_id=str(receipt)),
            sales_channel_type_id=2,
        )
        self.seed_order(shop_id, order)
        return order

    def _save(self) -> None:
        orders = [
            {"shop_id": shop_id, "order": order.model_dump(mode="json")}
            for (shop_id, _), order in self._orders.items()
        ]

        def store(records: SimRecords) -> None:
            records.printify_orders = orders
            records.printify_next = self._next

        self._state.apply(store)


def photo_fetch(state: SimulatorState, base_url: str) -> Callable[[str], bytes]:
    """A receipt's photo: the simulator's own upload when the URL names one, else Etsy's."""
    ours = urlsplit(upload_url(base_url, ""))

    def fetch(url: str) -> bytes:
        parts = urlsplit(url)
        if (parts.scheme, parts.netloc) == (ours.scheme, ours.netloc) and parts.path.startswith(
            UPLOADS_PATH
        ):
            path = state.upload_path(parts.path.removeprefix(UPLOADS_PATH))
            if path is None:
                raise FileNotFoundError(url)
            return path.read_bytes()
        return fetch_upload(url)

    return fetch


def seed_simulator_pinterest_tokens(workspace: Workspace, *, now: datetime) -> None:
    """Write dummy Pinterest token files in the simulator workspace so it starts connected
    without ever holding real tokens (ADR-0082)."""
    for env in (Environment.PRODUCTION, Environment.SANDBOX):
        path = connections.pinterest_tokens_file(workspace.root, env)
        if path.is_file():
            continue
        tokens = PinterestTokens.bought(
            TokenResponse(
                access_token=f"pina_simulator-{env.value}",
                refresh_token=f"pinr_simulator-{env.value}",
                expires_in=int(timedelta(days=30).total_seconds()),
                refresh_token_expires_in=int(timedelta(days=60).total_seconds()),
                scope="boards:read,boards:write,pins:read,pins:write,user_accounts:read",
            ),
            env,
            now.astimezone(UTC),
        )
        write_bytes_atomic(path, (tokens.model_dump_json(indent=2) + "\n").encode("utf-8"))


def simulator_clients(root: Path, base_url: str) -> ClientFactories:
    """One instance of each fake for the server's life: the timed jobs and the requests
    must see the same Printify orders."""
    state = SimulatorState(root)
    receipts = StoredReceiptClient(state)
    products = FakePrintifyClient()
    orders = StoredPrintifyOrderClient(state)
    listings = FakeEtsyListingClient(
        shipping_profiles=[], production_partners=[], sections=[], policies=[]
    )
    shops = FakeEtsyShopClient()
    reviews = StoredReviewClient(state)
    pinterest_prod = FakePinterest(
        Environment.PRODUCTION,
        username="simulator-studio",
        boards=[ApiBoard(id="sim-board-1", name="Graphic Tees")],
    )
    pinterest_sandbox = FakePinterest(
        Environment.SANDBOX,
        username="simulator-studio",
        boards=[ApiBoard(id="sim-sandbox-board-1", name="Graphic Tees")],
    )
    return replace(
        DEFAULT_CLIENTS,
        etsy_listing=lambda _root: listings,
        etsy_shop=lambda _root: shops,
        printify=lambda _workspace: products,
        printify_orders=lambda _workspace: orders,
        etsy_market=lambda _workspace: None,
        etsy_receipts=lambda _root: receipts,
        etsy_reviews=lambda _root: reviews,
        etsy_upload=photo_fetch(state, base_url),
        pinterest=lambda _workspace, env: (
            pinterest_prod if env is Environment.PRODUCTION else pinterest_sandbox
        ),
    )


def local_only_context(workspace: Workspace, on_event: EventSink | None = None) -> RunContext:
    """Deploys in the simulator render for real and report Printify and Etsy blocked: the copy
    keeps the live Printify token for the catalog, and a deploy must never use it."""
    context = RunContext(
        workspace=workspace, catalog=DEFAULT_CLIENTS.catalog(workspace), printify=None, etsy=None
    )
    return context if on_event is None else context.with_event_sink(on_event)
