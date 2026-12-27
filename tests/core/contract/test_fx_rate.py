"""Contract layer for the one-off, uncached FX-rate fetch used by `new`'s
pricing-plan wizard -- payload shape and fail-soft behaviour, driven through
real ``httpx`` with a mock transport."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from etsy_listings.core.clients.fx_rate import fetch_usd_to

from tests.support.http import Recorder

FRANKFURTER_PAYLOAD = {"amount": 1.0, "base": "USD", "date": "2026-01-01", "rates": {"NOK": 10.5}}


MOVED = "https://api.frankfurter.dev/moved?from=USD&to=NOK"


def _client(seen: Recorder) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(seen))


def test_the_rate_is_asked_of_the_versioned_dev_host_and_decoded_as_a_decimal() -> None:
    """``api.frankfurter.app/latest`` answers 301 now. Asking for the old URL
    cost a whole pricing plan its prices, so the host is asserted, not just
    the query."""
    seen = Recorder(FRANKFURTER_PAYLOAD)

    rate = fetch_usd_to("NOK", client=_client(seen))

    assert (seen.last.url.host, seen.path) == ("api.frankfurter.dev", "/v1/latest")
    assert dict(seen.params) == {"from": "USD", "to": "NOK"}
    assert rate is not None
    assert (rate.rate, rate.source) == (Decimal("10.5"), "frankfurter.dev")


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(503, json=FRANKFURTER_PAYLOAD),
        httpx.Response(200, text="not json"),
        FRANKFURTER_PAYLOAD | {"rates": {}},
        httpx.ConnectError("connection refused"),
    ],
    ids=["refused", "malformed", "no such currency", "unreachable"],
)
def test_no_rate_is_none_not_an_error(answer: httpx.Response | dict | Exception) -> None:
    assert fetch_usd_to("NOK", client=_client(Recorder(answer))) is None


def test_a_redirect_is_followed_rather_than_read_as_a_failure() -> None:
    """A 3xx is not an error, but ``raise_for_status`` treats it as one -- so
    an unfollowed redirect reached the fail-soft branch and priced every size
    at 0. That is exactly how the .app host broke."""
    seen = Recorder(httpx.Response(301, headers={"location": MOVED}), FRANKFURTER_PAYLOAD)

    rate = fetch_usd_to("NOK", client=_client(seen))

    assert [str(r.url) for r in seen.requests][1:] == [MOVED], "the redirect was not followed"
    assert rate is not None
    assert rate.rate == Decimal("10.5")
