"""`auth`, driven end to end with scripted answers and fake backends.

No terminal, no browser, no socket: prompts are answered by matching on the
question's text, and everything that would leave the process arrives through
:class:`Backends`. What is asserted is what the command leaves on disk -- the
`.env`, the `.gitignore` and the token file that every later command reads --
rather than the order the questions were asked in.

The one ordering that *is* asserted is the `.gitignore`: `auth` may be the
first thing ever written into a directory, and a `.env` that lands before the
ignore rule is a secret inside somebody's repository.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest
import typer

from etsy_listings.cli import prompts
from etsy_listings.cli.auth import Backends, run_auth
from etsy_listings.core.clients.etsy import oauth
from etsy_listings.core.clients.etsy.oauth import OAuthError, TokenResponse
from etsy_listings.core.clients.oauth_callback import Callback
from etsy_listings.core.clients.printify.fakes import FakePrintifyClient
from etsy_listings.core.clients.printify.models import Shop
from etsy_listings.core.config.secrets import (
    ETSY_KEYSTRING_VAR,
    ETSY_SHARED_SECRET_VAR,
    PRINTIFY_TOKEN_VAR,
    EtsyAppKey,
)
from etsy_listings.core.workspace import layout

from tests.support import scripted

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)

ANSWERS = {
    "Printify API token": "printify-token-abc",
    "Etsy keystring": "keystring-123",
    "Etsy shared secret": "shared-secret-456",
    "Sign in to Etsy again": False,
}

TOKEN_RESPONSE = TokenResponse(
    access_token="12345678.access",
    refresh_token="12345678.refresh",
    expires_in=3600,
    scope="listings_r listings_w shops_r",
)


NEWER = replace(TOKEN_RESPONSE, access_token="12345678.newer")


class FakeEtsy:
    """Etsy's two authenticated surfaces, and a record of what reached them: the transport `auth`
    pings with, and the OAuth client it exchanges with. `auth` signs in and never refreshes, so
    there is no ``refresh``."""

    def __init__(self) -> None:
        self.exchange_result: TokenResponse | OAuthError = TOKEN_RESPONSE
        self.redirected: Callback | None = None
        """The redirect to answer with, instead of the one Etsy would send."""
        self.pinged_with: list[str] = []
        self.signed_in_with: list[str] = []
        self.exchanged: list[str] = []
        self.browsed: list[str] = []

    def transport(self, app_key: EtsyAppKey) -> Any:
        def ping() -> int:
            self.pinged_with.append(app_key.header())
            return 4242

        return SimpleNamespace(ping=ping)

    def oauth_client(self, keystring: str) -> Any:
        self.signed_in_with.append(keystring)
        return self

    def exchange(self, *, code: str, verifier: str) -> TokenResponse:
        self.exchanged.append(code)
        assert len(verifier) >= 43
        if isinstance(self.exchange_result, OAuthError):
            raise self.exchange_result
        return self.exchange_result

    def open_browser(self, url: str) -> bool:
        self.browsed.append(url)
        return True

    def consent(self) -> dict[str, str]:
        """What the consent page last opened was asked for."""
        return dict(parse_qsl(urlsplit(self.browsed[-1]).query))

    def redirect(self) -> Callback:
        """The redirect Etsy would send, echoing back the state we sent.

        Taken from the URL that was actually opened rather than fixed, so the
        `state` check is exercised by the happy path instead of being trusted.
        """
        return self.redirected or Callback(code="c0de", state=self.consent()["state"])


class Auth:
    """`auth` for one workspace, with fake backends."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.etsy = FakeEtsy()
        self.printify = FakePrintifyClient([Shop(id=1, title="A store", sales_channel="etsy")])
        self.verified: list[str] = []
        self._monkeypatch = monkeypatch

    def printify_client(self, token: str) -> FakePrintifyClient:
        self.verified.append(token)
        return self.printify

    def run(self, answers: scripted.Answers | None = None, *, check: bool = False) -> list[str]:
        """One run, and what it asked."""
        script = scripted.install(self._monkeypatch, {**ANSWERS, **(answers or {})})
        backends = Backends(
            printify_client=self.printify_client,
            etsy_transport=self.etsy.transport,
            oauth_client=self.etsy.oauth_client,
            wait_for_redirect=self.etsy.redirect,
            open_browser=self.etsy.open_browser,
            now=lambda: T0,
        )
        run_auth(self.root, backends=backends, check=check)
        return script.asked

    @property
    def env(self) -> dict[str, str]:
        path = self.root / layout.ENV_FILE
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    @property
    def tokens(self) -> dict[str, Any] | None:
        path = self.root / layout.AUTH_DIR / layout.ETSY_TOKENS_FILE
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


@pytest.fixture
def auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Auth:
    """A developer machine has some of the credentials exported. These tests
    decide for themselves what already exists."""
    for name in (PRINTIFY_TOKEN_VAR, ETSY_KEYSTRING_VAR, ETSY_SHARED_SECRET_VAR):
        monkeypatch.delenv(name, raising=False)
    return Auth(tmp_path / "workspace", monkeypatch)


# ------------------------------------------------------------- the full run


def test_a_first_run_stores_every_credential_it_was_given(
    auth: Auth, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`auth` runs before `setup`, so it may be the first thing written into a
    directory some repository is already tracking: the `.gitignore` lands
    before any secret. A keystring typo surfaces at the ping, before it is
    stored, rather than as an Etsy error page in the middle of consent."""
    written: list[str] = []
    real_write = Path.write_text
    real_replace = Path.replace

    def spy(self: Path, *args: Any, **kwargs: Any) -> int:
        written.append(self.name)
        return real_write(self, *args, **kwargs)

    def replaced(self: Path, target: Path) -> Path:
        # `.env` is written to a temporary and renamed over (scaffold.write_env_value).
        written.append(Path(target).name)
        return real_replace(self, target)

    monkeypatch.setattr(Path, "write_text", spy)
    monkeypatch.setattr(Path, "replace", replaced)

    auth.run()

    assert auth.env == {
        PRINTIFY_TOKEN_VAR: "printify-token-abc",
        ETSY_KEYSTRING_VAR: "keystring-123",
        ETSY_SHARED_SECRET_VAR: "shared-secret-456",
    }
    assert written.index(".gitignore") < written.index(layout.ENV_FILE)
    ignored = (auth.root / ".gitignore").read_text(encoding="utf-8")
    assert layout.ENV_FILE in ignored
    assert layout.AUTH_DIR in ignored
    assert auth.verified == ["printify-token-abc"]
    assert auth.etsy.pinged_with == ["keystring-123:shared-secret-456"]
    assert "verified -- Etsy application 4242." in capsys.readouterr().out
    asked_for = {
        "client_id": "keystring-123",
        "redirect_uri": oauth.REDIRECT_URI,
        "scope": " ".join(oauth.SCOPES),
        "code_challenge_method": "S256",
    }
    assert asked_for.items() <= auth.etsy.consent().items()
    assert auth.etsy.signed_in_with == ["keystring-123"]
    assert auth.etsy.exchanged == ["c0de"]
    assert auth.tokens is not None
    assert auth.tokens["access_token"] == "12345678.access"
    assert auth.tokens["refresh_token"] == "12345678.refresh"
    assert auth.tokens["user_id"] == 12345678


# ------------------------------------------------------------------ re-runs


def test_a_credential_already_present_is_not_asked_for_again(auth: Auth) -> None:
    """`auth` fills gaps. Re-running it must not turn an existing credential
    into a question whose blank answer would overwrite it. Half an Etsy key pair
    keeps its half."""
    auth.root.mkdir()
    (auth.root / layout.ENV_FILE).write_text(
        f"{PRINTIFY_TOKEN_VAR}=already-here\n{ETSY_KEYSTRING_VAR}=kept-keystring\n",
        encoding="utf-8",
    )

    [question] = auth.run()

    assert "Etsy shared secret" in question
    assert auth.env == {
        PRINTIFY_TOKEN_VAR: "already-here",
        ETSY_KEYSTRING_VAR: "kept-keystring",
        ETSY_SHARED_SECRET_VAR: "shared-secret-456",
    }


def test_an_existing_sign_in_is_left_alone_unless_asked(auth: Auth) -> None:
    """Re-authorising costs a browser, a password and a consent screen. A
    wizard that spends those on every re-run teaches people not to re-run it,
    so an existing consent is kept unless the user asks."""
    auth.run()
    first = auth.tokens
    auth.etsy = FakeEtsy()
    auth.etsy.exchange_result = NEWER

    auth.run()
    assert auth.etsy.browsed == []
    assert auth.tokens == first

    auth.run({"Sign in to Etsy again": True})
    assert len(auth.etsy.browsed) == 1
    assert auth.tokens is not None
    assert auth.tokens["access_token"] == "12345678.newer"


# ---------------------------------------------------------------- refusals


def test_a_rejected_printify_token_is_not_written(auth: Auth) -> None:
    auth.printify = FakePrintifyClient(auth_fails=True)

    with pytest.raises(typer.Exit):
        auth.run()

    assert auth.env == {}


def test_a_redirect_carrying_the_wrong_state_stores_nothing(auth: Auth) -> None:
    """The CSRF case `state` exists to catch: the redirect belongs to a flow
    this process did not start, so nothing about it is trusted."""
    auth.etsy.redirected = Callback(code="c", state="theirs")

    with pytest.raises(OAuthError) as caught:
        auth.run()

    assert caught.value.error == "state_mismatch"
    assert auth.tokens is None
    assert auth.etsy.exchanged == []


def test_a_used_authorization_code_stores_nothing(auth: Auth) -> None:
    auth.etsy.exchange_result = OAuthError("invalid_grant", "code has been used previously")

    with pytest.raises(OAuthError):
        auth.run()

    assert auth.tokens is None


# ------------------------------------------------------------------- --check


def test_check_reports_without_writing_anything(
    auth: Auth, capsys: pytest.CaptureFixture[str]
) -> None:
    """ "Am I still signed in?" should never be a question you have to risk
    changing something to ask."""
    auth.run(check=True)

    captured = capsys.readouterr().out
    assert "none stored" in captured
    assert PRINTIFY_TOKEN_VAR in captured
    assert list(auth.root.iterdir()) == []

    auth.run()
    capsys.readouterr()

    assert auth.run(check=True) == []

    captured = capsys.readouterr().out
    assert "user 12345678" in captured
    assert "90 more days" in captured
    assert "All required credentials present" in captured


# ----------------------------------------------------------------- cancelling

# What is on disk once each question is cancelled. A *credential* is the unit
# that gets stored, not a question. The Etsy app key is two prompts and one step,
# because both halves ride on one header and the ping that proves them cannot say
# which was wrong -- so answering only the keystring stores neither.
KEPT = {
    "Printify API token": set(),
    "Etsy keystring": {PRINTIFY_TOKEN_VAR},
    "Etsy shared secret": {PRINTIFY_TOKEN_VAR},
}


def test_cancelling_any_question_auth_asks_keeps_only_what_came_before_it(auth: Auth) -> None:
    """`setup` writes at the end, so cancelling it must leave *nothing*. `auth`
    writes as it goes, on purpose: its parts are independent, and a working
    Printify token should survive abandoning the Etsy sign-in rather than
    being thrown away with it.

    The questions are derived from a completed run, so one added to the wizard
    and not to ``KEPT`` fails here.
    """
    parent = auth.root
    auth.root = parent / "probe"
    questions = auth.run()
    assert len(questions) == len(KEPT)

    for index, (question, (fragment, kept)) in enumerate(zip(questions, KEPT.items(), strict=True)):
        assert fragment in question
        auth.root = parent / f"cancelled-at-{index}"

        with pytest.raises(prompts.Cancelled):
            auth.run({question: None})

        assert set(auth.env) == kept, f"cancelling {question!r}"
        assert auth.tokens is None
