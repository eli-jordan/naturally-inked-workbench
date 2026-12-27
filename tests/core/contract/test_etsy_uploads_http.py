"""A buyer's upload downloads from its public ``i.etsystatic.com`` URL with no
credentials (spike 1), through real ``httpx`` with a mock transport."""

from __future__ import annotations

import httpx
import pytest

from etsy_listings.core.clients.etsy.uploads import UploadUrlError, fetch_upload

from tests.support.http import Recorder

UPLOAD = (
    "https://i.etsystatic.com/ipf/0a0a0a/9000000001/ipf_fullxfull.9000000001_test0001.jpg?version=0"
)


def _fetched(url: str, seen: Recorder) -> bytes:
    return fetch_upload(url, client=httpx.Client(transport=httpx.MockTransport(seen)))


def test_an_upload_downloads_without_credentials() -> None:
    seen = Recorder(httpx.Response(200, content=b"\xff\xd8jpeg"))

    assert _fetched(UPLOAD, seen) == b"\xff\xd8jpeg"
    assert str(seen.last.url) == UPLOAD
    assert "authorization" not in seen.headers
    assert "x-api-key" not in seen.headers


def test_a_missing_upload_is_an_error() -> None:
    with pytest.raises(httpx.HTTPStatusError):
        _fetched(UPLOAD, Recorder(httpx.Response(404)))


@pytest.mark.parametrize(
    "url",
    [
        "http://i.etsystatic.com/ipf/a.jpg",
        "https://example.com/ipf/a.jpg",
        "https://i.etsystatic.com.example.com/a.jpg",
        "file:///C:/Windows/win.ini",
    ],
)
def test_only_etsy_s_upload_host_over_https_is_fetched(url: str) -> None:
    """The URL comes from a receipt; nothing else is fetched on its say-so."""
    seen = Recorder(httpx.Response(200, content=b"fetched"))

    with pytest.raises(UploadUrlError):
        _fetched(url, seen)

    assert seen.calls == 0
