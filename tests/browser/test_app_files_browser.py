"""The service worker opens the app from the copy the device keeps (ADR-0081)."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api import app as app_module
from etsy_listings.server.api.app import create_app

from tests.support.server import serve

pytestmark = pytest.mark.browser

WORKER = Path(__file__).parents[2] / "src" / "ui" / "public" / "sw.js"
KEPT = """async () => {
  const kept = {};
  for (const name of await caches.keys())
    kept[name] = (await (await caches.open(name)).keys())
      .map((r) => new URL(r.url).pathname).sort();
  return kept;
}"""


def _elsewhere(url: str) -> str:
    """The app as another device reaches it: the worker keeps nothing for the PC itself."""
    return url.replace("127.0.0.1", "phone.localhost")


class Release:
    """A build of two files, which shows its name as the page's title."""

    def __init__(self, dist: Path) -> None:
        self.dist = dist
        shutil.copytree(WORKER.parent, dist)
        self.out("one")

    def out(self, name: str, *, missing: bool = False) -> None:
        assets = self.dist / "assets"
        shutil.rmtree(assets, ignore_errors=True)
        assets.mkdir()
        (assets / "same.js").write_text("navigator.serviceWorker.register('/sw.js')")
        if not missing:
            (assets / f"{name}.js").write_text(f"document.title = '{name}'")
        files = ["/assets/same.js", f"/assets/{name}.js"]
        scripts = "".join(f'<script src="{file}"></script>' for file in files)
        (self.dist / "index.html").write_text(f"<!doctype html><body>{scripts}")
        (self.dist / "app-files.json").write_text(json.dumps({"version": name, "files": files}))


@pytest.fixture
def release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Release:
    release = Release(tmp_path / "dist")
    monkeypatch.setattr(app_module, "FRONTEND_DIST", release.dist)
    return release


@pytest.fixture
def app_url(release: Release, workspace_root: Path) -> Iterator[str]:
    workspace = Workspace.discover(root_override=workspace_root)
    with serve(create_app(workspace), name="app files") as url:
        yield _elsewhere(url)


@pytest.fixture(params=["browser_type", "webkit_browser"], ids=["chromium", "webkit"])
def page(request: pytest.FixtureRequest):
    context = request.getfixturevalue(request.param).new_context()
    yield context.new_page()
    context.close()


def _until(page, true: Callable[[dict[str, list[str]]], bool]) -> None:
    for _ in range(200):
        if true(page.evaluate(KEPT)):
            return
        page.wait_for_timeout(100)
    pytest.fail(f"the device keeps {page.evaluate(KEPT)}")


def _keeps(page, name: str) -> None:
    """Waits until the device has the whole of this version."""
    _until(page, lambda kept: "/index.html" in kept.get(f"app-{name}", []))


def _open_and_keep(page, url: str) -> None:
    page.goto(url)
    page.wait_for_function("navigator.serviceWorker.controller !== null")
    page.reload()
    _keeps(page, "one")


def test_a_release_shows_the_opening_after_it_was_downloaded(page, app_url, release) -> None:
    _open_and_keep(page, app_url)
    release.out("two")

    page.goto(f"{app_url}/orders/1234")
    assert page.title() == "one", "opened from the files the server no longer has"
    _keeps(page, "two")
    page.goto(f"{app_url}/orders/1234")

    assert page.title() == "two"
    assert set(page.evaluate(KEPT)) == {"app-one", "app-two"}, "for a page still open on it"


def test_a_version_that_did_not_all_arrive_is_never_opened(page, app_url, release) -> None:
    _open_and_keep(page, app_url)
    release.out("two", missing=True)
    page.goto(app_url)
    _until(page, lambda kept: "/assets/same.js" in kept.get("app-two", []))

    page.goto(app_url)
    assert page.title() == "one"

    release.out("two")
    _keeps(page, "two")
    page.goto(app_url)
    assert page.title() == "two"


def test_the_sellers_data_is_never_kept(page, app_url) -> None:
    _open_and_keep(page, app_url)

    assert page.evaluate("fetch('/api/health').then((r) => r.json())")["status"] == "ok"
    assert page.goto(f"{app_url}/api/health").json()["status"] == "ok"
    page.goto(app_url)

    assert page.evaluate(KEPT) == {"app-one": ["/assets/one.js", "/assets/same.js", "/index.html"]}


def test_admin_clears_the_files_and_downloads_them_again(page, calibrator_server, expect) -> None:
    url = _elsewhere(calibrator_server)
    page.goto(f"{url}/admin?section=app")
    page.wait_for_function("navigator.serviceWorker.controller !== null")
    page.evaluate("caches.open('app-stale')")

    with page.expect_event("load", timeout=60_000):
        page.get_by_role("button", name="Clear and download again").click()

    expect(page.get_by_text("copy was downloaded on")).to_be_visible()
    listed = page.evaluate("fetch('/app-files.json').then((r) => r.json())")
    assert page.evaluate(KEPT) == {
        f"app-{listed['version']}": sorted([*listed["files"], "/index.html"])
    }
    assert page.evaluate("navigator.serviceWorker.getRegistration().then(Boolean)")


def test_the_pc_the_app_runs_on_keeps_nothing(page, calibrator_server, expect) -> None:
    page.goto(f"{calibrator_server}/admin?section=app")
    page.wait_for_function("navigator.serviceWorker.controller !== null")

    with page.expect_event("load"):
        page.get_by_role("button", name="Clear and download again").click()

    expect(page.get_by_role("button", name="Clear and download again")).to_be_enabled()
    assert page.evaluate(KEPT) == {}
