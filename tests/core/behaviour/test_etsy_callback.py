"""The loopback server that catches Etsy's redirect, driven over a real socket.

Behaviour rather than unit, because the thing worth testing is not a function
-- it is that a browser hitting this address gets a page and the flow gets a
code. So the requests here are real HTTP over loopback, on a port the test
picks; only the port differs from what `auth` runs.
"""

from __future__ import annotations

import socket
import threading
from typing import Any

import httpx
import pytest

from etsy_listings.core.clients.etsy.oauth import OAuthError
from etsy_listings.core.clients.oauth_callback import CallbackError, wait_for_redirect


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Waiting:
    """`wait_for_redirect` running in a thread, with whatever it produced."""

    def __init__(self, uri: str, timeout: float = 10.0) -> None:
        self.uri = uri
        self.result: Any = None
        self.error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, args=(timeout,), daemon=True)
        self._thread.start()

    def _run(self, timeout: float) -> None:
        try:
            self.result = wait_for_redirect(redirect_uri=self.uri, timeout=timeout)
        except BaseException as exc:  # noqa: BLE001 -- the helper thread hands the redirect error back to the test
            self.error = exc

    def get(self, query: str, path: str = "/oauth/callback") -> httpx.Response:
        """Request the callback, retrying while the server is still binding."""
        url = f"{self.uri.removesuffix('/oauth/callback')}{path}?{query}"
        for _ in range(50):
            try:
                return httpx.get(url, timeout=5.0)
            except httpx.ConnectError:
                self._thread.join(0.05)
        raise AssertionError(f"nothing ever listened on {self.uri}")

    def finish(self) -> None:
        self._thread.join(timeout=10.0)
        assert not self._thread.is_alive(), "the callback server did not stop"


@pytest.fixture
def uri() -> str:
    return f"http://localhost:{_free_port()}/oauth/callback"


def test_a_redirect_hands_back_the_code_and_tells_the_browser_it_can_close(uri: str) -> None:
    """The page is the last thing the user sees of this flow, and the only place the
    handover back to the terminal is explained."""
    waiting = Waiting(uri)

    response = waiting.get("code=abc123&state=xyz")
    waiting.finish()

    assert (waiting.result.code, waiting.result.state) == ("abc123", "xyz")
    assert response.status_code == 200
    assert "close this tab" in response.text
    assert response.headers["content-type"].startswith("text/html")


def test_a_favicon_request_does_not_consume_the_wait(uri: str) -> None:
    """A browser asks for `/favicon.ico` unprompted. Serving exactly one
    request meant that ask could be the one served, leaving the flow waiting
    for a redirect that had already happened."""
    waiting = Waiting(uri)

    assert waiting.get("", path="/favicon.ico").status_code == 404
    waiting.get("code=after-the-noise&state=xyz")
    waiting.finish()

    assert waiting.result.code == "after-the-noise"


@pytest.mark.parametrize(
    ("query", "named"),
    [
        ("error=access_denied&error_description=MARKER", "access_denied"),
        ("error=server_error&error_description=MARKER", "server_error"),
        ("error=MARKER%1B%5B2J&error_description=MARKER", "sign_in_refused"),
    ],
)
def test_a_refusal_is_told_in_the_apps_own_words(uri: str, query: str, named: str) -> None:
    waiting = Waiting(uri)

    response = waiting.get(query)
    waiting.finish()

    assert response.status_code == 400
    assert isinstance(waiting.error, OAuthError)
    assert waiting.error.error == named
    assert "MARKER" not in str(waiting.error) + response.text
    assert "Nothing was stored" in str(waiting.error)


def test_nobody_coming_back_is_reported_rather_than_waited_on_forever(uri: str) -> None:
    waiting = Waiting(uri, timeout=0.2)
    waiting.finish()

    assert isinstance(waiting.error, CallbackError)
    assert "no redirect arrived" in str(waiting.error)


def test_a_port_already_in_use_says_so_and_says_why_it_cannot_move() -> None:
    """The port is registered with the Etsy app, so picking another one would
    produce a redirect Etsy refuses to send."""
    port = _free_port()
    with socket.socket() as held:
        # Deliberately *without* SO_REUSEADDR: on Windows that flag lets a
        # second socket bind an address this one is listening on, which is the
        # hijack `_LoopbackServer` turns off. Setting it here would test the
        # flag rather than the server.
        held.bind(("127.0.0.1", port))
        held.listen(1)

        with pytest.raises(CallbackError) as caught:
            wait_for_redirect(redirect_uri=f"http://localhost:{port}/oauth/callback", timeout=0.2)

    assert "already in use" in str(caught.value)
    assert "registered" in str(caught.value)
