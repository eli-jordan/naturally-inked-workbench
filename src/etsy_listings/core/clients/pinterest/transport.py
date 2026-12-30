"""One authenticated connection to a Pinterest environment, and its token endpoint beside it."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from etsy_listings.core.clients.call_span import call_span
from etsy_listings.core.clients.oauth_grant import OAuthError
from etsy_listings.core.clients.pinterest import oauth
from etsy_listings.core.clients.pinterest.budget import DailyCalls
from etsy_listings.core.clients.pinterest.models import (
    PinterestError,
    PinterestRateLimitedError,
    PinterestUnreachableError,
)
from etsy_listings.core.clients.pinterest.oauth import Environment, TokenResponse
from etsy_listings.core.clients.pinterest.tokens import PinterestAuthError, PinterestTokenStore
from etsy_listings.core.clients.retry import TOO_MANY_REQUESTS, retry_after_seconds, with_retries
from etsy_listings.core.config.secrets import PinterestAppKey

TIMEOUT_SECONDS = 60.0

TRIES = 5
FIRST_BACKOFF_SECONDS = 2.0

LONGEST_WAIT_SECONDS = 120.0
"""Pinterest's short limits are per minute. A longer ``Retry-After`` means the day's limit, which
no job should sleep through."""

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
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._tokens = tokens
        self._calls = calls
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)
        self._sleep = sleep

    @property
    def environment(self) -> Environment:
        return self._tokens.environment

    def request(
        self, method: str, path: str, *, daily_limit: int | None = None, **kwargs: Any
    ) -> Any:
        """The answer's JSON. Refused before it is sent once the day has had ``daily_limit``
        calls."""

        def send(token: str) -> httpx.Response:
            return self._send(method, path, token, daily_limit, kwargs)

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
        self, method: str, path: str, token: str, daily_limit: int | None, kwargs: dict[str, Any]
    ) -> httpx.Response:
        for attempt in range(1, TRIES + 1):
            self._calls.spend(limit=daily_limit)
            try:
                response = self._client.request(
                    method,
                    f"{self.environment.api_base}{path}",
                    headers={"Authorization": f"Bearer {token}"},
                    **kwargs,
                )
            except httpx.TransportError as exc:
                raise _unreachable(exc) from exc
            if response.status_code != TOO_MANY_REQUESTS:
                return response
            asked = retry_after_seconds(response)
            wait = FIRST_BACKOFF_SECONDS * 2 ** (attempt - 1) if asked is None else asked
            if attempt == TRIES or wait > LONGEST_WAIT_SECONDS:
                break
            self._sleep(wait)
        raise PinterestRateLimitedError(
            f"Pinterest is limiting the app's calls: {_detail(response)}", status=TOO_MANY_REQUESTS
        )


class PinterestOAuthClient:
    """One environment's token endpoint: exchange a code, refresh a pair. The app key is
    resolved when it is used, so a workspace without one can still build this."""

    def __init__(
        self,
        app_key: Callable[[], PinterestAppKey],
        environment: Environment,
        *,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._app_key = app_key
        self._environment = environment
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)
        self._sleep = sleep

    @property
    def environment(self) -> Environment:
        return self._environment

    def exchange(self, code: str) -> TokenResponse:
        return self._post(oauth.authorization_code_form(code=code))

    def refresh(self, refresh_token: str) -> TokenResponse:
        return self._post(oauth.refresh_form(refresh_token=refresh_token))

    def _post(self, form: dict[str, str]) -> TokenResponse:
        key = self._app_key()

        def send() -> httpx.Response:
            return self._client.post(
                self._environment.token_url, data=form, auth=(key.app_id, key.app_secret)
            )

        try:
            response = with_retries(send, "POST", sleep=self._sleep)
        except httpx.TransportError as exc:
            raise _unreachable(exc, sent=False) from exc
        if response.is_error:
            raise OAuthError(_grant_error(response), _detail(response))
        return TokenResponse.parse(_json(response))


def _grant_error(response: httpx.Response) -> str:
    """OAuth's name for the refusal. Pinterest documents only its own ``{code, message}``
    envelope here, so a 400 or 401 without a name counts as a refused grant: the form is fixed,
    which leaves the code, the refresh token or the app key, and signing in again fixes each."""
    named = _envelope(response).get("error")
    if isinstance(named, str):
        return named
    if response.status_code in (400, UNAUTHORIZED):
        return "invalid_grant"
    return f"http_{response.status_code}"


def _token_rejected(response: httpx.Response) -> bool:
    return (
        response.status_code == UNAUTHORIZED
        and _envelope(response).get("code") != RESTRICTED_FEATURE
    )


def _refusal(response: httpx.Response, call: str) -> PinterestError:
    status, code = response.status_code, _envelope(response).get("code")
    detail = _detail(response)
    if status == UNAUTHORIZED:
        _log.warning("Pinterest restricts %s for this app: %s", call, detail)
        message = f"Pinterest's Trial access doesn't allow this ({detail})"
    else:
        message = f"Pinterest refused the request with {status}: {detail}"
    return PinterestError(message, status=status, code=code if isinstance(code, int) else None)


_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError)


def _unreachable(exc: httpx.TransportError, *, sent: bool = True) -> PinterestUnreachableError:
    return PinterestUnreachableError(
        f"The app couldn't reach Pinterest: {exc}",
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


def _detail(response: httpx.Response) -> str:
    body = _envelope(response)
    message = body.get("message") or body.get("error_description") or body.get("error")
    return str(message or response.text.strip() or "no reason given")
