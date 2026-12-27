"""Contract layer for Etsy's authentication: what goes on the wire, through
real ``httpx`` with a mock transport.

Two surfaces, and the difference between them is the point. Every API request
carries **both** credentials -- `x-api-key: keystring:shared_secret` and a
bearer -- while the token endpoint carries **neither**, authenticating by
`client_id` in a form body. Getting that backwards fails in a way no offline
test would otherwise catch: a token request with an `Authorization` header
still works, right up until the token it is carrying expires.

Payloads are transcribed from Etsy's authentication guide and quick-start
tutorial (docs/history/prd.md 49, 50); the `-m e2e` layer is what re-takes them
against the live API.
"""

from __future__ import annotations

import httpx
import pytest

from etsy_listings.core.clients.etsy import oauth
from etsy_listings.core.clients.etsy.tokens import EtsyAuthError
from etsy_listings.core.clients.etsy.transport import PING_PATH, EtsyApiError

from tests.support.http import Recorder, etsy_oauth_client, etsy_transport

TOKEN_PAYLOAD = {
    "access_token": "12345678.O1zLuwveeKjpIqCQFfmR-PaMMpBmagH6DljRAkK9qt05OtRKiANJOyZ",
    "token_type": "Bearer",
    "expires_in": 3600,
    "refresh_token": "12345678.JNGIJtvLmwfDMhlYoOJl8aLR1BWottyHC6yhNcET-eC7RogSR5e",
    "scope": "listings_r listings_w shops_r",
}


# ------------------------------------------------------------------ the API


def test_a_request_carries_the_colon_joined_app_key_and_the_bearer() -> None:
    seen = Recorder({"application_id": 1234})

    etsy_transport(seen).get("/v3/application/shops/1/sections")

    assert seen.headers["authorization"] == "Bearer 12345678.test-access"
    assert seen.headers["x-api-key"] == "test-keystring:test-secret"


def test_ping_needs_no_bearer_at_all() -> None:
    """The check `auth` makes before a token exists -- so a transport built
    without one must not invent an `Authorization` header."""
    seen = Recorder({"application_id": 1234})

    assert etsy_transport(seen, bearer=None).ping() == 1234
    assert "authorization" not in seen.headers
    assert seen.headers["x-api-key"] == "test-keystring:test-secret"
    assert seen.path == PING_PATH


def test_a_ping_without_an_application_id_is_not_taken_as_success() -> None:
    with pytest.raises(EtsyApiError):
        etsy_transport(Recorder({"ok": True}), bearer=None).ping()


def test_a_rejected_app_key_names_the_two_variables_to_fix() -> None:
    """With no bearer in play, a 401 can only be the key pair, and the message
    says so rather than covering both cases vaguely."""
    seen = Recorder(httpx.Response(401, json={"error": "invalid api key"}))

    with pytest.raises(EtsyAuthError) as caught:
        etsy_transport(seen, bearer=None).ping()

    assert "ETSY_KEYSTRING" in str(caught.value)
    assert "ETSY_SHARED_SECRET" in str(caught.value)


def test_a_rejected_bearer_carries_the_servers_own_text() -> None:
    """A missing scope is a 401, not a 403. The old message pointed at the
    credential ("no longer valid"), which is wrong for a scope error and sends the
    user re-pasting a keystring that was never the problem."""
    seen = Recorder(httpx.Response(401, json={"error": "invalid scope: shops_r required"}))

    with pytest.raises(EtsyAuthError, match="invalid scope: shops_r required"):
        etsy_transport(seen).get("/v3/application/shops/1/shipping-profiles")


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        # Etsy's error shape is a single `error` string -- no code, no field.
        (
            httpx.Response(400, json={"error": "Listing title contains invalid characters"}),
            "Listing title contains invalid characters",
        ),
        # A 502 from a proxy is HTML. Failing while decoding a failure is the worst
        # moment to fail.
        (httpx.Response(502, text="<html>Bad Gateway</html>"), "<html>Bad Gateway</html>"),
    ],
    ids=["Etsy's envelope", "a proxy's HTML"],
)
def test_a_refusal_is_decoded_to_its_one_string(answer: httpx.Response, error: str) -> None:
    with pytest.raises(EtsyApiError) as caught:
        etsy_transport(Recorder(answer)).get("/v3/application/listings/1")

    assert (caught.value.error, caught.value.status_code) == (error, answer.status_code)


# --------------------------------------------------------- the token endpoint


def test_the_code_exchange_posts_a_form_to_the_documented_url_and_returns_the_pair() -> None:
    seen = Recorder(TOKEN_PAYLOAD)

    parsed = etsy_oauth_client(seen).exchange(code="c0de", verifier="v3rifier")

    assert str(seen.last.url) == oauth.TOKEN_URL
    assert seen.content_type == "application/x-www-form-urlencoded"
    sent = {
        "grant_type": "authorization_code",
        "client_id": "test-keystring",
        "redirect_uri": oauth.REDIRECT_URI,
        "code": "c0de",
        "code_verifier": "v3rifier",
    }
    assert sent.items() <= seen.body.items()
    # Neither credential belongs here: the token endpoint authenticates by
    # `client_id` in the body, and sending a stale bearer to it is a failure
    # that only appears once the bearer expires.
    assert seen.headers.get("authorization") is None
    assert seen.headers.get("x-api-key") is None
    assert parsed.access_token == TOKEN_PAYLOAD["access_token"]
    assert parsed.refresh_token == TOKEN_PAYLOAD["refresh_token"]
    assert parsed.user_id == 12345678


def test_a_refresh_posts_the_refresh_grant_and_nothing_else() -> None:
    seen = Recorder(TOKEN_PAYLOAD)

    etsy_oauth_client(seen).refresh("12345678.old-refresh")

    assert seen.calls == 1
    assert seen.body == {
        "grant_type": "refresh_token",
        "client_id": "test-keystring",
        "refresh_token": "12345678.old-refresh",
    }


def test_a_used_code_comes_back_as_a_grant_failure() -> None:
    """Transcribed from the quick-start tutorial's own error example."""
    used = {"error": "invalid_grant", "error_description": "code has been used previously"}

    with pytest.raises(oauth.OAuthError) as caught:
        etsy_oauth_client(Recorder(httpx.Response(400, json=used))).exchange(code="c", verifier="v")

    assert caught.value.is_grant_failure
    assert caught.value.description == "code has been used previously"


def test_an_unreadable_body_is_reported_with_its_status() -> None:
    seen = Recorder(httpx.Response(503, text="upstream connect error"))

    with pytest.raises(oauth.OAuthError) as caught:
        etsy_oauth_client(seen).refresh("r")

    assert caught.value.error == "http_503"
    assert not caught.value.is_grant_failure
