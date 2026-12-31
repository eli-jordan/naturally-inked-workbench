"""Pinterest's API v5 through real ``httpx``, replaying the hand-written cassettes
(``tests/support/pinterest_api.py``), and the fake held to the same answers."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest

from etsy_listings.core.clients.pinterest import (
    Environment,
    ImageBase64,
    NewBoard,
    NewPin,
    PinDay,
    PinterestAuthError,
    PinterestBudgetSpentError,
    PinterestError,
    PinterestRateLimitedError,
    PinterestUnreachableError,
    tokens,
)
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest_api import ACCESS_LIFETIME, Pinterest, cassette

START, END = date(2026, 10, 2), date(2026, 12, 30)
PIN = "300000000000000001"
API = "https://api.pinterest.com/v5"
SANDBOX_API = "https://api-sandbox.pinterest.com/v5"
NO_HINT = httpx.Response(429, json={"code": 8, "message": "Slow down"})

NEW_PIN = NewPin(
    board_id="400000000000000001",
    title="Retro cat tee",
    description="A made-up description",
    link="https://www.etsy.com/listing/9000000001/example",
    alt_text="A made-up alt text",
    media_source=ImageBase64(data="ZmFrZS1qcGVn"),
    ai_disclosures=("AI_MODIFIED", "SYNTHETIC_PERFORMER"),
)


def test_the_account_boards_and_pins_are_decoded(ws: Workspace) -> None:
    pinterest = Pinterest(ws, cassette("user-account"), cassette("boards"))

    account = pinterest.client.user_account()
    boards = pinterest.client.boards()

    assert (account.username, account.account_type) == ("examplestudio", "BUSINESS")
    assert [(b.id, b.name) for b in boards] == [
        ("200000000000000001", "Cat Shirts"),
        ("200000000000000002", "Hiking Gifts"),
    ]
    assert pinterest.urls == [f"{API}/user_account", f"{API}/boards?page_size=250"]
    assert pinterest.bearers == ["Bearer pina_fake-first"] * 2


def test_pins_follow_the_bookmark_to_the_end(ws: Workspace) -> None:
    pinterest = Pinterest(ws, cassette("pins-page-1"), cassette("pins-page-2"))

    pins = pinterest.client.pins()

    assert [pin.id[-1] for pin in pins] == ["1", "2", "3"]
    assert (pins[0].title, pins[0].board_id) == ("Retro cat tee", "200000000000000001")
    assert pins[0].link == "https://www.etsy.com/listing/9000000001/example"
    assert (pins[2].title, pins[2].link) == (None, None)
    assert [dict(request.url.params) for request in pinterest.api.requests] == [
        {"page_size": "100"},
        {"page_size": "100", "bookmark": "ZmFrZS1ib29rbWFyaw=="},
    ]


def test_pins_since_a_time_stop_at_the_first_page_wholly_older(ws: Workspace) -> None:
    published = datetime(2026, 12, 28, 1, 0, tzinfo=UTC)  # both of page 1's pins
    second = timedelta(seconds=1)
    older = Pinterest(ws, cassette("pins-page-1"))
    reached = Pinterest(ws, cassette("pins-page-1"), cassette("pins-page-2"))

    assert len(older.client.pins(since=published + second)) == 2
    assert len(reached.client.pins(since=published)) == 3

    assert (len(older.urls), len(reached.urls)) == (1, 2)


def test_a_pins_days_carry_their_numbers_and_whether_they_are_final(ws: Workspace) -> None:
    pinterest = Pinterest(ws, cassette("pin-analytics"))

    days = pinterest.client.pin_analytics(PIN, START, END)

    assert days[0] == PinDay(
        date=date(2026, 12, 26),
        data_status="READY",
        impressions=120,
        saves=4,
        pin_clicks=9,
        outbound_clicks=3,
    )
    assert [day.is_final for day in days] == [True, True, False, False]
    assert days[3].impressions == 0
    assert pinterest.api.path == f"/v5/pins/{PIN}/analytics"
    assert dict(pinterest.api.params) == {
        "start_date": "2026-10-02",
        "end_date": "2026-12-30",
        "metric_types": "IMPRESSION,SAVE,PIN_CLICK,OUTBOUND_CLICK",
    }


def test_a_board_and_a_pin_are_made_in_the_sandbox(ws: Workspace) -> None:
    pinterest = Pinterest(
        ws,
        cassette("sandbox-board-created"),
        cassette("sandbox-pin-created"),
        environment=Environment.SANDBOX,
    )

    board = pinterest.client.create_board(NewBoard(name="Sandbox · Cat Shirts"))
    sent_board = pinterest.api.body
    pin = pinterest.client.create_pin(NEW_PIN)

    assert (board.id, pin.id) == ("400000000000000001", "500000000000000001")
    assert pinterest.urls == [f"{SANDBOX_API}/boards", f"{SANDBOX_API}/pins"]
    assert sent_board == {"name": "Sandbox · Cat Shirts", "description": "", "privacy": "PUBLIC"}
    assert pinterest.api.body == {
        "board_id": "400000000000000001",
        "title": "Retro cat tee",
        "description": "A made-up description",
        "link": "https://www.etsy.com/listing/9000000001/example",
        "alt_text": "A made-up alt text",
        "media_source": {
            "source_type": "image_base64",
            "content_type": "image/jpeg",
            "data": "ZmFrZS1qcGVn",
        },
        "ai_disclosures": {"values": ["AI_MODIFIED", "SYNTHETIC_PERFORMER"]},
    }


def test_the_sandbox_is_never_asked_for_analytics(ws: Workspace) -> None:
    pinterest = Pinterest(ws, {}, environment=Environment.SANDBOX)

    with pytest.raises(PinterestError, match="sandbox"):
        pinterest.client.pin_analytics(PIN, START, END)
    assert pinterest.api.calls == 0


# ------------------------------------------------------------------ rate limits


def test_a_429_waits_as_long_as_pinterest_asks_then_backs_off(ws: Workspace) -> None:
    pinterest = Pinterest(ws, cassette("rate-limited"), NO_HINT, NO_HINT, cassette("boards"))

    assert len(pinterest.client.boards()) == 2
    assert pinterest.slept == [7, 4, 8]


def test_five_429s_give_up(ws: Workspace) -> None:
    pinterest = Pinterest(ws, NO_HINT)

    with pytest.raises(PinterestRateLimitedError) as refused:
        pinterest.client.create_pin(NEW_PIN)

    assert pinterest.api.calls == 5
    assert pinterest.slept == [2, 4, 8, 16]
    assert refused.value.status == 429


def test_a_wait_of_hours_gives_up_at_once(ws: Workspace) -> None:
    """The day's limit resets at midnight; a job must not sleep until then."""
    tomorrow = httpx.Response(429, headers={"Retry-After": "40000"}, json={})
    pinterest = Pinterest(ws, tomorrow)

    with pytest.raises(PinterestRateLimitedError):
        pinterest.client.boards()

    assert (pinterest.api.calls, pinterest.slept) == (1, [])


# ------------------------------------------------------------- refused sign-ins


def test_a_restricted_feature_is_not_retried(
    ws: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    pinterest = Pinterest(ws, cassette("restricted-feature"))

    with pytest.raises(PinterestError, match="Trial access doesn't allow this") as refused:
        pinterest.client.boards()

    assert (refused.value.status, refused.value.code) == (401, 3)
    assert (pinterest.api.calls, pinterest.grant.refreshes) == (1, 0)
    assert "GET /boards" in caplog.text


def test_a_rejected_token_is_refreshed_once_and_the_call_made_again(ws: Workspace) -> None:
    pinterest = Pinterest(ws, cassette("token-rejected"), cassette("boards"))

    assert len(pinterest.client.boards()) == 2
    assert pinterest.bearers == ["Bearer pina_fake-first", "Bearer pina_fake-refresh-1"]


def test_a_second_rejection_needs_the_seller(ws: Workspace) -> None:
    pinterest = Pinterest(ws, cassette("token-rejected"), environment=Environment.SANDBOX)

    with pytest.raises(PinterestAuthError, match="pinterest auth") as refused:
        pinterest.client.boards()

    assert refused.value.environment is Environment.SANDBOX
    assert (pinterest.api.calls, pinterest.grant.refreshes) == (2, 1)


def test_a_new_pair_that_cannot_be_saved_is_never_used(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0027: using it would leave a spent refresh token as the only one on disk."""
    pinterest = Pinterest(ws, cassette("boards"))
    before = pinterest.token_file.read_bytes()
    pinterest.clock.advance(ACCESS_LIFETIME)

    def full_disk(*_: Any, **__: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(tokens, "write_bytes_atomic", full_disk)
    with pytest.raises(OSError, match="no space left"):
        pinterest.client.boards()

    assert pinterest.grant.refreshes == 1
    assert pinterest.api.calls == 0
    assert pinterest.token_file.read_bytes() == before


# --------------------------------------------------------------- other failures


@pytest.mark.parametrize(
    ("answer", "message", "status"),
    [
        (httpx.Response(404, json={"code": 50, "message": "Pin not found."}), "Pin not found", 404),
        (httpx.Response(502, text="<html>Bad Gateway</html>"), "Bad Gateway", 502),
        (httpx.ReadTimeout("too slow"), "reach Pinterest", None),
        (httpx.Response(200, text="<html>hello</html>"), "couldn't read", 200),
        (httpx.Response(200, json={"items": [{"name": "no id"}]}), "couldn't read", None),
    ],
    ids=["refused", "5xx", "timeout", "not JSON", "another shape"],
)
def test_anything_else_is_a_pinterest_error_after_one_call(
    ws: Workspace, answer: Any, message: str, status: int | None
) -> None:
    pinterest = Pinterest(ws, answer)

    with pytest.raises(PinterestError, match=message) as refused:
        pinterest.client.boards()

    assert refused.value.status == status
    unanswered = isinstance(answer, httpx.TransportError)
    assert isinstance(refused.value, PinterestUnreachableError) is unanswered
    assert (pinterest.api.calls, pinterest.slept) == (1, [])


# ------------------------------------------------------------- the day's budget


def test_every_request_counts_in_both_environments_and_the_utc_day_starts_again(
    ws: Workspace,
) -> None:
    production = Pinterest(ws, NO_HINT, cassette("boards"))
    sandbox = Pinterest(
        ws, cassette("boards"), environment=Environment.SANDBOX, clock=production.clock
    )

    production.client.boards()
    sandbox.client.boards()
    assert production.calls.today() == 3

    production.clock.advance(timedelta(hours=11, minutes=59))
    assert production.calls.today() == 3
    production.clock.advance(timedelta(minutes=1))
    assert production.calls.today() == 0
    sandbox.client.boards()
    assert production.calls.today() == 1


def test_analytics_stop_at_900_calls_and_the_rest_keep_the_last_100(ws: Workspace) -> None:
    pinterest = Pinterest(ws, cassette("pin-analytics"))
    pinterest.client.pin_analytics(PIN, START, END)
    pinterest.calls.spend(898)
    pinterest.client.pin_analytics(PIN, START, END)
    assert pinterest.calls.today() == 900

    with pytest.raises(PinterestBudgetSpentError, match="900"):
        pinterest.client.pin_analytics(PIN, START, END)
    assert (pinterest.api.calls, pinterest.calls.today()) == (2, 900)

    pinterest.api.replies = (cassette("boards"),)
    assert len(pinterest.client.boards()) == 2
    assert pinterest.calls.today() == 901
