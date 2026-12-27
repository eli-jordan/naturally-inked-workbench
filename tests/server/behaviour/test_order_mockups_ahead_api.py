"""An order's mockups are drawn in the background, so the order page's own addresses for them
are answered without composing anything."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from etsy_listings.core.application import scene_previews
from etsy_listings.core.application.simulator.clients import simulator_clients
from etsy_listings.core.preparation import scenes
from etsy_listings.core.preparation.scene_cache import PIXEL_DIGESTS
from etsy_listings.core.render.positions import Pose, compose
from etsy_listings.core.workspace.template_state import template_state
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api import pictures
from etsy_listings.server.api.app import create_app
from etsy_listings.server.api.app_state import Services
from etsy_listings.server.api.simulator import SimulatorMode

from tests.support import orders
from tests.support.builders import FIXTURE_LISTING
from tests.support.clients import FakeClients
from tests.support.custom_order import Api
from tests.support.marigold import PreparationRuntime, marigold_template, prepare_template
from tests.support.scenes import expected_scene, refuse_to_draw
from tests.support.simulator import deployed_custom_listing
from tests.support.t3 import key_design

DRAWN = 60.0
A_MOMENT = 0.5
"""Long enough for a second drawing to begin, if one is going to."""


def _design(version: str) -> str:
    return f"orders/{orders.PICK}/versions/{version}.png"


class OrderPage(Api):
    """The running app and one order's page on it, with the warmer that draws its mockups."""

    def __init__(self, client: TestClient, app: FastAPI, receipt: int = orders.PICK) -> None:
        super().__init__(client, f"/api/orders/{receipt}")
        services: Services = app.state.services
        self.gate, self.warmer = services.job_gate, services.scene_warmer
        self.receipt, self.workspace = receipt, services.workspace

    def drawn(self) -> None:
        assert self.warmer.wait_idle(timeout=DRAWN)

    def save_version(self) -> str:
        now = datetime.now(UTC)
        run = orders.order_run(self.workspace, self.receipt, job="edit", at=now, state="running")
        image = {"image": ("design.png", key_design(), "image/png")}
        said = {"model": "nano-banana-2.1", "verdict": "Likeness ok"}
        versions = f"/api/design-runs/{run.id}/versions"
        saved: str = self.ask("POST", versions, 201, files=image, data=said)["id"]
        return saved

    def set_mockup(self, template: str, **mockup: object) -> None:
        self.ask("PUT", "/mockup", json={"template": template, **mockup})

    def addresses(self) -> list[dict[str, str]]:
        """Every mockup the order page asks for, as its ``versionUrls.ts`` builds each address:
        the picture on the page, then the one its lightbox opens."""
        custom: dict[str, Any] = self.get()["custom"]
        choice = custom["order"]["mockup"] or custom["listing_mockup"]
        found = []
        for version in custom["order"]["versions"]:
            address = {
                "design": f"orders/{self.receipt}/versions/{version['id']}.png",
                "template": choice["template"],
                "colour": custom["colour_slug"],
                "v": version["made_at"],
            }
            if choice["position"] is not None:
                address["position"] = json.dumps(choice["position"], separators=(",", ":"))
            found += [{**address, "scale": "editor"}, address]
        return found

    def on_page(self, version: str) -> dict[str, str]:
        """The address of the version's picture as the open order shows it."""
        design = _design(version)
        return next(a for a in self.addresses() if a["design"] == design and "scale" in a)

    def picture(self, address: dict[str, str]) -> bytes:
        response = self.client.get("/api/mockup-preview", params=address)
        assert response.status_code == 200, response.text
        return response.content

    def answered_as_drawn(self, patch: pytest.MonkeyPatch) -> dict[str, bytes]:
        """Each of the order's mockups at full size by its design, all answered from the
        cache."""
        addresses = self.addresses()
        with patch.context() as refusing:
            refuse_to_draw(refusing)
            shown = [(address, self.picture(address)) for address in addresses]
        return {a["design"]: picture for a, picture in shown if "scale" not in a}


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    return orders.seed_custom_orders(workspace_root)


@contextmanager
def _running(workspace: Workspace) -> Iterator[OrderPage]:
    clients = FakeClients().factories()
    app = create_app(workspace, clients=clients, preparation_runtime=PreparationRuntime())
    with TestClient(app) as client:
        yield OrderPage(client, app)


@pytest.fixture
def order(workspace: Workspace) -> Iterator[OrderPage]:
    """The running app, which has drawn what it draws when it starts."""
    with _running(workspace) as page:
        page.drawn()
        yield page


def _moved(workspace: Workspace, template: str) -> tuple[dict[str, object], Any]:
    pose = Pose(scale=0.9, offset_x=-0.06, rotation=10)
    box = compose(template_state(workspace, template).require().bounding_box, pose)
    return {"bounding_box": [point.model_dump() for point in box]}, box


def test_a_saved_versions_mockup_is_drawn_before_the_page_asks(
    order: OrderPage, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The version is stored and answered while its drawing waits behind a backup."""
    order.gate.pause()
    design = _design(order.save_version())
    assert not order.warmer.wait_idle(timeout=0.2)

    order.gate.resume()
    order.drawn()

    pictures = order.answered_as_drawn(monkeypatch)
    assert len(pictures) == 3
    assert pictures[design] == expected_scene(
        workspace.root, orders.TEMPLATE, "ivory", {"ivory": design}
    )


def test_the_simulators_stand_in_design_is_drawn_ahead_like_an_agents(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A purchase that skips its design is answered while the drawing waits behind a backup."""
    address = "http://localhost:8100"
    app = create_app(
        deployed_custom_listing(workspace_root),
        clients=simulator_clients(workspace_root, address),
        simulator=SimulatorMode(base_url=address, page=workspace_root / "simulator.html"),
    )
    form = {"listing": FIXTURE_LISTING, "buyer": "Sam", "country": "US", "size": "M"}
    form |= {"colour": "Black", "skip_design": "true"}
    with TestClient(app) as client:
        shop = OrderPage(client, app)
        shop.drawn()
        shop.gate.pause()
        bought = shop.ask("POST", "/api/simulator/purchases", data=form)
        assert not shop.warmer.wait_idle(timeout=0.2)

        shop.gate.resume()
        shop.drawn()

        page = OrderPage(client, app, bought["receipt"])
        assert len(page.answered_as_drawn(monkeypatch)) == 1


def test_a_moved_mockup_is_drawn_again_where_it_was_moved_to(
    order: OrderPage, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    position, box = _moved(workspace, orders.TEMPLATE)

    order.set_mockup(orders.TEMPLATE, position=position)
    order.drawn()

    design = _design("v2")
    assert order.answered_as_drawn(monkeypatch)[design] == expected_scene(
        workspace.root, orders.TEMPLATE, "ivory", {"ivory": design}, boxes={None: box}
    )


def test_a_mockup_reset_to_the_listings_is_drawn_again(
    order: OrderPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    order.set_mockup("colour-chart-01")
    version = order.save_version()
    order.drawn()

    order.ask("DELETE", "/mockup")
    order.drawn()

    assert _design(version) in order.answered_as_drawn(monkeypatch)


def test_a_moved_mockup_on_a_prepared_template_keeps_the_fit_it_was_drawn_with(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The warmer removes the fits nothing uses once it has drawn; without its fit the page's
    picture would be fitted again."""
    marigold_template(workspace.root)
    prepare_template(workspace)
    position, _ = _moved(workspace, "shirt")
    with _running(workspace) as order:
        order.set_mockup("shirt", position=position)
        order.drawn()

        assert len(order.answered_as_drawn(monkeypatch)) == 2


def _restarted() -> None:
    """What a process forgets."""
    PIXEL_DIGESTS.clear()
    pictures._KEPT.clear()


def test_a_version_not_drawn_before_a_restart_is_drawn_after_it(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _running(workspace) as stopped:
        stopped.gate.pause()
        stopped.save_version()
    _restarted()

    with _running(workspace) as order:
        order.drawn()

        assert len(order.answered_as_drawn(monkeypatch)) == 3


def test_a_start_draws_only_orders_that_need_the_seller_and_only_once(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order whose proof is with the buyer waits for its page to be opened."""
    with _running(workspace) as order:
        order.drawn()

    drawn = {path.read_bytes() for path in workspace.scene_cache_dir().rglob("*") if path.is_file()}
    assert drawn == {
        expected_scene(workspace.root, orders.TEMPLATE, "ivory", {"ivory": _design(version)})
        for version in ("v1", "v2")
    }

    _restarted()
    read: list[Path] = []
    decode = PIXEL_DIGESTS.decode_design
    monkeypatch.setattr(
        PIXEL_DIGESTS, "decode_design", lambda path, *load: read.append(path) or decode(path, *load)
    )
    with _running(workspace) as order:
        order.drawn()

    assert [path for path in read if path.parent.parent.name == str(orders.PICK)] == []


# ------------------------------------------------- the page and the app drawing at once


@pytest.fixture
def large_photo(workspace: Workspace) -> None:
    """A shirt's photo larger than the page shows it, as a seller's are."""
    path = workspace.scene_photo(orders.TEMPLATE, "ivory").path
    with Image.open(path) as photo:
        larger = photo.resize((photo.width * 3, photo.height * 3))
    larger.save(path)


class Drawings:
    """Every mockup composed, by its design and size. The first after ``hold_the_next``
    stays unfinished until ``release``."""

    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.made: list[tuple[str, str]] = []
        self.held = threading.Event()
        self.another = threading.Event()
        self.release = threading.Event()
        self._hold = self._then_fail = False
        self._compose = scene_previews.compose_preview
        patch.setattr(scene_previews, "compose_preview", self._draw)

    def hold_the_next(self, *, then_fail: bool = False) -> None:
        self.made.clear()
        self._hold, self._then_fail = True, then_fail

    def of(self, version: str) -> list[str]:
        return [size for name, size in self.made if name == version]

    def _draw(self, scene: Any, *, scale: float, **parts: Any) -> Any:
        self.made.append((scene.designs[0].stem, "page" if scale < 1 else "full"))
        if self._hold:
            self._hold = False
            self.held.set()
            assert self.release.wait(DRAWN)
            if self._then_fail:
                raise OSError("the first drawing broke")
        elif self.held.is_set():
            self.another.set()
        return self._compose(scene, scale=scale, **parts)


@pytest.fixture
def drawings(order: OrderPage, monkeypatch: pytest.MonkeyPatch) -> Iterator[Drawings]:
    del order  # started first, so that what it draws then isn't counted
    drawings = Drawings(monkeypatch)
    yield drawings
    drawings.release.set()


@pytest.fixture
def ask() -> Iterator[Any]:
    """The open order's own requests, beside the test's."""
    with ThreadPoolExecutor() as pool:

        def asked(order: OrderPage, address: dict[str, str]) -> Future[bytes]:
            return pool.submit(order.picture, address)

        yield asked


@pytest.mark.usefixtures("large_photo")
@pytest.mark.parametrize("first", ["the app", "the page"])
def test_a_page_and_the_app_drawing_the_same_mockup_at_once_draw_it_once(
    order: OrderPage, drawings: Drawings, ask: Any, first: str
) -> None:
    order.gate.pause()
    version = order.save_version()
    address = order.on_page(version)
    drawings.hold_the_next()

    if first == "the app":
        order.gate.resume()
        assert drawings.held.wait(DRAWN)
        asked = ask(order, address)
    else:
        asked = ask(order, address)
        assert drawings.held.wait(DRAWN)
        order.gate.resume()
    drawings.another.wait(A_MOMENT)
    assert drawings.of(version) == ["page"]
    assert not asked.done()
    drawings.release.set()

    shown = asked.result(DRAWN)
    order.drawn()
    assert drawings.of(version) == ["page", "full"]
    assert order.picture(address) == shown


@pytest.mark.usefixtures("large_photo")
def test_a_page_waiting_for_a_drawing_that_breaks_draws_its_own(
    order: OrderPage, drawings: Drawings, ask: Any
) -> None:
    order.gate.pause()
    version = order.save_version()
    address = order.on_page(version)
    drawings.hold_the_next(then_fail=True)
    order.gate.resume()
    assert drawings.held.wait(DRAWN)

    asked = ask(order, address)
    drawings.another.wait(A_MOMENT)
    assert not asked.done()
    drawings.release.set()

    assert asked.result(DRAWN)
    assert drawings.of(version) == ["page", "page"]


@pytest.mark.usefixtures("large_photo")
def test_a_page_does_not_wait_for_the_other_mockups_the_app_has_to_draw(
    order: OrderPage, drawings: Drawings, ask: Any
) -> None:
    order.gate.pause()
    first, second = order.save_version(), order.save_version()
    address = order.on_page(second)
    drawings.hold_the_next()
    order.gate.resume()
    assert drawings.held.wait(DRAWN)
    assert drawings.made == [(first, "page")]

    assert ask(order, address).result(DRAWN)

    assert drawings.made == [(first, "page"), (second, "page")]


@pytest.mark.usefixtures("large_photo")
def test_a_page_does_not_wait_for_the_large_picture_of_its_own_mockup(
    order: OrderPage, drawings: Drawings, ask: Any
) -> None:
    """The app draws the one the lightbox opens after the one on the page."""
    order.gate.pause()
    version = order.save_version()
    address = order.on_page(version)
    shown = order.picture(address)
    drawings.hold_the_next()
    order.gate.resume()
    assert drawings.held.wait(DRAWN)

    assert ask(order, address).result(DRAWN) == shown
    assert drawings.of(version) == ["full"]


def test_a_page_and_the_app_draw_a_mockup_on_a_prepared_template_once(
    workspace: Workspace, ask: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There the picture on the page is made from the full one."""
    marigold_template(workspace.root)
    prepare_template(workspace)
    render = scenes.render_marigold_scene
    held, another, release = threading.Event(), threading.Event(), threading.Event()
    drawn: list[int] = []

    def drawing(*args: Any, **options: Any) -> Any:
        drawn.append(1)
        (another if held.is_set() else held).set()
        assert release.wait(DRAWN)
        return render(*args, **options)

    with _running(workspace) as order:
        order.set_mockup("shirt")
        order.drawn()
        order.gate.pause()
        address = order.on_page(order.save_version())
        monkeypatch.setattr(scenes, "render_marigold_scene", drawing)
        order.gate.resume()
        assert held.wait(DRAWN)
        asked = ask(order, address)
        another.wait(A_MOMENT)
        release.set()

        assert asked.result(DRAWN)
        order.drawn()

    assert len(drawn) == 1
