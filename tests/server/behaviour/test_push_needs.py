"""The notifier's orders that need the seller are the Orders list's Needs you group, whatever the
reason (technical design, *What needs the seller*)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.follow_ups import Item
from etsy_listings.core.push.needs import REASONS, Need, needs_you
from etsy_listings.core.workspace.sqlite import KV_FOLLOW_UPS_SYNC, kv_set, state_db
from etsy_listings.server.api.app import create_app

from tests.support.push import ITEM, TITLE, Orders, push_workspace

NOW = datetime(2026, 12, 8, 9, 30, tzinfo=UTC)


@pytest.fixture
def orders(workspace_root: Path) -> Orders:
    return Orders(push_workspace(workspace_root), NOW)


def _need(orders: Orders, receipt: int) -> Need:
    [need] = [n for n in needs_you(orders.workspace, now=NOW) if n.receipt == receipt]
    return need


def test_the_notifier_and_the_orders_list_agree_on_what_needs_the_seller(
    workspace_root: Path,
) -> None:
    workspace = push_workspace(workspace_root)
    orders = Orders(workspace, datetime.now(UTC))
    by_reason = orders.every_reason()
    orders.waiting()

    needs = needs_you(workspace, now=datetime.now(UTC))
    listed = TestClient(create_app(workspace)).get("/api/orders").json()

    in_needs_you = {row["receipt"] for row in listed["orders"] if row["group"] == "needs_you"}
    assert {need.receipt for need in needs} == in_needs_you
    assert listed["needs_you"] == len(needs)
    assert {need.reason: need.receipt for need in needs} == by_reason
    assert set(by_reason) == REASONS
    assert {need.item for need in needs} == {ITEM}
    assert {need.first_name for need in needs} == {"Sarah"}


def test_a_need_carries_the_order_cards_colour_size_ship_by_and_picture(orders: Orders) -> None:
    regular = orders.follow_up(
        ship_by=NOW + timedelta(days=5),
        printify_approval_url="https://printify.example/o/1",
        items=[Item(transaction_id=1, listing_id=42, title=TITLE, variant="Crimson · M")],
    )
    custom = orders.add("proof_ready")
    image = "https://i.etsystatic.com/42/il_570xN.jpg"
    with state_db(orders.workspace).write() as conn:
        kv_set(conn, KV_FOLLOW_UPS_SYNC, json.dumps({"listing_images": {"42": image}}))

    need = _need(orders, regular)
    assert (need.variant, need.ship_by, need.image) == ("Crimson · M", "13 Dec", image)
    need = _need(orders, custom)
    assert (need.variant, need.image) == ("Ivory · L", None)


def test_a_shipped_order_names_no_ship_by_day(orders: Orders) -> None:
    assert _need(orders, orders.add("shipped")).ship_by == ""


def test_a_late_order_says_how_many_days_late_printify_expects_it(orders: Orders) -> None:
    need = _need(orders, orders.late())

    assert (need.reason, need.days_late) == ("ship_by_risk", 6)
    assert need.detail == "Printify expects to ship it on 15 Dec"
