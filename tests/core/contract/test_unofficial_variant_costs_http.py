"""Contract layer for the undocumented Printify per-variant cost endpoint --
payload shape and request shape, driven through real ``httpx`` with a mock
transport, the same reason ``test_catalog_http.py`` exists for the documented
catalog. This endpoint has no auth and no docs, so every test here is really
about confirming the fail-soft policy: nothing this module does should ever
raise out of ``fetch_variant_costs``.
"""

from __future__ import annotations

import httpx
import pytest

from etsy_listings.core.clients.printify.unofficial_variant_costs import fetch_variant_costs

from tests.support.http import Recorder

REAL_SHAPED_PAYLOAD = {
    "total": 1,
    "data": [
        {
            "id": 148324,
            "options": [4802, 14],
            "costs": [{"result": 1304, "result_subscription": 1127}],
        }
    ],
}


def _client(seen: Recorder) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(seen))


def test_the_costs_are_asked_by_decoration_method_and_without_a_token() -> None:
    """Unlike the documented catalog API, this endpoint takes no token --
    confirming that so a future change doesn't accidentally start leaking one."""
    seen = Recorder(REAL_SHAPED_PAYLOAD)

    costs = fetch_variant_costs(706, 29, decoration_method="dtg", client=_client(seen))

    assert costs == {148324: 1304}
    assert seen.calls == 1
    assert seen.path.endswith("/blueprints/706/print-providers/29/variants")
    assert dict(seen.params) == {"decoration_method": "dtg"}
    assert "authorization" not in seen.headers


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(400, json=REAL_SHAPED_PAYLOAD),
        httpx.Response(200, text="not json"),
        httpx.ConnectError("refused"),
    ],
    ids=["refused", "malformed", "unreachable"],
)
def test_no_costs_is_empty_not_an_error(answer: httpx.Response | Exception) -> None:
    assert fetch_variant_costs(706, 29, client=_client(Recorder(answer))) == {}
