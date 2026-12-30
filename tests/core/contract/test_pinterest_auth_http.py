"""Pinterest's token endpoint, through real ``httpx`` with a mock transport."""

from __future__ import annotations

import base64

import httpx
import pytest

from etsy_listings.core.clients.pinterest import Environment, OAuthError, PinterestError

from tests.support.pinterest_api import cassette, oauth_client

BASIC = "Basic " + base64.b64encode(b"1662703:fake-app-secret").decode()

HOSTS = [
    (Environment.PRODUCTION, "https://api.pinterest.com/v5/oauth/token"),
    (Environment.SANDBOX, "https://api-sandbox.pinterest.com/v5/oauth/token"),
]


@pytest.mark.parametrize(("environment", "url"), HOSTS)
def test_a_code_is_exchanged_at_its_own_environment(environment: Environment, url: str) -> None:
    client, seen = oauth_client(environment, cassette("token-refreshed"))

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
def test_a_refresh_goes_to_its_own_environment(environment: Environment, url: str) -> None:
    client, seen = oauth_client(environment, cassette("token-refreshed"))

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
        (httpx.Response(400, json={"code": 1, "message": "Bad token"}), "Bad token", True),
        (cassette("token-rejected"), "Authentication failed", True),
        (httpx.Response(503, text="<html>down</html>"), "http_503", False),
    ],
    ids=["OAuth's envelope", "Pinterest's envelope", "401", "a proxy's HTML"],
)
def test_a_refusal_says_whether_signing_in_again_can_fix_it(
    answer: httpx.Response, error: str, *, needs_sign_in: bool
) -> None:
    client, _ = oauth_client(Environment.PRODUCTION, answer)

    with pytest.raises(OAuthError, match=error) as caught:
        client.refresh("pinr_fake-old")

    assert caught.value.is_grant_failure is needs_sign_in


def test_a_dropped_connection_is_a_pinterest_error() -> None:
    client, _ = oauth_client(Environment.PRODUCTION, httpx.ConnectError("no route"))

    with pytest.raises(PinterestError, match="reach Pinterest"):
        client.refresh("pinr_fake-old")
