"""Contract layer for the shop-scoped Printify client: payload shape, auth,
and error decoding, through real ``httpx`` with a mock transport.

Distinct from ``test_catalog_http.py`` because the *protocols* are distinct:
``CatalogClient`` is read-only and shop-agnostic, ``PrintifyClient`` is
shop-scoped and writes. They share a transport, not a surface. The transcripts
below are the ones the ``-m e2e`` layer re-takes against the live API.

Every payload here is transcribed from a real response recorded on
2026-09-08 -- see docs/research/api-findings.md. A contract fixture that is not a
transcript is worse than no contract test.
"""

from __future__ import annotations

import httpx
import pytest

from etsy_listings.core.clients.printify import PrintifyApiError, PrintifyAuthError, PrintifyClient
from etsy_listings.core.clients.retry import DEFAULT_POLICY

from tests.support.http import Recorder, always, transport

SHOPS_PAYLOAD = [
    {"id": 28819281, "title": "My new store", "sales_channel": "disconnected"},
]
"""What `GET /v1/shops.json` returns, verbatim: three fields and nothing
else -- no currency, no settings (docs/research/api-findings.md)."""

ERROR_PAYLOAD = {
    "status": "error",
    "code": 8251,
    "message": "Validation failed.",
    "errors": {
        "reason": (
            "Variants do not match selected blueprint and print provider. Please make "
            "sure that all product variants are present in the "
            "`print_areas.*.variant_ids` field"
        ),
        "code": 8251,
    },
}
"""Every failure this API produces has this shape. `errors.reason` is a human
sentence naming the field, and is the only part worth showing a user."""


def _client(handler) -> PrintifyClient:
    return PrintifyClient(transport(handler))


def test_shops_are_read_from_the_documented_path_with_the_bearer_token() -> None:
    seen = Recorder([{**SHOPS_PAYLOAD[0], "some_new_field": "surprise"}])

    shops = _client(seen).shops()

    assert seen.sent == [("GET", "/v1/shops.json")]
    assert seen.headers["Authorization"] == "Bearer test-token"
    assert [(s.id, s.title, s.sales_channel) for s in shops] == [
        (28819281, "My new store", "disconnected")
    ], "a field Printify adds later is ignored, not fatal"


def test_a_shop_without_a_sales_channel_key_is_not_fatal() -> None:
    """Printify omits keys rather than nulling them (`external` on a product
    is absent, not null), so nothing may assume a field is present."""
    assert _client(Recorder([{"id": 1, "title": "s"}])).shops()[0].sales_channel is None


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_credentials_become_an_actionable_error_and_are_not_retried(status: int) -> None:
    """Named separately from any other failure because the fix is a specific
    human action. A retry just delays the message that says what to fix: the
    token, where it goes and the scope each half of the client needs."""
    seen = Recorder(httpx.Response(status, json={"message": "Unauthenticated."}))

    with pytest.raises(PrintifyAuthError) as refused:
        _client(seen).shops()

    for words in ("PRINTIFY_API_TOKEN", "printify.com", "catalog.read"):
        assert words in str(refused.value)
    assert seen.calls == 1


@pytest.mark.parametrize(
    ("answer", "code", "words"),
    [
        # `errors.reason` is the only part that says what to fix, so it is what the user sees.
        (httpx.Response(400, json=ERROR_PAYLOAD), 8251, ERROR_PAYLOAD["errors"]["reason"]),
        # Not every refusal carries one: the message is then the sentence that says it.
        (
            httpx.Response(400, json={"code": 8254, "message": "Shop is not connected"}),
            8254,
            "Shop is not connected",
        ),
        # Anything else is better shown than swallowed: it is the only evidence there is.
        (httpx.Response(400, json={"unexpected": "shape"}), None, "unexpected"),
        (httpx.Response(400, json=["nope"]), None, "nope"),
        # A 502 from a proxy is not JSON at all.
        (httpx.Response(502, text="<html>Bad Gateway</html>"), None, "Bad Gateway"),
        (httpx.Response(500, text=""), None, "no response body"),
    ],
    ids=["a reason", "a message", "another object", "a list", "HTML", "nothing"],
)
def test_a_refusal_shows_the_best_sentence_it_carries(
    answer: httpx.Response, code: int | None, words: str
) -> None:
    with pytest.raises(PrintifyApiError) as refused:
        _client(Recorder(answer)).shops()

    assert refused.value.code == code
    assert words in str(refused.value)
    assert str(answer.status_code) in str(refused.value)


def test_the_token_is_resolved_lazily() -> None:
    """`plan` builds clients it may never call, and a workspace with no `.env`
    must not fail at construction -- the same rule the catalog client follows."""
    calls: list[str] = []

    def token() -> str:
        calls.append("resolved")
        return "late-token"

    client = PrintifyClient(transport(always(httpx.Response(200, json=SHOPS_PAYLOAD)), token=token))
    assert calls == []

    client.shops()
    assert calls == ["resolved"]


# ------------------------------------------------------------------- retries

# ADR-0009. The policy itself is unit-tested in tests/core/unit/test_retry.py; what
# these pin is that the client actually goes through it, and that the caller
# still sees a real decoded error when the retries run out.


def test_a_rate_limited_read_is_retried_and_succeeds() -> None:
    seen = Recorder(httpx.Response(429, headers={"Retry-After": "0"}), SHOPS_PAYLOAD)

    assert _client(seen).shops()[0].id == 28819281
    assert seen.calls == 2


def test_retries_that_run_out_surface_the_real_error_not_a_wrapper() -> None:
    seen = Recorder(httpx.Response(503, json={"message": "Service Unavailable"}))

    with pytest.raises(PrintifyApiError, match="Service Unavailable"):
        _client(seen).shops()

    assert seen.calls == DEFAULT_POLICY.attempts
