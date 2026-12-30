"""Pinterest's token endpoint, through real ``httpx`` with a mock transport."""

from __future__ import annotations

import base64
import traceback
from datetime import timedelta

import httpx
import pytest

from etsy_listings.core.clients.pinterest import (
    Environment,
    OAuthError,
    PinterestError,
    PinterestRateLimitedError,
)
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest_api import NOW, cassette, oauth_client

MARKER = "pina_fake-secret-in-an-answer"
BASIC = "Basic " + base64.b64encode(b"1662703:fake-app-secret").decode()

HOSTS = [
    (Environment.PRODUCTION, "https://api.pinterest.com/v5/oauth/token"),
    (Environment.SANDBOX, "https://api-sandbox.pinterest.com/v5/oauth/token"),
]


@pytest.mark.parametrize(("environment", "url"), HOSTS)
def test_a_code_is_exchanged_at_its_own_environment(
    ws: Workspace, environment: Environment, url: str
) -> None:
    client, seen = oauth_client(ws, environment, cassette("token-refreshed"))

    parsed = client.exchange("c0de")

    assert [str(request.url) for request in seen.requests] == [url]
    assert seen.headers["authorization"] == BASIC
    assert seen.content_type == "application/x-www-form-urlencoded"
    assert seen.body == {
        "grant_type": "authorization_code",
        "code": "c0de",
        "redirect_uri": "http://localhost:8518/pinterest/callback",
    }
    assert parsed.access_token == "pina_fake-refreshed"


@pytest.mark.parametrize(("environment", "url"), HOSTS)
def test_a_refresh_goes_to_its_own_environment(
    ws: Workspace, environment: Environment, url: str
) -> None:
    client, seen = oauth_client(ws, environment, cassette("token-refreshed"))

    parsed = client.refresh("pinr_fake-old")

    assert [str(request.url) for request in seen.requests] == [url]
    assert seen.headers["authorization"] == BASIC
    assert seen.body == {"grant_type": "refresh_token", "refresh_token": "pinr_fake-old"}
    assert (parsed.expires_in, parsed.refresh_token_expires_in) == (2592000, 5184000)


@pytest.mark.parametrize(
    ("answer", "error", "needs_sign_in"),
    [
        (httpx.Response(400, json={"error": "invalid_grant"}), "invalid_grant", True),
        # Pinterest's own envelope names no OAuth error.
        (httpx.Response(400, json={"code": 1, "message": MARKER}), "invalid_grant", True),
        (cassette("token-rejected"), "the sign-in isn't valid", True),
        (httpx.Response(403, json={"error": MARKER, "error_description": MARKER}), "403", False),
    ],
    ids=["OAuth's envelope", "Pinterest's envelope", "401", "another envelope"],
)
def test_a_refusal_says_whether_signing_in_again_can_fix_it(
    ws: Workspace, answer: httpx.Response, error: str, *, needs_sign_in: bool
) -> None:
    client, _ = oauth_client(ws, Environment.PRODUCTION, answer)

    with pytest.raises(OAuthError, match=error) as caught:
        client.refresh("pinr_fake-old")

    assert caught.value.is_grant_failure is needs_sign_in
    assert MARKER not in str(caught.value)


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (httpx.Response(503, text=f"<html>{MARKER}</html>"), "HTTP 503"),
        (httpx.Response(500, json={"error": "invalid_grant", "message": MARKER}), "HTTP 500"),
        (httpx.Response(200, json={"scope": MARKER}), "access_token: missing"),
        (httpx.Response(200, text=f"<html>{MARKER}</html>"), "couldn't read"),
    ],
    ids=["a proxy's HTML", "a 500", "no token", "no JSON"],
)
def test_a_token_endpoint_that_fails_is_a_pinterest_error(
    ws: Workspace, answer: httpx.Response, said: str
) -> None:
    """So it pauses the app, and the call that wanted the token never left."""
    client, _ = oauth_client(ws, Environment.PRODUCTION, answer)

    with pytest.raises(PinterestError, match=said) as caught:
        client.refresh("pinr_fake-old")

    assert not caught.value.sent
    assert MARKER not in "".join(traceback.format_exception(caught.value))


def test_a_busy_token_endpoint_is_tried_later_not_waited_for(ws: Workspace) -> None:
    busy = httpx.Response(429, headers={"Retry-After": "90"}, json={})
    client, seen = oauth_client(ws, Environment.PRODUCTION, busy)

    with pytest.raises(PinterestRateLimitedError) as caught:
        client.refresh("pinr_fake-old")

    assert (seen.calls, caught.value.retry_at) == (1, NOW + timedelta(seconds=90))


def test_a_dropped_connection_is_a_pinterest_error(ws: Workspace) -> None:
    client, _ = oauth_client(ws, Environment.PRODUCTION, httpx.ConnectError("no route"))

    with pytest.raises(PinterestError, match="reach Pinterest"):
        client.refresh("pinr_fake-old")
