"""Pinterest's OAuth 2.0 authorization-code flow, as pure functions: no I/O, no clock."""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Any, Self
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from etsy_listings.core.clients.oauth_grant import OAuthError, check_state, new_state

__all__ = [
    "AUTHORIZE_URL",
    "REDIRECT_URI",
    "SCOPES",
    "Environment",
    "TokenResponse",
    "authorization_code_form",
    "authorize_url",
    "check_state",
    "new_state",
    "refresh_form",
]

AUTHORIZE_URL = "https://www.pinterest.com/oauth/"
"""One consent page for both environments: which one a sign-in is for is decided by the token
URL its code is exchanged at."""

REDIRECT_URI = "http://localhost:8518/pinterest/callback"
"""Registered verbatim with the Pinterest app."""

SCOPES: tuple[str, ...] = (
    "boards:read",
    "boards:write",
    "pins:read",
    "pins:write",
    "user_accounts:read",
)


class Environment(StrEnum):
    """Pinterest's two APIs. Neither takes the other's tokens."""

    PRODUCTION = "production"
    SANDBOX = "sandbox"

    @property
    def api_base(self) -> str:
        host = "api" if self is Environment.PRODUCTION else "api-sandbox"
        return f"https://{host}.pinterest.com/v5"

    @property
    def token_url(self) -> str:
        return f"{self.api_base}/oauth/token"


def authorize_url(*, app_id: str, state: str, scopes: Sequence[str] = SCOPES) -> str:
    query = {
        "client_id": app_id,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": ",".join(scopes),
        "state": state,
    }
    return f"{AUTHORIZE_URL}?{urlencode(query, safe=':/,')}"


def authorization_code_form(*, code: str) -> dict[str, str]:
    return {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI}


def refresh_form(*, refresh_token: str) -> dict[str, str]:
    return {"grant_type": "refresh_token", "refresh_token": refresh_token}


class TokenResponse(BaseModel):
    # A validation error must not quote a token.
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    access_token: str = Field(min_length=1, repr=False)
    refresh_token: str = Field(min_length=1, repr=False)
    expires_in: int
    refresh_token_expires_in: int
    scope: str = ""

    @classmethod
    def parse(cls, payload: Any) -> Self:
        try:
            return cls.model_validate(payload)
        except ValidationError as exc:
            raise OAuthError(
                "unexpected_response",
                f"Pinterest's token answer was missing something or malformed: {exc}",
            ) from None
