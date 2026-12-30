"""What the OAuth authorization-code flow needs whichever vendor answers: its error, the
``state`` round trip and strict reading of a token answer. Pure: no I/O, no clock."""

from __future__ import annotations

import base64
import secrets as _secrets
from collections.abc import Callable
from typing import Any

STATE_BYTES = 16


class OAuthError(RuntimeError):
    """The vendor refused, or answered with something its client cannot read;
    :attr:`is_grant_failure` says whether re-running `auth` can fix it."""

    def __init__(self, error: str, description: str | None = None) -> None:
        self.error = error
        self.description = description
        super().__init__(f"{error}: {description}" if description else error)

    @property
    def is_grant_failure(self) -> bool:
        return self.error == "invalid_grant"


def new_state(*, entropy: Callable[[int], bytes] = _secrets.token_bytes) -> str:
    return b64url(entropy(STATE_BYTES))


def check_state(*, sent: str, received: str | None) -> None:
    if received != sent:
        raise OAuthError(
            "state_mismatch",
            "the redirect did not carry back the value this flow sent. Nothing was "
            "stored. Run `auth` again, and do not reuse an old browser tab.",
        )


def b64url(raw: bytes) -> str:
    """Unpadded base64url, the alphabet RFC 7636 permits for a verifier."""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def require_str(payload: dict[str, Any], key: str) -> str:
    value = payload[key]
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} was not a non-empty string")
    return value


def optional_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None
