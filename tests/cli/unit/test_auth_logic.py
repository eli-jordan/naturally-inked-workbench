"""What `auth` reports, with no terminal and no network.

The status itself is core's (`core/application/credentials.py`); the line
saying it is the CLI's (`cli/auth.py`), and both are checked here.

All of it is about credentials that already exist: which are missing, how much
life the Etsy consent has left, and whether that is worth saying out loud.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.cli import auth
from etsy_listings.core.application import credentials as logic
from etsy_listings.core.clients.etsy.oauth import TokenResponse
from etsy_listings.core.clients.etsy.tokens import StoredTokens
from etsy_listings.core.config.secrets import (
    ETSY_KEYSTRING_VAR,
    ETSY_SHARED_SECRET_VAR,
    PRINTIFY_TOKEN_VAR,
    Secrets,
)

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)

TOKENS = StoredTokens.from_response(
    TokenResponse(
        access_token="12345678.access",
        refresh_token="12345678.refresh",
        expires_in=3600,
        scope="listings_r listings_w shops_r",
    ),
    now=T0,
)


# Only the refresh token's death costs a browser trip, so only that one is
# worth a user's attention; an expired access token refreshes on the next use.
WARNING = (
    "Etsy consent expires in {} days. Run `naturally-inked-workbench auth` before then to renew it "
    "without interrupting a run."
)
SIGNED_IN = "Etsy sign-in: user 12345678, access token {}, consent good for {} more days"
EXPIRED = "expired (refreshed on next use)"


@pytest.mark.parametrize(
    ("tokens", "elapsed", "line", "warning"),
    [
        (None, timedelta(), "Etsy sign-in: none stored", None),
        (TOKENS, timedelta(), SIGNED_IN.format("valid", 90), None),
        (TOKENS, timedelta(hours=2), SIGNED_IN.format(EXPIRED, 89), None),
        (TOKENS, timedelta(days=79, hours=1), SIGNED_IN.format(EXPIRED, 10), WARNING.format(10)),
        (TOKENS, timedelta(days=97), SIGNED_IN.format(EXPIRED, 0), WARNING.format(0)),
    ],
    ids=["not signed in", "fresh", "access expired", "last fortnight", "consent expired"],
)
def test_the_stored_consent_is_reported_with_the_whole_days_it_has_left(
    tokens: StoredTokens | None, elapsed: timedelta, line: str, warning: str | None
) -> None:
    summary = logic.summarise(tokens, now=T0 + elapsed)

    assert auth.summary_line(summary) == line
    assert auth.renewal_warning(summary) == warning


@pytest.mark.parametrize(
    ("stored", "missing"),
    [
        ({}, {PRINTIFY_TOKEN_VAR, ETSY_KEYSTRING_VAR, ETSY_SHARED_SECRET_VAR}),
        # Both halves go into one header, so one of them is worth nothing.
        ({"etsy_keystring": "k"}, {PRINTIFY_TOKEN_VAR, ETSY_SHARED_SECRET_VAR}),
        (
            {"printify_api_token": "p", "etsy_keystring": "k", "etsy_shared_secret": "s"},
            set(),
        ),
    ],
)
def test_each_required_credential_not_stored_is_missing(
    tmp_path: Path, stored: dict[str, str], missing: set[str]
) -> None:
    secrets = Secrets(env_file=tmp_path / ".env", **stored)

    assert set(logic.missing_credentials(secrets)) == missing
