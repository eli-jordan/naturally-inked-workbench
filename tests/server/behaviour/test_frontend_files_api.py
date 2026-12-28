"""The built SPA's files: the web app manifest and Home Screen icons that Vite
copies from public/ are served at the root, so an iPhone can add the app to its
Home Screen; every other path still falls back to index.html."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx import Headers

from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api import app as app_module
from etsy_listings.server.api.app import create_app
from etsy_listings.server.api.simulator import SimulatorMode

from tests.support.clients import FakeClients

MANIFEST = b'{"name": "Listings", "display": "standalone"}'
ICON = b"\x89PNG\r\n\x1a\nnot really a png"
BROTLI = b"what the build compressed"
LIST = b'{"version": "abc123", "files": ["/assets/main-abc123.js"]}'
WORKER = b"self.addEventListener('push', () => {});"


@pytest.fixture
def dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "main-abc123.js").write_bytes(b"console.log('app')")
    (dist / "index.html").write_bytes(b"<html>the app</html>")
    (dist / "simulator.html").write_bytes(b"<html>the simulator</html>")
    (dist / "manifest.webmanifest").write_bytes(MANIFEST)
    (dist / "apple-touch-icon.png").write_bytes(ICON)
    (dist / "assets" / "main-abc123.js.br").write_bytes(BROTLI)
    (dist / "assets" / "later-abc123.js").write_bytes(b"console.log('later')")
    (dist / "sw.js").write_bytes(WORKER)
    (dist / "app-files.json").write_bytes(LIST)
    monkeypatch.setattr(app_module, "FRONTEND_DIST", dist)
    return dist


@pytest.fixture
def client(dist: Path, workspace_root: Path, fake_clients: FakeClients) -> TestClient:
    workspace = Workspace.discover(root_override=workspace_root)
    return TestClient(create_app(workspace, clients=fake_clients.factories()))


def test_the_manifest_is_served_as_a_web_app_manifest(client: TestClient) -> None:
    response = client.get("/manifest.webmanifest")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/manifest+json"
    assert response.content == MANIFEST


def test_a_home_screen_icon_is_served_as_itself(client: TestClient) -> None:
    response = client.get("/apple-touch-icon.png")

    assert response.headers["content-type"] == "image/png"
    assert response.content == ICON


def test_the_service_worker_is_revalidated_on_every_load(client: TestClient) -> None:
    """A cached worker would keep an old phone on the old push handling until it expired."""
    response = client.get("/sw.js")

    assert response.headers["content-type"].startswith("text/javascript")
    assert response.headers["cache-control"] == "no-cache"
    assert response.content == WORKER


def test_hashed_assets_are_cached_for_good(client: TestClient) -> None:
    response = client.get("/assets/main-abc123.js")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


def _raw(client: TestClient, path: str, accepted: str) -> tuple[Headers, bytes]:
    with client.stream("GET", path, headers={"Accept-Encoding": accepted}) as response:
        return response.headers, b"".join(response.iter_raw())


def test_a_browser_that_takes_brotli_gets_the_builds_copy(client: TestClient) -> None:
    plain, _ = _raw(client, "/assets/main-abc123.js", "identity")
    headers, body = _raw(client, "/assets/main-abc123.js", "gzip, deflate, br, zstd")

    assert body == BROTLI
    assert headers["content-encoding"] == "br"
    assert headers["vary"] == "Accept-Encoding"
    # Windows' own name for a script's type differs, for the file and its copy alike.
    assert headers["content-type"] == plain["content-type"]
    assert "javascript" in headers["content-type"]
    assert headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize(
    ("path", "accepted", "expected"),
    [
        ("/assets/main-abc123.js", "gzip", b"console.log('app')"),
        ("/assets/later-abc123.js", "br", b"console.log('later')"),
    ],
    ids=["a browser without brotli", "a file without a copy"],
)
def test_other_assets_are_sent_as_they_are(
    client: TestClient, path: str, accepted: str, expected: bytes
) -> None:
    headers, body = _raw(client, path, accepted)

    assert body == expected
    assert "content-encoding" not in headers


def test_the_list_of_files_a_device_keeps_is_revalidated(client: TestClient) -> None:
    response = client.get("/app-files.json")

    assert response.json()["version"] == "abc123"
    assert response.headers["cache-control"] == "no-cache"


def test_a_simulator_has_nothing_for_a_device_to_keep(
    dist: Path, workspace_root: Path, fake_clients: FakeClients
) -> None:
    app = create_app(
        Workspace.discover(root_override=workspace_root),
        clients=fake_clients.factories(),
        simulator=SimulatorMode(base_url="http://localhost:8100", page=dist / "simulator.html"),
    )

    assert TestClient(app).get("/app-files.json").status_code == 404


def test_clearing_empties_the_browsers_cache_and_nothing_else(client: TestClient) -> None:
    """``"storage"`` would drop the service worker, and notifications with it."""
    response = client.post("/api/app-files/clear")

    assert response.status_code == 204
    assert response.headers["clear-site-data"] == '"cache"'


def test_a_missing_asset_is_not_cached(client: TestClient) -> None:
    response = client.get("/assets/main-gone.js")

    assert response.status_code == 404
    assert "cache-control" not in response.headers


def test_other_root_files_keep_the_default_caching(client: TestClient) -> None:
    assert "cache-control" not in client.get("/apple-touch-icon.png").headers


@pytest.mark.parametrize(
    "path", ["/", "/orders/1234", "/simulator.html", "/index.html", "/icons/a.png"]
)
def test_anything_else_is_the_app(client: TestClient, path: str) -> None:
    response = client.get(path)

    assert response.status_code == 200
    assert response.content == b"<html>the app</html>"


def test_an_unknown_api_path_is_still_a_404(client: TestClient) -> None:
    assert client.get("/api/nothing-here").status_code == 404
