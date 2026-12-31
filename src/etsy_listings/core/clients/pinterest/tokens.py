"""Pinterest's OAuth tokens on disk, one file per environment, and the only code that rotates
them."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from etsy_listings.core.clients.oauth_grant import OAuthError
from etsy_listings.core.clients.pinterest.models import PinterestError
from etsy_listings.core.clients.pinterest.oauth import Environment, TokenResponse
from etsy_listings.core.errors import UserFacingError
from etsy_listings.core.workspace.atomic import read_model, write_bytes_atomic
from etsy_listings.core.workspace.process_lock import LockBusyError, process_lock

REFRESH_MARGIN = timedelta(minutes=5)

ROTATION_WAIT_SECONDS = 300.0
"""How long a call waits for another store's refresh of the same file, in this process or
another; only a wedged refresh takes this long."""


def utcnow() -> datetime:
    return datetime.now(UTC)


class PinterestAuthError(UserFacingError, RuntimeError):
    """There is no usable Pinterest sign-in, and only the seller can make one."""

    def __init__(self, environment: Environment, detail: str) -> None:
        self.environment = environment
        super().__init__(
            f"{detail}\n  Run `naturally-inked-workbench pinterest auth` to sign in to "
            f"Pinterest again."
        )


class Grants(Protocol):
    """One environment's token endpoint."""

    @property
    def environment(self) -> Environment: ...

    def refresh(self, refresh_token: str) -> TokenResponse: ...


class PinterestTokens(BaseModel):
    # An unreadable file is logged, and the log must not quote a token.
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    environment: Environment
    access_token: str = Field(min_length=1, repr=False)
    refresh_token: str = Field(min_length=1, repr=False)
    expires_at: AwareDatetime
    refresh_expires_at: AwareDatetime
    scope: str = ""

    @classmethod
    def read(cls, path: Path) -> Self | None:
        """``None`` for no file, or one that holds no usable tokens."""
        return read_model(path, cls, None, warn="as if not signed in to Pinterest")

    @classmethod
    def bought(cls, response: TokenResponse, environment: Environment, now: datetime) -> Self:
        return cls(
            environment=environment,
            access_token=response.access_token,
            refresh_token=response.refresh_token,
            expires_at=now + timedelta(seconds=response.expires_in),
            refresh_expires_at=now + timedelta(seconds=response.refresh_token_expires_in),
            scope=response.scope,
        )

    def is_fresh(self, now: datetime, margin: timedelta = REFRESH_MARGIN) -> bool:
        return now + margin < min(self.expires_at, self.refresh_expires_at)


@contextmanager
def rotation_lock(path: Path) -> Iterator[None]:
    """Whoever writes or deletes the token file at ``path`` holds this, from before a refresh is
    asked for until its pair is written: a sign-in or a disconnect can't be undone by an older
    refresh."""
    try:
        with process_lock(path.with_suffix(".lock"), wait=ROTATION_WAIT_SECONDS):
            yield
    except LockBusyError:
        raise PinterestError(
            f"Another call is still refreshing the Pinterest sign-in after "
            f"{ROTATION_WAIT_SECONDS:.0f}s. If it keeps happening, restart the app.",
            sent=False,
        ) from None


class PinterestTokenStore:
    """One environment's token file. Its environment is ``grants``'s, so a refresh always goes
    to the token URL the file's tokens came from."""

    def __init__(self, path: Path, grants: Grants, *, now: Callable[[], datetime] = utcnow) -> None:
        self._path = path
        self._grants = grants
        self._now = now

    @property
    def environment(self) -> Environment:
        return self._grants.environment

    def load(self) -> PinterestTokens | None:
        found = PinterestTokens.read(self._path)
        return found if found is not None and found.environment is self.environment else None

    def record(self, response: TokenResponse) -> PinterestTokens:
        with rotation_lock(self._path):
            tokens = PinterestTokens.bought(response, self.environment, self._now())
            document = tokens.model_dump_json(indent=2) + "\n"
            # Its temporary file, and so the token file, is readable by its owner only.
            write_bytes_atomic(self._path, document.encode("utf-8"), durable=True)
            return tokens

    def access_token(self, *, margin: timedelta = REFRESH_MARGIN) -> str:
        """Refreshed first when it, or the refresh token, has ``margin`` left or less."""
        with rotation_lock(self._path):
            stored = self._signed_in()
            if stored.is_fresh(self._now(), margin):
                return stored.access_token
            return self._rotate_locked(stored).access_token

    def replace(self, rejected: str) -> str:
        """An access token other than ``rejected``, which Pinterest answered with a 401."""
        with rotation_lock(self._path):
            stored = self._signed_in()
            if stored.access_token != rejected and stored.is_fresh(self._now()):
                return stored.access_token
            return self._rotate_locked(stored).access_token

    def _signed_in(self) -> PinterestTokens:
        stored = self.load()
        if stored is None:
            raise PinterestAuthError(
                self.environment, f"There is no Pinterest {self.environment} sign-in."
            )
        return stored

    def _rotate_locked(self, stored: PinterestTokens, *, reread: bool = True) -> PinterestTokens:
        try:
            response = self._grants.refresh(stored.refresh_token)
        except OAuthError as exc:
            if not exc.is_grant_failure:
                raise PinterestError(
                    f"Pinterest didn't refresh the sign-in: {exc}", sent=False
                ) from exc
            current = self.load() if reread else None
            if current is None or current.refresh_token == stored.refresh_token:
                raise PinterestAuthError(
                    self.environment, f"Pinterest refused the {self.environment} sign-in ({exc})."
                ) from exc
            if current.is_fresh(self._now()):
                return current
            return self._rotate_locked(current, reread=False)
        # Written before anyone can use it: Pinterest has already spent the old one (ADR-0027).
        return self.record(response)
