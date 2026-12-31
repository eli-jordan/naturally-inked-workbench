"""``FakePinterest``: the same answers as the HTTP client replaying the cassettes, and the
failures a test or the simulator scripts."""

from __future__ import annotations

import re
from datetime import date

import pytest

from etsy_listings.core.clients.pinterest import (
    Environment,
    ImageBase64,
    NewBoard,
    NewPin,
    PinDay,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
    PinterestRateLimitedError,
    is_sandbox_name,
    sandbox_board_name,
)
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest_api import CASSETTES, Pinterest, cassette

START, END = date(2026, 12, 27), date(2026, 12, 30)
PIN = "300000000000000001"


def test_every_cassette_token_is_a_made_up_one() -> None:
    texts = [path.read_text(encoding="utf-8") for path in CASSETTES.glob("*.json")]
    tokens = [token for text in texts for token in re.findall(r"pin[ar]_[\w-]+", text)]

    assert tokens
    assert all(re.match(r"pin[ar]_fake-", token) for token in tokens), tokens


def new_pin(board_id: str) -> NewPin:
    return NewPin(
        board_id=board_id,
        title="Retro cat tee",
        description="A made-up description",
        link="https://www.etsy.com/listing/9000000001/example",
        alt_text="A made-up alt text",
        media_source=ImageBase64(data="ZmFrZS1qcGVn"),
        ai_disclosures=("AI_MODIFIED",),
    )


@pytest.fixture(params=["http", "fake"])
def production(request: pytest.FixtureRequest, ws: Workspace) -> PinterestClient:
    def replaying(*names: str) -> PinterestClient:
        return Pinterest(ws, *map(cassette, names)).client

    if request.param == "http":
        return replaying("user-account", "boards", "pins-page-1", "pins-page-2", "pin-analytics")
    return FakePinterest(
        username="examplestudio",
        boards=replaying("boards").boards(),
        pins=replaying("pins-page-1", "pins-page-2").pins(),
        days={PIN: replaying("pin-analytics").pin_analytics(PIN, START, END)},
    )


def test_the_fake_reads_like_the_client(production: PinterestClient) -> None:
    assert production.environment is Environment.PRODUCTION
    assert production.user_account().username == "examplestudio"
    assert [board.name for board in production.boards()] == ["Cat Shirts", "Hiking Gifts"]
    assert [pin.title for pin in production.pins()] == ["Retro cat tee", "Cat mom shirt", None]
    days = production.pin_analytics(PIN, date(2026, 12, 26), date(2026, 12, 29))
    assert [day.impressions for day in days] == [120, 80, 15, 0]


@pytest.fixture(params=["http", "fake"])
def sandbox(request: pytest.FixtureRequest, ws: Workspace) -> PinterestClient:
    if request.param == "fake":
        return FakePinterest(Environment.SANDBOX)
    made = map(cassette, ("sandbox-board-created", "sandbox-pin-created"))
    return Pinterest(ws, *made, environment=Environment.SANDBOX).client


def test_the_fake_makes_boards_and_pins_like_the_client(sandbox: PinterestClient) -> None:
    board = sandbox.create_board(NewBoard(name="Sandbox · Cat Shirts"))
    pin = sandbox.create_pin(new_pin(board.id))

    assert board.name == "Sandbox · Cat Shirts"
    assert board.id.isdigit()
    assert (pin.board_id, pin.title) == (board.id, "Retro cat tee")
    assert pin.link == "https://www.etsy.com/listing/9000000001/example"
    with pytest.raises(PinterestError, match="sandbox has no pin analytics"):
        sandbox.pin_analytics(pin.id, START, END)


@pytest.mark.parametrize("kind", ["http", "fake"])
@pytest.mark.parametrize(
    ("environment", "name"),
    [
        (Environment.SANDBOX, "Cat Shirts"),
        (Environment.PRODUCTION, "Sandbox · Cat Shirts"),
        (Environment.PRODUCTION, "sandbox · cat shirts"),
    ],
)
def test_a_board_whose_name_says_the_wrong_environment_is_never_made(
    ws: Workspace, kind: str, environment: Environment, name: str
) -> None:
    fake = FakePinterest(environment)
    http = Pinterest(ws, {}, environment=environment)
    client = fake if kind == "fake" else http.client

    with pytest.raises(ValueError, match="sandbox"):
        client.create_board(NewBoard(name=name))

    assert (fake.calls, http.api.calls) == ([], 0)


def test_a_sandbox_board_s_name_fits_and_is_its_board_s_alone() -> None:
    long = "Funny Hiking and Camping Shirts for the Whole Family"
    names = [sandbox_board_name(name) for name in ("Cat  Shirts", long, f"{long} 2", "C" * 40)]

    assert names[0] == "Sandbox · Cat Shirts"
    assert names[1].startswith("Sandbox · Funny Hiking and Camping")
    assert names[3] == "Sandbox · " + "C" * 40
    assert len(set(names)) == len(names)
    assert max(map(len, names)) == 50
    assert all(map(is_sandbox_name, names))
    assert not is_sandbox_name("Sandbox Toys")


def test_what_is_made_is_listed_and_kept_as_sent() -> None:
    fake = FakePinterest(Environment.SANDBOX)
    board = fake.create_board(NewBoard(name="Sandbox · Cat Shirts"))
    sent = new_pin(board.id)
    pin = fake.create_pin(sent)

    assert fake.boards() == [board]
    assert fake.pins() == [pin]
    assert fake.sent == {pin.id: sent}
    assert fake.create_pin(sent).id != pin.id


def test_only_the_days_asked_for_are_answered() -> None:
    days = [PinDay(date=date(2026, 12, n), data_status="READY", saves=n) for n in (26, 27, 30, 31)]
    fake = FakePinterest(days={PIN: days})

    assert [day.saves for day in fake.pin_analytics(PIN, START, END)] == [27, 30]


def test_an_unknown_board_or_pin_is_refused() -> None:
    fake = FakePinterest()

    with pytest.raises(PinterestError) as no_board:
        fake.create_pin(new_pin("200000000000000009"))
    with pytest.raises(PinterestError) as no_pin:
        fake.pin_analytics(PIN, START, END)

    assert (no_board.value.status, no_pin.value.status) == (404, 404)
    assert fake.pins() == []


def test_scripted_failures_come_in_order_and_then_it_works_again() -> None:
    fake = FakePinterest()
    fake.rate_limit(times=2)
    fake.fail(PinterestAuthError(Environment.PRODUCTION, "Consent was withdrawn."))

    for _ in range(2):
        with pytest.raises(PinterestRateLimitedError):
            fake.pins()
    with pytest.raises(PinterestAuthError):
        fake.boards()

    assert fake.boards() == []
    assert fake.calls == ["pins", "pins", "boards", "boards"]
