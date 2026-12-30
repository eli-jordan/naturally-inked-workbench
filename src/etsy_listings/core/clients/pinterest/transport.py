"""One authenticated connection to a Pinterest environment, and its token endpoint beside it."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from typing import Any, Final

import httpx

from etsy_listings.core.clients.call_span import call_span
from etsy_listings.core.clients.oauth_grant import OAuthError
from etsy_listings.core.clients.pinterest import oauth
from etsy_listings.core.clients.pinterest.budget import CallKind, DailyCalls
from etsy_listings.core.clients.pinterest.models import (
    PinterestError,
    PinterestRateLimitedError,
    PinterestUnreachableError,
)
from etsy_listings.core.clients.pinterest.oauth import Environment, TokenResponse
from etsy_listings.core.clients.pinterest.tokens import (
    PinterestAuthError,
    PinterestTokenStore,
    utcnow,
)
from etsy_listings.core.clients.retry import TOO_MANY_REQUESTS, retry_after_seconds
from etsy_listings.core.config.secrets import PinterestAppKey

TIMEOUT_SECONDS = 60.0

LONGEST_PAUSE = timedelta(days=2)
"""The longest wait taken from an answer: Pinterest's longest limit is a day's."""

RENEW_BEFORE = timedelta(days=2)
"""How long before it runs out an unused sign-in is renewed, which is looked at once a day."""

UNAUTHORIZED = 401
RESTRICTED_FEATURE = 3
"""The ``code`` of a 401 about the app's access level, which no new token changes."""

_log = logging.getLogger(__name__)


class PinterestTransport:
    def __init__(
        self,
        tokens: PinterestTokenStore,
        calls: DailyCalls,
        *,
        client: httpx.Client | None = None,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._tokens = tokens
        self._calls = calls
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)
        self._now = now

    @property
    def environment(self) -> Environment:
        return self._tokens.environment

    def keep_signed_in(self) -> None:
        self._tokens.access_token(margin=RENEW_BEFORE)

    def request(self, method: str, path: str, *, kind: CallKind, **kwargs: Any) -> Any:
        """The answer's JSON. Refused before it is sent once the day's calls of its ``kind`` are
        spent."""

        def send(token: str) -> httpx.Response:
            return self._send(method, path, token, kind, kwargs)

        with call_span("pinterest", method, path) as call:
            token = self._tokens.access_token()
            response = send(token)
            if _token_rejected(response):
                response = send(self._tokens.replace(token))
            call.attributes["status"] = response.status_code
        if _token_rejected(response):
            raise PinterestAuthError(
                self.environment,
                f"Pinterest refused the {self.environment} sign-in: {_detail(response)}.",
            )
        if response.is_error:
            raise _refusal(response, f"{method} {path}")
        return _json(response)

    def _send(
        self, method: str, path: str, token: str, kind: CallKind, kwargs: dict[str, Any]
    ) -> httpx.Response:
        self._calls.take(kind)
        try:
            response = self._client.request(
                method,
                f"{self.environment.api_base}{path}",
                headers={"Authorization": f"Bearer {token}"},
                **kwargs,
            )
        except httpx.TransportError as exc:
            raise _unreachable(exc) from None
        if response.status_code == TOO_MANY_REQUESTS:
            raise _limited(response, self._now())
        return response


class PinterestOAuthClient:
    """One environment's token endpoint: exchange a code, refresh a pair. The app key is
    resolved when it is used, so a workspace without one can still build this."""

    def __init__(
        self,
        app_key: Callable[[], PinterestAppKey],
        environment: Environment,
        calls: DailyCalls,
        *,
        client: httpx.Client | None = None,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._app_key = app_key
        self._environment = environment
        self._calls = calls
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)
        self._now = now

    @property
    def environment(self) -> Environment:
        return self._environment

    def exchange(self, code: str) -> TokenResponse:
        return self._post(oauth.authorization_code_form(code=code))

    def refresh(self, refresh_token: str) -> TokenResponse:
        return self._post(oauth.refresh_form(refresh_token=refresh_token))

    def _post(self, form: dict[str, str]) -> TokenResponse:
        key = self._app_key()
        self._calls.take("write")
        try:
            response = self._client.post(
                self._environment.token_url, data=form, auth=(key.app_id, key.app_secret)
            )
        except httpx.TransportError as exc:
            raise _unreachable(exc, sent=False) from None
        if response.status_code == TOO_MANY_REQUESTS:
            raise _limited(response, self._now())
        if response.is_server_error:
            raise _no_tokens(f"couldn't answer: {_detail(response)}", response)
        if response.is_error:
            raise OAuthError(_grant_error(response), _detail(response))
        try:
            return TokenResponse.parse(_json(response))
        except (OAuthError, PinterestError) as exc:
            raise _no_tokens(f"sent an answer the app couldn't read: {exc}", response) from None


def _no_tokens(what: str, response: httpx.Response) -> PinterestError:
    """The service failed, which a new sign-in doesn't fix. The call that wanted the tokens never
    left."""
    return PinterestError(
        f"Pinterest's sign-in service {what}", status=response.status_code, sent=False
    )


_GRANT_ERRORS: Final = frozenset(
    {
        "invalid_client",
        "invalid_grant",
        "invalid_request",
        "invalid_scope",
        "unauthorized_client",
        "unsupported_grant_type",
    }
)


def _grant_error(response: httpx.Response) -> str:
    """OAuth's name for the refusal. Pinterest documents only its own ``{code, message}``
    envelope here, so a 400 or 401 without a name counts as a refused grant: the form is fixed,
    which leaves the code, the refresh token or the app key, and signing in again fixes each."""
    named = _envelope(response).get("error")
    if isinstance(named, str) and named in _GRANT_ERRORS:
        return named
    if response.status_code in (HTTPStatus.BAD_REQUEST, UNAUTHORIZED):
        return "invalid_grant"
    return f"http_{response.status_code}"


def _token_rejected(response: httpx.Response) -> bool:
    return (
        response.status_code == UNAUTHORIZED
        and _envelope(response).get("code") != RESTRICTED_FEATURE
    )


def _limited(response: httpx.Response, now: datetime) -> PinterestRateLimitedError:
    """Never slept through here: the caller decides who waits, and other calls go on."""
    return PinterestRateLimitedError(
        "Pinterest is limiting the app's calls",
        status=TOO_MANY_REQUESTS,
        retry_at=_retry_at(response, now),
    )


def _retry_at(response: httpx.Response, now: datetime) -> datetime | None:
    """``Retry-After``, in seconds or as a date; ``None`` when it is missing or unreadable."""
    seconds = retry_after_seconds(response)
    if seconds is None:
        try:
            asked = parsedate_to_datetime(response.headers.get("Retry-After", ""))
        except ValueError:
            return None
        aware = asked if asked.tzinfo is not None else asked.replace(tzinfo=UTC)
        seconds = (aware - now).total_seconds()
    if not math.isfinite(seconds):
        return None
    return now + timedelta(seconds=min(max(seconds, 0.0), LONGEST_PAUSE.total_seconds()))


def _refusal(response: httpx.Response, call: str) -> PinterestError:
    status, code = response.status_code, _code(response)
    detail = _detail(response)
    if status == UNAUTHORIZED:
        _log.warning("Pinterest restricts %s for this app: %s", call, detail)
        message = f"Pinterest's Trial access doesn't allow this ({detail})"
    else:
        message = f"Pinterest refused the request: {detail}"
    return PinterestError(message, status=status, code=code)


_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError)


def _unreachable(exc: httpx.TransportError, *, sent: bool = True) -> PinterestUnreachableError:
    how = "it took too long" if isinstance(exc, httpx.TimeoutException) else "no connection"
    return PinterestUnreachableError(
        f"The app couldn't reach Pinterest: {how}",
        sent=sent and not isinstance(exc, _NEVER_SENT),
    )


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise PinterestError(
            "Pinterest sent an answer the app couldn't read", status=response.status_code
        ) from None


def _envelope(response: httpx.Response) -> dict[str, Any]:
    try:
        body: Any = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _code(response: httpx.Response) -> int | None:
    code = _envelope(response).get("code")
    return code if isinstance(code, int) else None


_KNOWN_CODES: Final = {
    2: "the sign-in isn't valid",
    RESTRICTED_FEATURE: "restricted feature",
    50: "pin not found",
}


def _detail(response: httpx.Response) -> str:
    """The refusal in the app's own words. Pinterest's are kept nowhere: they are saved with a
    pin and shown on the page, and an answer can quote what was sent, a token included."""
    status, code = response.status_code, _code(response)
    known = _KNOWN_CODES.get(code or 0)
    if known is None:
        phrases = {each.value: each.phrase.lower() for each in HTTPStatus}
        known = phrases.get(status, "refused")
    numbered = f"HTTP {status}" if code is None else f"HTTP {status}, code {code}"
    return f"{known} ({numbered})"
