"""Credential operations, called directly: no Typer, no prompt, no terminal.

Where a credential already is, how one is proved and stored, what a
workspace's credentials add up to, and the non-terminal half of the Etsy
sign-in. Every external effect arrives as an injected client, so these run
without a socket (ADR-0025 through ADR-0027; module-structure plan, PR 10).
The wizards that sequence these behind prompts are tested separately, in
``test_auth.py`` and ``test_setup_command.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application import credentials
from etsy_listings.core.clients.etsy import oauth
from etsy_listings.core.clients.etsy.oauth import TokenResponse
from etsy_listings.core.clients.etsy.tokens import TokenStore
from etsy_listings.core.clients.oauth_callback import Callback
from etsy_listings.core.config.secrets import (
    BACKUP_PASSWORD_VAR,
    ETSY_KEYSTRING_VAR,
    ETSY_SHARED_SECRET_VAR,
    PRINTIFY_TOKEN_VAR,
    EtsyAppKey,
)
from etsy_listings.core.workspace import layout

from tests.support.environment import clear_env

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)

PRE_ORDERS_SCOPES = "listings_r listings_w shops_r shops_w"
"""The live token's grant before custom orders added the transaction scopes."""


def _granted(scope: str) -> TokenResponse:
    return TokenResponse(
        access_token="12345678.access",
        refresh_token="12345678.refresh",
        expires_in=3600,
        scope=scope,
    )


ALL_SCOPES = _granted(" ".join(oauth.SCOPES))


@pytest.fixture(autouse=True)
def _no_credentials_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in (PRINTIFY_TOKEN_VAR, ETSY_KEYSTRING_VAR, ETSY_SHARED_SECRET_VAR):
        monkeypatch.delenv(variable, raising=False)


def _token_store(root: Path) -> TokenStore:
    def refresh(_: str) -> TokenResponse:  # pragma: no cover - never refreshed here
        raise AssertionError("signing in does not refresh")

    return TokenStore(
        root / layout.AUTH_DIR / layout.ETSY_TOKENS_FILE, refresh=refresh, now=lambda: T0
    )


# ---------------------------------------------------------------- precedence


@pytest.mark.parametrize(
    "password", ["correct horse battery", '  ${BACKUP_FIXTURE_PART} # "back\\up"  ']
)
def test_the_backup_password_round_trips_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, password: str
) -> None:
    clear_env(monkeypatch, BACKUP_PASSWORD_VAR)
    monkeypatch.setenv("BACKUP_FIXTURE_PART", "expanded")

    credentials.store(tmp_path, credentials.BACKUP_PASSWORD, (password,))

    assert credentials.stored(tmp_path, BACKUP_PASSWORD_VAR) == password


def test_a_credential_in_the_environment_wins_over_the_workspace_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / layout.ENV_FILE).write_text(f"{PRINTIFY_TOKEN_VAR}=from-file\n", encoding="utf-8")
    assert credentials.stored(tmp_path, PRINTIFY_TOKEN_VAR) == "from-file"

    monkeypatch.setenv(PRINTIFY_TOKEN_VAR, "from-env")

    assert credentials.stored(tmp_path, PRINTIFY_TOKEN_VAR) == "from-env"


# ------------------------------------------------------------------- storage


def test_storing_a_pair_writes_both_halves_beside_what_is_there(tmp_path: Path) -> None:
    (tmp_path / layout.ENV_FILE).write_text("OTHER=kept\n", encoding="utf-8")

    credentials.store(tmp_path, credentials.ETSY_APP_KEY, ("k", "s"))

    env = (tmp_path / layout.ENV_FILE).read_text(encoding="utf-8")
    assert "OTHER=kept" in env
    assert f"{ETSY_KEYSTRING_VAR}=k" in env
    assert f"{ETSY_SHARED_SECRET_VAR}=s" in env


def test_a_blank_required_credential_is_refused_rather_than_stored(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=PRINTIFY_TOKEN_VAR):
        credentials.store(tmp_path, credentials.PRINTIFY, ("  ",))

    assert not (tmp_path / layout.ENV_FILE).exists()


# -------------------------------------------------------------------- status


def test_an_empty_workspace_reports_every_required_credential_missing(tmp_path: Path) -> None:
    status = credentials.credential_status(tmp_path, tokens=_token_store(tmp_path), now=T0)

    assert set(status.missing) == {PRINTIFY_TOKEN_VAR, ETSY_KEYSTRING_VAR, ETSY_SHARED_SECRET_VAR}
    assert not status.sign_in.present
    assert status.env_file == tmp_path / layout.ENV_FILE


def test_status_reads_the_stored_consent_without_refreshing_it(tmp_path: Path) -> None:
    store = _token_store(tmp_path)
    store.record(ALL_SCOPES)

    status = credentials.credential_status(tmp_path, tokens=store, now=T0 + timedelta(days=80))

    assert status.sign_in.user_id == 12345678
    assert status.sign_in.refresh_days == 10
    assert status.sign_in.renewal_due


# ------------------------------------------------------------- Etsy sign-in


class _OAuth:
    def __init__(self, response: TokenResponse) -> None:
        self.response = response
        self.exchanged: list[tuple[str, str]] = []

    def exchange(self, *, code: str, verifier: str) -> TokenResponse:
        self.exchanged.append((code, verifier))
        return self.response


def test_a_token_granted_before_the_transaction_scopes_still_loads_and_signs_requests(
    tmp_path: Path,
) -> None:
    """ADR-0064: the live token kept working when the scopes grew. Nothing
    compares a stored grant against :data:`oauth.SCOPES`; Etsy's 403 on a
    receipt call is what names the missing scope."""
    store = _token_store(tmp_path)
    store.record(_granted(PRE_ORDERS_SCOPES))

    assert store.access_token() == "12345678.access"
    assert credentials.credential_status(tmp_path, tokens=store, now=T0).sign_in.present


@pytest.mark.parametrize(
    ("scope", "complete"),
    [
        (" ".join(oauth.SCOPES), True),
        (" ".join(reversed((*oauth.SCOPES, "email_r"))), True),
        ("listings_r", False),
        (PRE_ORDERS_SCOPES, False),
    ],
    ids=["every scope", "another order", "one scope", "before the transaction scopes"],
)
def test_completing_a_sign_in_persists_the_tokens_and_reports_a_partial_grant(
    tmp_path: Path, *, scope: str, complete: bool
) -> None:
    sign_in = credentials.begin_etsy_sign_in(EtsyAppKey("k", "s"))
    client = _OAuth(_granted(scope))
    store = _token_store(tmp_path)

    signed_in = credentials.complete_etsy_sign_in(
        sign_in, Callback(code="c0de", state=sign_in.state), oauth_client=client, tokens=store
    )

    assert client.exchanged == [("c0de", sign_in.pkce.verifier)]
    assert signed_in.tokens.user_id == 12345678
    assert signed_in.granted_every_scope is complete
    assert store.load() == signed_in.tokens
