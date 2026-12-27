"""Etsy's OAuth flow as strings and payloads -- no socket, no browser."""

from __future__ import annotations

import base64

import pytest

from etsy_listings.core.clients.etsy import oauth

# RFC 7636, appendix B: 32 octets, and the verifier and challenge they make.
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
OCTETS = base64.urlsafe_b64decode(VERIFIER + "=")

TOKENS = oauth.TokenResponse(
    access_token="12345678.access",
    refresh_token="12345678.refresh",
    expires_in=3600,
    scope="listings_r shops_r",
)


def test_pkce_makes_the_rfc_s_verifier_and_challenge_from_fresh_entropy() -> None:
    pkce = oauth.Pkce.generate(entropy={32: OCTETS}.__getitem__)

    assert pkce == oauth.Pkce(verifier=VERIFIER, challenge=CHALLENGE)
    assert oauth.Pkce.generate() != oauth.Pkce.generate()


def test_the_authorize_url_is_the_one_etsys_examples_show() -> None:
    """The redirect is unescaped and exactly as registered with the app, and the scopes, which
    ADR-0026 and ADR-0064 choose, are separated by ``%20``."""
    pkce = oauth.Pkce(verifier=VERIFIER, challenge=CHALLENGE)

    assert oauth.authorize_url(keystring="key123", pkce=pkce, state="st4te") == (
        "https://www.etsy.com/oauth/connect?response_type=code&client_id=key123"
        "&redirect_uri=http://localhost:8517/oauth/callback"
        "&scope=listings_r%20listings_w%20listings_d%20shops_r%20shops_w"
        "%20transactions_r%20transactions_w%20email_r"
        f"&state=st4te&code_challenge={CHALLENGE}&code_challenge_method=S256"
    )


def test_only_the_state_that_was_sent_is_accepted() -> None:
    oauth.check_state(sent="abc", received="abc")
    for received in ("different", None, ""):
        with pytest.raises(oauth.OAuthError, match="state_mismatch"):
            oauth.check_state(sent="abc", received=received)


def test_each_grant_sends_exactly_its_own_fields() -> None:
    """A refresh carries neither redirect nor verifier: sending them is how a working refresh
    starts failing after a callback change."""
    assert oauth.authorization_code_form(keystring="k", code="c0de", verifier="v3rifier") == {
        "grant_type": "authorization_code",
        "client_id": "k",
        "redirect_uri": oauth.REDIRECT_URI,
        "code": "c0de",
        "code_verifier": "v3rifier",
    }
    assert oauth.refresh_form(keystring="k", refresh_token="r3fresh") == {
        "grant_type": "refresh_token",
        "client_id": "k",
        "refresh_token": "r3fresh",
    }


def test_a_token_answer_parses_with_or_without_its_scope() -> None:
    """A token-exchange grant documents no `scope`; absent is not malformed."""
    payload = vars(TOKENS) | {"token_type": "Bearer"}

    assert oauth.TokenResponse.parse(payload) == TOKENS
    assert TOKENS.user_id == 12345678
    del payload["scope"]
    assert oauth.TokenResponse.parse(payload).scope == ""


def test_only_an_invalid_grant_asks_for_a_new_sign_in() -> None:
    used = {"error": "invalid_grant", "error_description": "code has been used previously"}

    with pytest.raises(oauth.OAuthError, match="code has been used previously") as caught:
        oauth.TokenResponse.parse(used)

    assert caught.value.is_grant_failure
    assert not oauth.OAuthError("invalid_request").is_grant_failure


@pytest.mark.parametrize(
    "change",
    [{"refresh_token": None}, {"access_token": ""}, {"expires_in": "soon"}, {"expires_in": None}],
)
def test_a_malformed_answer_is_refused_rather_than_half_read(change: dict[str, object]) -> None:
    with pytest.raises(oauth.OAuthError, match="unexpected_response"):
        oauth.TokenResponse.parse(vars(TOKENS) | change)


def test_an_answer_that_is_no_object_or_names_no_user_is_refused() -> None:
    for answer in ("not an object", {"access_token": "12345678.access"}):
        with pytest.raises(oauth.OAuthError, match="unexpected_response"):
            oauth.TokenResponse.parse(answer)
    unprefixed = oauth.TokenResponse.parse(vars(TOKENS) | {"access_token": "no-prefix-here"})
    with pytest.raises(oauth.OAuthError, match="unexpected_token_format:"):
        _ = unprefixed.user_id
