"""Pinterest's token file and its rotation (ADR-0027): what is written, and when."""

from __future__ import annotations

import os
import stat
from datetime import timedelta
from pathlib import Path

import pytest

from etsy_listings.core.clients.pinterest import (
    Environment,
    OAuthError,
    PinterestAuthError,
    PinterestError,
    PinterestTokens,
    PinterestTokenStore,
    TokenResponse,
    tokens,
)

from tests.support.gates import STAYS_OUT, Gate, workers
from tests.support.pinterest_api import (
    ACCESS_LIFETIME,
    NOW,
    REFRESH_LIFETIME,
    Clock,
    Grant,
    pair,
    signed_in,
)

NEARLY_SPENT = ACCESS_LIFETIME - timedelta(minutes=4)
"""Inside the five minutes before expiry in which a token is refreshed."""


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / ".auth" / "pinterest-tokens.json"


def test_the_file_records_both_expiries_and_its_environment(path: Path) -> None:
    signed_in(path, Grant())

    stored = PinterestTokens.read(path)

    assert stored is not None
    assert stored.expires_at == NOW + ACCESS_LIFETIME
    assert stored.refresh_expires_at == NOW + REFRESH_LIFETIME
    assert (stored.environment, stored.scope) == (Environment.PRODUCTION, "boards:read,pins:read")
    assert "fake" not in repr(stored)
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name, "pinterest-tokens.lock"]
    assert os.name == "nt" or stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("document", ["{ not json", "[]", '{"access_token": "pina_fake-half"}'])
def test_a_file_that_will_not_decode_reads_as_absent_and_logs_no_token(
    path: Path, document: str, caplog: pytest.LogCaptureFixture
) -> None:
    path.parent.mkdir()
    path.write_text(document, encoding="utf-8")

    assert PinterestTokens.read(path) is None
    assert "pina_" not in caplog.text


def test_a_fresh_token_is_used_as_it_is(path: Path) -> None:
    grant = Grant()

    assert signed_in(path, grant).access_token() == "pina_fake-first"
    assert grant.refreshes == 0


def test_without_a_file_only_asking_for_a_token_fails(path: Path) -> None:
    store = PinterestTokenStore(path, Grant())

    with pytest.raises(PinterestAuthError, match="naturally-inked-workbench pinterest auth"):
        store.access_token()


def test_a_token_near_its_expiry_is_refreshed_and_the_new_pair_kept(path: Path) -> None:
    clock, grant = Clock(), Grant()
    store = signed_in(path, grant, clock)
    clock.advance(NEARLY_SPENT)

    assert store.access_token() == "pina_fake-refresh-1"
    assert store.access_token() == "pina_fake-refresh-1"

    assert grant.refreshes == 1
    stored = PinterestTokens.read(path)
    assert stored is not None
    assert stored.refresh_token == "pinr_fake-refresh-1"
    assert stored.refresh_expires_at == clock.at + REFRESH_LIFETIME


def test_an_unused_sign_in_is_renewed_before_either_token_runs_out(path: Path) -> None:
    clock, grant = Clock(), Grant()
    store = signed_in(path, grant, clock)
    day = timedelta(days=1)

    clock.advance(ACCESS_LIFETIME - 2 * day)
    store.access_token(margin=day)
    assert grant.refreshes == 0
    clock.advance(day)
    store.access_token(margin=day)

    assert grant.refreshes == 1


def test_a_refresh_token_about_to_run_out_is_renewed_though_the_access_token_is_not(
    path: Path,
) -> None:
    grant = Grant()
    store = PinterestTokenStore(path, grant, now=Clock())
    store.record(pair().model_copy(update={"refresh_token_expires_in": 60}))

    assert store.access_token() == "pina_fake-refresh-1"


def test_a_second_store_waits_for_the_first_ones_refresh_and_uses_its_pair(path: Path) -> None:
    clock, held = Clock(), Gate("the first refresh")
    grant = Grant(before=held.hold)
    first = signed_in(path, grant, clock)
    second = PinterestTokenStore(path, grant, now=clock)
    clock.advance(NEARLY_SPENT)

    with workers(held) as start:
        winner = start("first store", first.access_token)
        held.wait_entered()
        waiter = start("second store", second.access_token)
        waiter.thread.join(STAYS_OUT)
        held.release()
        used = {winner.outcome(), waiter.outcome()}

    assert used == {"pina_fake-refresh-1"}
    assert (grant.refreshes, grant.refused) == (1, 0)


def test_a_refresh_held_too_long_is_a_retryable_refusal(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tokens, "ROTATION_WAIT_SECONDS", STAYS_OUT)
    clock, held = Clock(), Gate("the wedged refresh")
    grant = Grant(before=held.hold)
    wedged = signed_in(path, grant, clock)
    clock.advance(NEARLY_SPENT)

    with workers(held) as start:
        start("wedged store", wedged.access_token)
        held.wait_entered()
        with pytest.raises(PinterestError, match="still refreshing"):
            PinterestTokenStore(path, grant, now=clock).access_token()
        held.release()


def test_another_process_having_refreshed_first_is_not_a_dead_sign_in(path: Path) -> None:
    clock = Clock()

    def theirs() -> None:
        PinterestTokenStore(path, Grant(), now=clock).record(pair("theirs"))

    grant = Grant(before=theirs)
    grant.current = pair("theirs").refresh_token
    store = signed_in(path, grant, clock)
    clock.advance(NEARLY_SPENT)

    assert store.access_token() == "pina_fake-theirs"
    assert grant.refused == 1


def test_a_refused_refresh_re_reads_the_file_once_then_asks_for_a_sign_in(path: Path) -> None:
    """The file changes under every attempt, so only the limit of one re-read ends this."""
    clock, attempts = Clock(), 0

    def another_dead_pair() -> None:
        nonlocal attempts
        attempts += 1
        spent = pair(f"dead-{attempts}").model_copy(update={"expires_in": 0})
        PinterestTokenStore(path, Grant(), now=clock).record(spent)

    grant = Grant(before=another_dead_pair)
    grant.current = None
    store = signed_in(path, grant, clock)
    clock.advance(NEARLY_SPENT)

    with pytest.raises(
        PinterestAuthError, match="naturally-inked-workbench pinterest auth"
    ) as refused:
        store.access_token()

    assert attempts == 2
    assert "pinr_" not in str(refused.value)


def test_a_refusal_that_is_not_about_the_grant_is_not_a_dead_sign_in(path: Path) -> None:
    class Refusing(Grant):
        def refresh(self, refresh_token: str) -> TokenResponse:
            raise OAuthError("http_403", "try later")

    clock = Clock()
    store = signed_in(path, Refusing(), clock)
    clock.advance(NEARLY_SPENT)

    with pytest.raises(PinterestError, match="try later"):
        store.access_token()


def test_a_rejected_token_is_replaced_though_it_looks_fresh(path: Path) -> None:
    grant = Grant()
    store = signed_in(path, grant)

    assert store.replace("pina_fake-first") == "pina_fake-refresh-1"
    # Someone still holding the old token gets the pair already bought.
    assert store.replace("pina_fake-first") == "pina_fake-refresh-1"
    assert grant.refreshes == 1


def test_the_sandbox_store_does_not_use_a_production_file(path: Path) -> None:
    signed_in(path, Grant(Environment.PRODUCTION))
    sandbox = Grant(Environment.SANDBOX)

    with pytest.raises(PinterestAuthError, match="sandbox"):
        PinterestTokenStore(path, sandbox).access_token()
    assert sandbox.refreshes == sandbox.refused == 0
