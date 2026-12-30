"""Etsy's OAuth 2.0 authorization-code flow, as pure functions: no I/O, no clock,
no globals.

Etsy requires PKCE on every flow and compares the redirect URI exactly, so
:data:`REDIRECT_URI` is the constant the loopback callback takes its port and
path from."""

from __future__ import annotations

import hashlib
import secrets as _secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

from etsy_listings.core.clients.oauth_grant import (
    OAuthError,
    b64url,
    check_state,
    new_state,
    optional_str,
    require_str,
)

__all__ = [
    "AUTHORIZE_URL",
    "REDIRECT_URI",
    "SCOPES",
    "TOKEN_URL",
    "OAuthError",
    "Pkce",
    "TokenResponse",
    "authorization_code_form",
    "authorize_url",
    "check_state",
    "new_state",
    "refresh_form",
]

AUTHORIZE_URL = "https://www.etsy.com/oauth/connect"

TOKEN_URL = "https://api.etsy.com/v3/public/oauth/token"
"""``api.etsy.com``, not the ``openapi.etsy.com`` the API reference gives as
its base URL. Etsy's own documentation spells the token endpoint this way in
both the authentication guide and the quick-start tutorial, and the OAuth
endpoints are the one path family the reference does not cover."""

REDIRECT_URI = "http://localhost:8517/oauth/callback"
"""Registered verbatim with the Etsy app. `http` on loopback: Etsy's
authentication guide says redirect URIs must be `https://`, while Etsy's own
quick-start tutorial uses `http://localhost:3003/oauth/redirect` throughout.
The tutorial is the one that has been run."""

SCOPES: tuple[str, ...] = (
    "listings_r",
    "listings_w",
    "listings_d",
    "shops_r",
    "shops_w",
    "transactions_r",
    "transactions_w",
    "email_r",
)
"""The smallest set covering listings and custom orders (ADR-0026, amended by
ADR-0064). `shops_w` lets the editor create a shop section inline and the app
create the one processing profile custom listings use; it does not broaden the
tool into managing shipping profiles. `transactions_r` reads receipts and
`transactions_w` posts their tracking. `listings_w` covers image upload and
delete; `listings_d` deletes a custom listing, which has no Printify product
whose deletion would take its Etsy listing with it (ADR-0064). `email_r` reads
the first name on a buyer's account, so a gift's messages greet the buyer and
not the ship-to recipient; the app never reads the email. Changing this
forces every user through the browser again, so it is a decision rather than a
default. A token granted fewer keeps loading: only the call that
needs a missing scope fails."""

VERIFIER_BYTES = 32
"""32 random bytes is 43 base64url characters -- the shortest verifier RFC
7636 allows, and what Etsy's own example generator produces."""


@dataclass(frozen=True)
class Pkce:
    verifier: str
    challenge: str

    @classmethod
    def generate(cls, *, entropy: Callable[[int], bytes] = _secrets.token_bytes) -> Pkce:
        verifier = b64url(entropy(VERIFIER_BYTES))
        challenge = b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        return cls(verifier=verifier, challenge=challenge)


def authorize_url(
    *,
    keystring: str,
    pkce: Pkce,
    state: str,
    redirect_uri: str = REDIRECT_URI,
    scopes: Sequence[str] = SCOPES,
) -> str:
    """The URL to open in the browser, encoded as Etsy's documented example
    is (``%20`` between scopes, the redirect URI unescaped), not as
    ``urlencode``'s defaults would."""
    query = urlencode(
        {
            "response_type": "code",
            "client_id": keystring,
            "redirect_uri": redirect_uri,
            "scope": " ".join(scopes),
            "state": state,
            "code_challenge": pkce.challenge,
            "code_challenge_method": "S256",
        },
        quote_via=quote,
        safe=":/",
    )
    return f"{AUTHORIZE_URL}?{query}"


def authorization_code_form(
    *,
    keystring: str,
    code: str,
    verifier: str,
    redirect_uri: str = REDIRECT_URI,
) -> dict[str, str]:
    return {
        "grant_type": "authorization_code",
        "client_id": keystring,
        "redirect_uri": redirect_uri,
        "code": code,
        "code_verifier": verifier,
    }


def refresh_form(*, keystring: str, refresh_token: str) -> dict[str, str]:
    """A refresh grant carries no `redirect_uri` and no verifier."""
    return {
        "grant_type": "refresh_token",
        "client_id": keystring,
        "refresh_token": refresh_token,
    }


@dataclass(frozen=True)
class TokenResponse:
    access_token: str
    refresh_token: str
    expires_in: int
    scope: str

    @property
    def user_id(self) -> int:
        """The shop owner's user id: Etsy's numeric prefix on its tokens."""
        prefix, _, _ = self.access_token.partition(".")
        try:
            return int(prefix)
        except ValueError as exc:
            raise OAuthError(
                "unexpected_token_format",
                "Etsy's access token did not start with the documented user-id prefix.",
            ) from exc

    @classmethod
    def parse(cls, payload: Any) -> TokenResponse:
        if not isinstance(payload, dict):
            raise OAuthError("unexpected_response", "the token endpoint did not return an object.")
        if "error" in payload:
            raise OAuthError(
                str(payload.get("error")),
                optional_str(payload.get("error_description")),
            )
        try:
            return cls(
                access_token=require_str(payload, "access_token"),
                refresh_token=require_str(payload, "refresh_token"),
                expires_in=int(payload["expires_in"]),
                # A token exchange always reports its scopes; a token-exchange
                # grant (OAuth 1.0 migration) documents no `scope` at all, so
                # its absence is recorded as unknown rather than refused.
                scope=optional_str(payload.get("scope")) or "",
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise OAuthError(
                "unexpected_response",
                f"the token endpoint's answer was missing or malformed: {exc}",
            ) from exc
