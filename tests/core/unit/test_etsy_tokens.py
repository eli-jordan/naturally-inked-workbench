"""The token file, and the rotation rules that make it worth having.

The clock is injected everywhere, so "the access token expired" and "the
consent is 89 days old" are ordinary assertions rather than waits. The refresh
call is a stub for the same reason: what is under test here is *what gets
written and when*, which is the half that loses a credential when it is wrong.
"""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.clients.etsy import tokens
from etsy_listings.core.clients.etsy.oauth import OAuthError, TokenResponse
from etsy_listings.core.clients.etsy.tokens import (
    REFRESH_TOKEN_LIFETIME,
    EtsyAuthError,
    EtsyRefreshBusyError,
    RefreshFn,
    StoredTokens,
    TokenStore,
)

from tests.support.etsy_grants import RotatingGrant
from tests.support.gates import STAYS_OUT, Gate, workers

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def response(
    *, access: str = "12345678.access", refresh: str = "12345678.refresh"
) -> TokenResponse:
    return TokenResponse(
        access_token=access,
        refresh_token=refresh,
        expires_in=3600,
        scope="listings_r listings_w shops_r",
    )


def stored(*, now: datetime = T0, **overrides: object) -> StoredTokens:
    base = StoredTokens.from_response(response(), now=now)
    return StoredTokens(**{**base.__dict__, **overrides})


DOCUMENT = json.loads(json.dumps(vars(stored()), default=datetime.isoformat))


class Clock:
    """A clock a test moves by hand."""

    def __init__(self, at: datetime = T0) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at

    def advance(self, delta: timedelta) -> None:
        self.at += delta


def _expiring(path: Path, refresh: RefreshFn) -> tuple[TokenStore, Clock]:
    """A store whose access token has just stopped being fresh."""
    clock = Clock()
    store = TokenStore(path, refresh=refresh, now=clock)
    store.record(response())
    clock.advance(timedelta(minutes=58))
    return store, clock


# ------------------------------------------------------------ the document


def test_the_document_records_absolute_instants_a_human_can_read(tmp_path: Path) -> None:
    """`expires_in` seconds are meaningless once the process that received
    them is gone, and this file outlives it."""
    path = tmp_path / ".auth" / "tokens.json"

    TokenStore(path, refresh=_never).save(stored())

    assert StoredTokens.read(path) == stored()
    document = json.loads(path.read_bytes())
    assert document["expires_at"] == (T0 + timedelta(seconds=3600)).isoformat()
    assert document["refresh_expires_at"] == (T0 + REFRESH_TOKEN_LIFETIME).isoformat()
    # The write is atomic -- a temp file plus `os.replace` -- and the temp
    # file is an implementation detail that must not outlive the call.
    assert [p.name for p in path.parent.iterdir()] == ["tokens.json"]
    assert os.name == "nt" or stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "document",
    [
        "{ not json",
        '"not an object"',
        *(
            json.dumps(DOCUMENT | change)
            for change in ({"access_token": None}, {"user_id": "someone"}, {"expires_at": "soon"})
        ),
    ],
)
def test_a_document_that_will_not_decode_reads_as_absent(tmp_path: Path, document: str) -> None:
    """The same answer the lockfile gives, for the same reason: a credential
    file we cannot read is one we cannot prove anything about."""
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps(DOCUMENT), encoding="utf-8")
    assert StoredTokens.read(path) is not None

    path.write_text(document, encoding="utf-8")

    assert StoredTokens.read(path) is None
    assert TokenStore(path, refresh=_never).load() is None


def test_freshness_leaves_a_margin_before_the_real_expiry() -> None:
    tokens = stored()

    assert tokens.is_fresh(T0)
    assert not tokens.is_fresh(T0 + timedelta(minutes=57))


def test_a_token_is_demanded_only_where_one_is_needed(tmp_path: Path) -> None:
    """Building a store must not require credentials -- `plan` builds clients
    it may never call. Asking for a token is what fails."""
    store = TokenStore(tmp_path / "absent.json", refresh=_never)

    with pytest.raises(EtsyAuthError) as caught:
        store.access_token()
    assert "auth" in str(caught.value)


# ---------------------------------------------------------------- rotation


def test_a_fresh_token_is_returned_without_a_refresh(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "t.json", refresh=_never, now=Clock())
    store.record(response())

    assert store.access_token() == "12345678.access"


def test_an_expiring_token_is_refreshed_and_the_new_pair_written(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    grant = RotatingGrant("12345678.refresh")
    store, clock = _expiring(path, grant.refresh)

    assert store.access_token() == "12345678.access-1"
    assert store.access_token() == "12345678.access-1"
    assert (grant.rotations, grant.refused) == (1, 0)
    # Rotation is only useful if it is recorded: the old refresh token is
    # spent, and a run that used the new access token without writing the new
    # refresh token would have no way back.
    on_disk = StoredTokens.read(path)
    assert on_disk is not None
    assert on_disk.refresh_token == "12345678.refresh-1"
    assert on_disk.expires_at == clock.at + timedelta(seconds=3600)
    # Etsy does not document whether a refresh extends the refresh token's
    # life, so this date is a guess -- and `invalid_grant` is what settles it.
    assert on_disk.refresh_expires_at == clock.at + REFRESH_TOKEN_LIFETIME


def test_a_non_grant_failure_is_not_reported_as_a_dead_consent(tmp_path: Path) -> None:
    """A 500 from the token endpoint is not a reason to send someone to a
    browser."""

    def refresh(_: str) -> TokenResponse:
        raise OAuthError("server_error", "try later")

    store, _ = _expiring(tmp_path / "t.json", refresh)

    with pytest.raises(OAuthError):
        store.access_token()


def test_a_rotation_by_another_process_is_read_rather_than_reported(tmp_path: Path) -> None:
    """Two runs at once: the first rotates, the second's refresh token is
    already spent. `invalid_grant` there means "you are holding yesterday's
    token", not "the user must sign in" -- so the file is re-read first."""

    def refresh(_: str) -> TokenResponse:
        # Stand in for the other process: it rotated while we were asking.
        theirs = response(access="12345678.theirs", refresh="12345678.their-refresh")
        TokenStore(tmp_path / "t.json", refresh=_never, now=clock).record(theirs)
        raise OAuthError("invalid_grant", "already used")

    store, clock = _expiring(tmp_path / "t.json", refresh)

    assert store.access_token() == "12345678.theirs"


def test_two_stores_for_one_file_rotate_its_grant_once(tmp_path: Path) -> None:
    """Admin audit I1: the Admin page's connection and lookup requests each
    build a store for the same token file. Holding the first rotation before
    it is saved, the second store must wait and use the new pair rather than
    spend the old refresh token again and report a withdrawn consent."""
    path = tmp_path / "t.json"
    held = Gate("the first rotation")
    grant = RotatingGrant("12345678.refresh", hold=held)
    first, clock = _expiring(path, grant.refresh)
    second = TokenStore(path, refresh=grant.refresh, now=clock)

    with workers(held) as start:
        winner = start("first store", first.access_token)
        held.wait_entered()
        loser = start("second store", second.access_token)
        loser.thread.join(STAYS_OUT)
        held.release()
        tokens_used = {winner.outcome(), loser.outcome()}

    assert tokens_used == {"12345678.access-1"}
    assert (grant.rotations, grant.refused) == (1, 0)
    on_disk = first.load()
    assert on_disk is not None
    assert on_disk.refresh_token == grant.current


def test_a_revoked_grant_asks_every_store_to_sign_in_again(tmp_path: Path) -> None:
    grant = RotatingGrant("12345678.refresh")
    grant.revoke()
    store, clock = _expiring(tmp_path / "t.json", grant.refresh)

    for each in (store, TokenStore(tmp_path / "t.json", refresh=grant.refresh, now=clock)):
        with pytest.raises(EtsyAuthError, match="consent was withdrawn") as refused:
            each.access_token()
        assert "`naturally-inked-workbench auth`" in str(refused.value)

    assert (grant.rotations, grant.refused) == (0, 2)


def test_a_rotation_for_another_token_file_does_not_wait(tmp_path: Path) -> None:
    """Serialised per token file, not process-wide: one workspace's slow
    refresh never holds up another's."""
    held = Gate("the first workspace's rotation")
    slow, _ = _expiring(
        tmp_path / "a" / "t.json", RotatingGrant("12345678.refresh", hold=held).refresh
    )
    other, _ = _expiring(tmp_path / "b" / "t.json", RotatingGrant("12345678.refresh").refresh)

    with workers(held) as start:
        start("first workspace", slow.access_token)
        held.wait_entered()
        assert other.access_token() == "12345678.access-1"
        held.release()


def test_a_rotation_held_past_the_wait_is_a_retryable_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wedged refresh never hangs every other Etsy request: the waiter
    gives up with an error that names no token and asks for no sign-in."""
    monkeypatch.setattr(tokens, "ROTATION_WAIT_SECONDS", STAYS_OUT)
    held = Gate("the wedged rotation")
    grant = RotatingGrant("12345678.refresh", hold=held)
    wedged, clock = _expiring(tmp_path / "t.json", grant.refresh)
    waiter = TokenStore(tmp_path / "t.json", refresh=grant.refresh, now=clock)

    with workers(held) as start:
        start("wedged store", wedged.access_token)
        held.wait_entered()
        with pytest.raises(EtsyRefreshBusyError) as refused:
            waiter.access_token()
        held.release()

    message = str(refused.value)
    assert "still refreshing" in message
    assert "12345678." not in message
    assert "sign in" not in message
    assert grant.rotations == 1


def _never(_: str) -> TokenResponse:
    raise AssertionError("this test should not have refreshed")
