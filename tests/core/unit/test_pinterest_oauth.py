"""Pinterest's OAuth flow as strings and payloads -- no socket, no browser."""

from __future__ import annotations

import pytest

from etsy_listings.core.clients.pinterest import Environment, OAuthError, TokenResponse, oauth

ANSWER = {
    "access_token": "pina_fake-access",
    "refresh_token": "pinr_fake-refresh",
    "token_type": "bearer",
    "expires_in": 2592000,
    "refresh_token_expires_in": 5184000,
    "scope": "boards:read,pins:read",
}


def test_the_authorize_url_is_the_one_the_probe_signed_in_with() -> None:
    """The redirect is unescaped and exactly as registered with the app, and the five scopes
    (D1) are comma-joined."""
    assert oauth.authorize_url(app_id="1662703", state="st4te") == (
        "https://www.pinterest.com/oauth/?client_id=1662703"
        "&redirect_uri=http://localhost:8518/pinterest/callback&response_type=code"
        "&scope=boards:read,boards:write,pins:read,pins:write,user_accounts:read&state=st4te"
    )


def test_each_grant_sends_exactly_its_own_fields() -> None:
    assert oauth.authorization_code_form(code="c0de") == {
        "grant_type": "authorization_code",
        "code": "c0de",
        "redirect_uri": "http://localhost:8518/pinterest/callback",
    }
    assert oauth.refresh_form(refresh_token="pinr_old") == {
        "grant_type": "refresh_token",
        "refresh_token": "pinr_old",
    }


def test_each_environment_has_its_own_hosts() -> None:
    assert Environment.PRODUCTION.api_base == "https://api.pinterest.com/v5"
    assert Environment.PRODUCTION.token_url == "https://api.pinterest.com/v5/oauth/token"
    assert Environment.SANDBOX.api_base == "https://api-sandbox.pinterest.com/v5"
    assert Environment.SANDBOX.token_url == "https://api-sandbox.pinterest.com/v5/oauth/token"


def test_a_token_answer_carries_both_lifetimes() -> None:
    parsed = TokenResponse.parse(ANSWER)

    assert (parsed.access_token, parsed.refresh_token) == ("pina_fake-access", "pinr_fake-refresh")
    assert (parsed.expires_in, parsed.refresh_token_expires_in) == (2592000, 5184000)
    assert parsed.scope == "boards:read,pins:read"


@pytest.mark.parametrize(
    "payload",
    [
        [],
        ANSWER | {"access_token": ""},
        ANSWER | {"expires_in": "soon"},
        {key: value for key, value in ANSWER.items() if key != "refresh_token_expires_in"},
    ],
    ids=["not an object", "empty token", "a word for a lifetime", "no refresh lifetime"],
)
def test_an_answer_missing_something_is_refused_without_showing_a_token(payload: object) -> None:
    with pytest.raises(OAuthError, match="unexpected_response") as caught:
        TokenResponse.parse(payload)

    assert "pina_" not in str(caught.value)
    assert "pinr_" not in str(caught.value)


def test_a_token_answer_never_shows_its_tokens_when_printed() -> None:
    assert "fake" not in repr(TokenResponse.parse(ANSWER))
