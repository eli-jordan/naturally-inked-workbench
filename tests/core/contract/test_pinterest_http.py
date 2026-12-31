"""Pinterest's API v5 through real ``httpx``, replaying the hand-written cassettes
(``tests/support/pinterest_api.py``), and the fake held to the same answers."""

from __future__ import annotations

import threading
import traceback
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest

from etsy_listings.core.clients.pinterest import (
    DailyCalls,
    Environment,
    ImageBase64,
    NewBoard,
    NewPin,
    PinDay,
    PinterestAuthError,
    PinterestBudgetSpentError,
    PinterestClient,
    PinterestError,
    PinterestRateLimitedError,
    PinterestUnreachableError,
    tokens,
)
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest_api import (
    ACCESS_LIFETIME,
    Clock,
    Pinterest,
    calls_made,
    cassette,
    oauth_client,
)

START, END = date(2026, 10, 2), date(2026, 12, 30)
PIN = "300000000000000001"
API = "https://api.pinterest.com/v5"
SANDBOX_API = "https://api-sandbox.pinterest.com/v5"
MARKER = "pina_fake-secret-in-an-answer"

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


def test_a_pins_days_carry_their_numbers_and_whether_they_are_still_counted(ws: Workspace) -> None:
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
    assert [day.is_pending for day in days] == [False, False, True, True]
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


@pytest.mark.parametrize(
    ("hint", "waits"),
    [
        (None, None),
        ("7", timedelta(seconds=7)),
        ("40000", timedelta(seconds=40000)),
        ("Wed, 30 Dec 2026 18:30:00 GMT", timedelta(hours=6, minutes=30)),
        ("Wed, 30 Dec 2026 08:00:00 GMT", timedelta()),
        ("99999999999", timedelta(days=2)),
        ("inf", None),
        ("soon", None),
    ],
)
def test_a_429_is_never_slept_through_and_says_when_to_call_again(
    ws: Workspace, hint: str | None, waits: timedelta | None
) -> None:
    headers = {} if hint is None else {"Retry-After": hint}
    pinterest = Pinterest(ws, httpx.Response(429, headers=headers, json={"code": 8}))

    with pytest.raises(PinterestRateLimitedError) as refused:
        pinterest.client.create_pin(NEW_PIN)

    assert (pinterest.api.calls, refused.value.status) == (1, 429)
    assert refused.value.retry_at == (None if waits is None else pinterest.clock.at + waits)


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
        (httpx.Response(404, json={"code": 50, "message": f"no {MARKER}"}), "pin not found", 404),
        (httpx.Response(502, text=f"<html>{MARKER}</html>"), "bad gateway", 502),
        (httpx.ReadTimeout(MARKER), "it took too long", None),
        (httpx.Response(200, text=MARKER), "couldn't read", 200),
        (httpx.Response(200, json={"items": [{"name": MARKER}]}), "items.0.id: missing", None),
    ],
    ids=["refused", "5xx", "timeout", "not JSON", "another shape"],
)
def test_anything_else_is_a_pinterest_error_in_the_app_s_own_words(
    ws: Workspace, answer: Any, message: str, status: int | None
) -> None:
    pinterest = Pinterest(ws, answer)

    with pytest.raises(PinterestError, match=message) as refused:
        pinterest.client.boards()

    assert refused.value.status == status
    unanswered = isinstance(answer, httpx.TransportError)
    assert isinstance(refused.value, PinterestUnreachableError) is unanswered
    assert MARKER not in "".join(traceback.format_exception(refused.value))
    assert pinterest.api.calls == 1


# ------------------------------------------------------------- the day's budget


def test_every_request_counts_in_both_environments_and_the_utc_day_starts_again(
    ws: Workspace,
) -> None:
    production = Pinterest(ws, cassette("boards"))
    sandbox = Pinterest(
        ws, cassette("boards"), environment=Environment.SANDBOX, clock=production.clock
    )

    production.client.boards()
    production.client.boards()
    sandbox.client.boards()
    assert production.calls.today() == 3

    production.clock.advance(timedelta(hours=11, minutes=59))
    assert production.calls.today() == 3
    production.clock.advance(timedelta(minutes=1))
    assert production.calls.today() == 0
    sandbox.client.boards()
    assert production.calls.today() == 1


CALLS: dict[str, tuple[str, Callable[[PinterestClient], object]]] = {
    "stats": ("pin-analytics", lambda client: client.pin_analytics(PIN, START, END)),
    "a list": ("boards", lambda client: client.boards()),
    "a create": ("sandbox-pin-created", lambda client: client.create_pin(NEW_PIN)),
}


@pytest.mark.parametrize(("call", "limit"), [("stats", 700), ("a list", 900), ("a create", 950)])
def test_each_kind_of_call_stops_at_its_own_part_of_the_day_s(
    ws: Workspace, call: str, limit: int
) -> None:
    answer, make = CALLS[call]
    pinterest = Pinterest(ws, cassette(answer))
    calls_made(ws, limit - 1)

    make(pinterest.client)
    with pytest.raises(PinterestBudgetSpentError, match=str(limit)) as refused:
        make(pinterest.client)

    assert (pinterest.api.calls, pinterest.calls.today()) == (1, limit)
    assert (refused.value.sent, refused.value.may_have_worked) == (False, False)


def test_a_request_sent_again_with_a_new_token_is_counted_again(ws: Workspace) -> None:
    pinterest = Pinterest(ws, cassette("token-rejected"), cassette("boards"))
    calls_made(ws, 899)

    with pytest.raises(PinterestBudgetSpentError):
        pinterest.client.boards()

    assert (pinterest.api.calls, pinterest.calls.today()) == (1, 900)


def test_buying_a_token_counts_as_a_call(ws: Workspace) -> None:
    client, seen = oauth_client(ws, Environment.SANDBOX, cassette("token-refreshed"))
    calls_made(ws, 949)

    client.refresh("pinr_fake-old")
    with pytest.raises(PinterestBudgetSpentError, match="950"):
        client.refresh("pinr_fake-old")

    assert seen.calls == 1


def test_two_callers_at_once_share_the_day_s_last_call(ws: Workspace) -> None:
    calls_made(ws, 949)
    together, refused = threading.Barrier(8), []

    def take() -> None:
        calls = DailyCalls(ws, now=Clock(), pause=lambda _seconds: None)
        together.wait()
        try:
            calls.take("write")
        except PinterestBudgetSpentError as exc:
            refused.append(exc)

    callers = [threading.Thread(target=take) for _ in range(8)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join()

    assert len(refused) == 7
    assert DailyCalls(ws, now=Clock()).today() == 950


def test_calls_of_one_kind_are_spaced_to_stay_under_its_limit_a_minute(ws: Workspace) -> None:
    production = Pinterest(ws, cassette("pin-analytics"))
    sandbox = Pinterest(
        ws, cassette("sandbox-pin-created"), environment=Environment.SANDBOX, clock=production.clock
    )

    for _ in range(3):
        production.client.pin_analytics(PIN, START, END)
        sandbox.client.create_pin(NEW_PIN)
    assert production.waits == pytest.approx([1.1, 2.2])
    assert sandbox.waits == pytest.approx([0.7, 1.4])

    production.clock.advance(timedelta(seconds=4))
    # A turn from before the PC's clock was put back is no reason to wait.
    production.client.pin_analytics(PIN, START, END)
    production.clock.advance(-timedelta(hours=1))
    production.client.pin_analytics(PIN, START, END)
    assert len(production.waits) == 2


def test_a_list_that_leads_back_to_a_page_already_read_is_given_up(ws: Workspace) -> None:
    pinterest = Pinterest(ws, cassette("pins-page-1"))  # each answer names the same next page

    with pytest.raises(PinterestError, match="a page the app had read"):
        pinterest.client.pins()

    assert pinterest.api.calls == 2


def test_a_day_without_numbers_is_left_out_and_an_estimate_is_no_pending_day(ws: Workspace) -> None:
    said = ["BEFORE_PIN_CREATED", "BEFORE_PIN_DATA_RETENTION_PERIOD", "ESTIMATE", "PROCESSING"]
    metrics = {"IMPRESSION": 5}
    days = [
        {"date": f"2026-12-{n}", "data_status": status, "metrics": metrics}
        for n, status in enumerate(said, start=26)
    ]
    pinterest = Pinterest(ws, httpx.Response(200, json={"all": {"daily_metrics": days}}))

    found = pinterest.client.pin_analytics(PIN, START, END)

    assert [(day.date.day, day.is_estimate, day.is_pending) for day in found] == [
        (28, True, False),
        (29, False, True),
    ]
