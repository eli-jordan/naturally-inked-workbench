"""A gift's two names and the ship-by date over the API: what the order page and the Orders list
show, and how the app and the extension record a date moved on Etsy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.follow_ups import FollowUp
from etsy_listings.core.orders.model import PrintifyShip
from etsy_listings.core.orders.store import OrderStore
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app

from tests.support.custom_order import Api
from tests.support.follow_ups import FollowUps

RECEIPT = 4271500002
NOW = datetime.now(UTC).replace(microsecond=0)
DUE = NOW + timedelta(hours=20)
ESTIMATE = NOW + timedelta(days=4)
WEEK_LATER = DUE + timedelta(days=7)
EXTENSION = f"/api/extension/orders/{RECEIPT}/ship-by"


@pytest.fixture
def api(workspace: Workspace, tmp_path: Path) -> Api:
    """The API to a gift Printify expects to ship after its date, for any extension build."""
    gift = FollowUp(
        receipt=RECEIPT,
        ordered_at=NOW - timedelta(days=5),
        buyer_first_name="Judy",
        buyer_name="Judy Rivera",
        buyer_name_looked_up=True,
        recipient_name="Monica Bell",
        is_gift=True,
        ship_by=DUE,
        printify_ship=PrintifyShip(status="in-production", ships_at=ESTIMATE),
    )
    FollowUps(workspace).save(gift)
    return Api(TestClient(create_app(workspace, extension_dir=tmp_path))).of(RECEIPT)


def _change(workspace: Workspace, **fields: object) -> None:
    OrderStore(workspace).update(RECEIPT, lambda order: order.model_copy(update=fields))


def test_the_list_and_the_page_name_the_etsy_buyer_and_the_recipient(api: Api) -> None:
    names = {"buyer": "Judy Rivera", "recipient": "Monica Bell"}

    assert api.rows()[RECEIPT]["people"] == names
    assert api.get()["people"] == names


@pytest.mark.parametrize(
    ("known", "buyer"),
    [
        ({"buyer_name_looked_up": False, "is_gift": False}, "Judy"),
        ({"buyer_name_looked_up": False, "is_gift": True}, None),
        ({"buyer_name_looked_up": True, "is_gift": True}, "Judy"),
    ],
)
def test_a_gift_calls_nobody_the_buyer_until_etsy_names_them(
    api: Api, workspace: Workspace, known: dict[str, bool], buyer: str | None
) -> None:
    _change(workspace, buyer_name=None, **known)

    assert api.rows()[RECEIPT]["people"] == {"buyer": buyer, "recipient": "Monica Bell"}


def test_an_order_at_risk_offers_only_dates_after_printifys_estimate(api: Api) -> None:
    shown = api.get()

    assert shown["next_step"]["kind"] == "ship_by"
    ship_by = shown["ship_by"]
    assert ship_by["risk"].startswith("Printify expects to ship it on")
    assert ship_by["can_extend"]
    assert all(datetime.fromisoformat(date) > ESTIMATE for date in ship_by["dates"])
    assert ship_by["suggested"] in ship_by["dates"]
    row = api.rows()[RECEIPT]
    assert row["ship_by_risk"] == ship_by["risk"]
    assert row["printify_ships_at"] == ship_by["printify_ships_at"]


def test_the_seller_says_they_moved_the_date_on_etsy(api: Api) -> None:
    moved = api.post("/ship-by", {"to": WEEK_LATER.isoformat()})["ship_by"]
    api.post("/ship-by", {"to": (DUE + timedelta(days=30)).isoformat()}, status=422)

    assert datetime.fromisoformat(moved["due"]) == WEEK_LATER
    assert datetime.fromisoformat(moved["moved_from"]) == DUE
    assert (moved["can_extend"], moved["risk"]) == (False, None)
    assert datetime.fromisoformat(api.rows()[RECEIPT]["ship_by"]) == WEEK_LATER


@pytest.mark.parametrize(
    ("fields", "shown"),
    [
        pytest.param({"shipped_at": NOW}, (NOW, DUE), id="shipped"),
        pytest.param({"shipped_at": NOW, "ship_by": NOW}, (NOW, None), id="date replaced by Etsy"),
        pytest.param({"cancelled_at": NOW}, (None, None), id="cancelled"),
    ],
)
def test_the_list_says_when_an_order_shipped_and_by_when_it_had_to(
    api: Api,
    workspace: Workspace,
    fields: dict[str, datetime],
    shown: tuple[datetime | None, datetime | None],
) -> None:
    _change(workspace, **fields)

    row = api.rows()[RECEIPT]

    dates = [row["shipped_at"], row["ship_by"]]
    assert tuple(datetime.fromisoformat(date) if date else None for date in dates) == shown


def test_a_dismissed_warning_leaves_the_order_waiting(api: Api) -> None:
    shown = api.post("/ship-by/dismiss")

    assert (shown["ship_by"]["risk"], shown["group"]) == (None, "waiting")


def test_the_extension_fills_etsys_dialog_and_reports_the_date_it_took(api: Api) -> None:
    to = int(WEEK_LATER.timestamp())

    filled = api.get(EXTENSION, to=to)
    copied = api.get("/ship-by/note", to=WEEK_LATER.isoformat())
    api.post(EXTENSION, {"to": to})

    assert filled["to"] == to
    assert filled["note"].startswith("Hi Judy,")
    assert copied["note"] == filled["note"], "a phone gets the same note to copy"
    due = api.get()["ship_by"]["due"]
    assert int(datetime.fromisoformat(due).timestamp()) == to


def test_an_order_the_app_doesnt_know_is_a_404(api: Api) -> None:
    missing = api.of(1)
    extension = "/api/extension/orders/1/ship-by"

    missing.get(extension, 404, to=1)
    missing.post(extension, {"to": 1}, status=404)
    missing.post("/ship-by/dismiss", status=404)
    missing.get("/ship-by/note", 404, to=NOW.isoformat())
