"""Pinterest doubles and the pin-week driver (plan, P4, P5, PR 3): :class:`PinWorld` runs the timed
jobs, plays the agent through ``naturally-inked-workbench pinterest`` against the real API and the
seller through ``client``, with a scripted ``t3`` for T3 Code and pushes going to a recording
sender; the render queue rendering on the caller's thread, so a test sees a pin's image as soon as
the call that queued it returns; and the app options of a simulator with its seeded pin week."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from typer.testing import CliRunner

from etsy_listings.cli import pinterest as pinterest_cli
from etsy_listings.cli.app import app as cli_app
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.jobs import (
    SHADOW_JOB,
    TURNS_JOB,
    PinterestPushes,
    pin_week_jobs,
)
from etsy_listings.core.application.pinterest.live_stats import LiveStats
from etsy_listings.core.application.pinterest.lookup import Lookup
from etsy_listings.core.application.pinterest.renders import PinRenders
from etsy_listings.core.application.pinterest.sandbox import make_copy
from etsy_listings.core.clients.etsy.fakes import FakeEtsyMarketClient, market_listing
from etsy_listings.core.clients.pinterest import ApiBoard, ApiPin, Environment
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.clock import utc_now
from etsy_listings.core.pinterest.csv_upload import CsvUploads
from etsy_listings.core.pinterest.identity import AccountIdentity
from etsy_listings.core.pinterest.model import (
    Board,
    MockupSource,
    Pin,
    PinWeek,
    SandboxTest,
    SeoVariant,
)
from etsy_listings.core.pinterest.slots import EASTERN
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.push.devices import DeviceStore, Subscription, SubscriptionKeys
from etsy_listings.core.push.sender import Push, RecordingSender
from etsy_listings.core.workspace.sqlite import (
    STATE_MIGRATIONS,
    WorkspaceDb,
    close_workspace_dbs,
    state_db,
)
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app import create_app
from etsy_listings.server.api.simulator import SimulatorMode

from tests.support.builders import FIXTURE_LISTING, copy_listing, edit_listing, set_etsy_shop_id
from tests.support.cli_host import ScriptedCliHost, completed
from tests.support.clients import FakeClients
from tests.support.listings import applied
from tests.support.t3 import T3_PATH, THREAD, t3_opened, t3_shown

SHOP_ID = 67961328
HIKE, PARK = 4630158848, 4630158849
PARK_TEE = "park-tee"
MOCKUP = ".cache/renders/take-a-hike/flat-lay-01/moss.png"
PARK_MOCKUP = ".cache/renders/park-tee/flat-lay-01/moss.png"
NYE = {"title": "Cheers to 2027 Shirt", "tags": ["new year"], "section": "New Years Eve"}
NATIONAL_PARK = {"title": "National Park Tee", "tags": ["hiking"], "section": "National Parks"}
WEEK = date(2026, 12, 28)
PREPARE = datetime(2026, 12, 26, 9, 0).astimezone()
"""Saturday 9 am on the PC's clock, the default ``prepare``, before the week of Dec 28."""


class SynchronousPinRenders(PinRenders):
    """Starts no thread: each submitted pin renders before ``submit`` returns."""

    def start(self) -> None:
        pass

    def submit(self, pin_id: str) -> None:
        self.render(pin_id)


def pin_id(n: int) -> str:
    return f"{WEEK.isoformat()}-{n}"


def make_pin(n: int = 1, *, week: date = WEEK, **changes: Any) -> Pin:
    """Pin ``n`` of the week, a mockup to review, in its ``n``-th evening's slot. A Pinterest id
    given is one the app verified."""
    values = {
        "id": f"{week}-{n}",
        "week_id": week,
        "slot_at": evening(week + timedelta(days=n - 1)),
        "listing_name": FIXTURE_LISTING,
        "status": "pending",
        "pattern": "mockup",
        "source": MockupSource(mockup="m.png"),
        "title": f"Hiking Shirt {n}",
        "description": "A retro hiking shirt.",
        "board": "Hiking Shirts",
        "id_verified": changes.get("pinterest_id") is not None,
    }
    return Pin.model_validate(values | changes)


def evening(day: date) -> datetime:
    """8 pm US Eastern, the default posting time."""
    return datetime.combine(day, time(20), EASTERN)


def published(pin: Pin, pinterest_id: str, board_id: str, **changes: Any) -> ApiPin:
    """``pin`` as Pinterest's API lists it from its slot time."""
    listed = {"title": pin.title, "link": pin.link, "created_at": pin.slot_at}
    return ApiPin(id=pinterest_id, board_id=board_id, **(listed | changes))


def record_sandbox(
    workspace: Workspace, *, pins: Sequence[str] = (), boards: Sequence[str] = ()
) -> None:
    """The pins and boards, by Pinterest's ids, that the app made in the sandbox."""
    store, identity = PinterestStore(workspace), AccountIdentity(workspace)
    for n, found in enumerate(pins, start=1):
        store.put_sandbox_test(sandbox_test(n, sandbox_pin_id=found))
    for found in boards:
        identity.made_sandbox_board(f"b{found}", found, now=PREPARE)


def saved_by_an_earlier_version(workspace: Workspace, *boards: Board) -> None:
    """``boards`` on record as the account's, though nobody has told them from the sandbox's: rows
    this version no longer writes."""
    with state_db(workspace).write() as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO pinterest_boards (name, payload_json) VALUES (?, ?)",
            [(board.name, board.model_dump_json()) for board in boards],
        )


def left_uploading(workspace: Workspace, pin: Pin) -> None:
    """``pin`` at the status a version from before Pinterest's API left it at while the agent
    uploaded it."""
    PinterestStore(workspace).put_pin(pin.model_copy(update={"status": "uploading"}))


def saved_in_the_csv_days(
    workspace: Workspace, week: PinWeek, pins: Sequence[Pin], *, uploads: Sequence[dict[str, Any]]
) -> None:
    """The workspace's database in place of its own, as the version before Pinterest's API left it:
    the ``uploads`` are in the week's payload and nothing has an id. The next read upgrades it."""
    close_workspace_dbs(workspace.root)
    path = workspace.state_db_file()
    for file in path.parent.glob(f"{path.name}*"):
        file.unlink()
    csv_days = next(n for n, script in enumerate(STATE_MIGRATIONS) if "$.stats" in script)
    old = WorkspaceDb(path, STATE_MIGRATIONS[:csv_days])
    payload = week.model_dump(mode="json", exclude_none=True) | {"uploads": list(uploads)}
    old.execute(
        "INSERT INTO pinterest_weeks VALUES (?, ?, ?, ?, ?)",
        (str(week.id), week.status, week.thread_id, str(week.created_at), json.dumps(payload)),
    )
    for pin in pins:
        old.execute(
            "INSERT INTO pinterest_pins VALUES (?, ?, ?, ?, ?, ?)",
            (
                pin.id,
                str(pin.week_id),
                None if pin.slot_at is None else pin.slot_at.isoformat(),
                pin.listing_name,
                pin.status,
                pin.model_dump_json(exclude_defaults=True),
            ),
        )
    for board in {pin.board for pin in pins}:
        old.execute(
            "INSERT INTO pinterest_boards VALUES (?, ?)", (board, json.dumps({"name": board}))
        )
    close_workspace_dbs(workspace.root)


def boards_on_record(workspace: Workspace) -> list[Board]:
    """Every row, by name, whoever may see it."""
    sql = "SELECT payload_json FROM pinterest_boards ORDER BY name"
    return state_db(workspace).records(Board, sql)


def sandbox_test(n: int = 1, *, pin: str | None = None, **changes: Any) -> SandboxTest:
    """The pin's ``n``-th copy in the sandbox, a shadow one."""
    of = pin or pin_id(1)
    values = {
        "id": f"{of}-{n}",
        "pin_id": of,
        "kind": "shadow",
        "created_at": PREPARE,
        "status": "made",
        "board": "Hiking Shirts",
    }
    return SandboxTest.model_validate(values | changes)


def variant(name: str, title: str = "t", description: str = "d", **fields: Any) -> SeoVariant:
    values = {"id": name, "title": title, "description": description, "created_at": PREPARE}
    return SeoVariant.model_validate(values | fields)


def missing(text: str, *words: str) -> list[str]:
    """The ``words`` that ``text``, a turn's brief or a refusal, doesn't have."""
    return [word for word in words if word not in text]


def fields(errors: Sequence[dict[str, str]]) -> list[str]:
    return [error["field"] for error in errors]


def shows(
    image: Image.Image, at: tuple[int, int], colour: tuple[int, int, int], within: int = 6
) -> bool:
    """The RGB pixel is ``colour``, near enough for a JPEG or a video frame."""
    pixel = image.convert("RGB").getpixel(at)
    assert isinstance(pixel, tuple)
    return all(abs(a - b) <= within for a, b in zip(pixel, colour, strict=True))


def photo(path: Path, colour: tuple[int, int, int] = (90, 110, 60)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (480, 480), colour).save(path)


@dataclass
class PinWorld:
    workspace: Workspace
    host: ScriptedCliHost
    market: FakeEtsyMarketClient
    sender: RecordingSender
    client: TestClient
    api: FakePinterest
    """Pinterest's production account. Nothing reads it until ``sign_in``."""
    sandbox: FakePinterest
    """The same account's sandbox, whose pins and boards ``api`` lists too."""
    now: datetime = PREPARE

    def run(self, job: str = TURNS_JOB, *, at: datetime | None = None) -> None:
        self.now = at or self.now
        clients = FakeClients(cli_host=self.host, etsy_market=self.market).factories()
        pushes = PinterestPushes(DeviceStore(self.workspace), self.sender)
        connection = self.connection
        jobs = pin_week_jobs(
            self.workspace,
            clients,
            pushes,
            connection,
            self.live,
            clock=lambda: self.now,
        )
        found = {each.name: each.run for each in jobs}
        connection.clock = lambda: self.now
        found[job]()
        if job == TURNS_JOB:
            found[SHADOW_JOB]()  # as often as the turns, beside them
        connection.clock = utc_now  # the routes'

    @property
    def connection(self) -> PinterestConnection:
        """The server's."""
        found: PinterestConnection = self.client.app.state.services.pinterest_connection  # type: ignore[attr-defined]  # -- TestClient types app as ASGIApp
        return found

    def lookup(self) -> Lookup:
        """A run's or a request's."""
        return Lookup(self.workspace, self.connection, clock=lambda: self.now)

    def copy_by_hand(self, pin: Pin, *, at: datetime) -> SandboxTest | None:
        """The seller's own copy of ``pin`` in the sandbox."""
        self.now, self.connection.clock = at, lambda: at
        try:
            return make_copy(self.lookup(), pin, "post_now")
        finally:
            self.connection.clock = utc_now

    def cli(self, *args: str) -> Any:
        return CliRunner().invoke(cli_app, ["pinterest", *args])

    def agent(self, *args: str, ok: bool = True) -> dict[str, Any]:
        """The command's JSON answer, accepted or, with ``ok=False``, refused."""
        result = self.cli(*args)
        assert result.exit_code == (0 if ok else 1), result.output
        answer: dict[str, Any] = json.loads(result.stdout)
        assert answer["ok"] is ok
        return answer

    def ends(self, *args: str, ok: bool = True) -> dict[str, Any]:
        """A command that ends the week's turn: ``week ready``, ``turn failed --reason …``."""
        return self.agent(*args, "--week", WEEK.isoformat(), ok=ok)

    def add(self, *, ok: bool = True, slot: int = 1, **options: str) -> dict[str, Any]:
        """The agent's ``pin add`` of a mockup on a new board; an option given as "" is left
        out."""
        given = {
            "listing": FIXTURE_LISTING,
            "pattern": "mockup",
            "mockup": MOCKUP,
            "title": "New Year's Eve Shirt for a 2027 Party",
            "description": "A retro tee to ring in 2027.",
            "board": "New Years Eve Shirts",
            "new-board": "yes",
            **options,
        }
        return self.ends("pin", "add", "--slot", str(slot), *_options(given), ok=ok)

    def replace(self, pin: str, *, ok: bool = True, **options: str) -> dict[str, Any]:
        return self.agent("pin", "replace", pin, *_options(options), ok=ok)

    def patch(self, pin: str, **changes: Any) -> Any:
        """The seller's change to a pin."""
        return self.client.patch(f"/api/pinterest/pins/{pin}", json=changes)

    def post(self, path: str, body: Any = None) -> Any:
        return self.client.post(f"/api/pinterest/{path}", json=body)

    def get(self, path: str, **params: str) -> Any:
        response = self.client.get(f"/api/pinterest/{path}", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    def sent(self, thread: str = THREAD) -> list[str]:
        """Each turn sent into the thread."""
        return [
            call.input_text or ""
            for call in self.host.run_calls
            if call.argv[1:4] == ["thread", "send", thread]
        ]

    @property
    def starts(self) -> list[list[str]]:
        return [argv for argv in self.host.ran if argv[1:3] == ["thread", "start"]]

    @property
    def pushes(self) -> list[Push]:
        return [push for _device, push in self.sender.sent]

    @property
    def live(self) -> LiveStats:
        """The server's Pinterest numbers."""
        found: LiveStats = self.client.app.state.services.live_stats  # type: ignore[attr-defined]  # -- TestClient types app as ASGIApp
        return found

    @property
    def store(self) -> PinterestStore:
        return PinterestStore(self.workspace)

    @property
    def uploads(self) -> CsvUploads:
        return CsvUploads(self.workspace)

    @property
    def identity(self) -> AccountIdentity:
        return AccountIdentity(self.workspace)

    @property
    def boards(self) -> list[Board]:
        return boards_on_record(self.workspace)

    def own_board(self, name: str = "Hiking Shirts", board_id: str = "b-1") -> None:
        """A board the app has told apart as the account's own."""
        self.api.put_board(ApiBoard(id=board_id, name=name))
        self.identity.made_board(ApiBoard(id=board_id, name=name), now=PREPARE)

    @property
    def week(self) -> PinWeek:
        week = self.store.week(WEEK)
        assert week is not None
        return week

    def pin(self, pin: str) -> Pin:
        found = self.store.pin(pin)
        assert found is not None
        return found

    @property
    def run_folder(self) -> Path:
        return self.workspace.pinterest_dir() / WEEK.isoformat() / "run"

    def run_file(self, name: str) -> Any:
        return json.loads((self.run_folder / name).read_text(encoding="utf-8"))


_FLAGS = ("new-board", "shows-model")


def _options(given: dict[str, str]) -> list[str]:
    found: list[str] = []
    for name, value in given.items():
        if value:
            found += [f"--{name}"] if name in _FLAGS else [f"--{name}", value]
    return found


def pin_world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """The fixture workspace with one phone to push to, and no pin week yet."""
    workspace = Workspace.discover(root_override=workspace_root)
    market = FakeEtsyMarketClient()
    host = ScriptedCliHost(
        installed={"t3": T3_PATH},
        runs={
            ("thread", "start"): t3_opened(),
            ("thread", "show"): t3_shown(),
            ("thread", "send"): completed("{}"),
        },
    )
    sender = RecordingSender()
    sandbox = FakePinterest(Environment.SANDBOX)
    api = FakePinterest()
    api.share_account(sandbox)
    DeviceStore(workspace).add(
        Subscription(
            endpoint="https://web.push.apple.com/device",
            keys=SubscriptionKeys(p256dh="key", auth="auth"),
        ),
        name="iPhone",
        origin="https://pc.example.ts.net",
        now=PREPARE,
    )
    server = create_app(
        workspace,
        clients=FakeClients(
            cli_host=host,
            etsy_market=market,
            pinterest_production=api,
            pinterest_sandbox=sandbox,
        ).factories(),
        push_sender=sender,
        pin_renders=SynchronousPinRenders(workspace),
    )
    monkeypatch.setattr(pinterest_cli, "connect", lambda _url: TestClient(server))
    world = PinWorld(workspace, host, market, sender, TestClient(server), api, sandbox)
    api.clock = sandbox.clock = lambda: world.now
    return world


def pin_shop(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """:func:`pin_world` with two deployed, active listings, each with a mockup to pin."""
    set_etsy_shop_id(workspace_root, SHOP_ID)
    edit_listing(workspace_root, etsy=_etsy(NYE))
    copy_listing(workspace_root, PARK_TEE, etsy=_etsy(NATIONAL_PARK))
    (workspace_root / "pinterest.yaml").write_bytes(
        b"agent:\n  t3_project: shop-workspace\n  provider: claudeAgent\n"
        b"  model: claude-opus-5-5\n  options: {effort: medium}\n  timeout_minutes: 60\n"
    )
    world = pin_world(workspace_root, monkeypatch)
    for name, etsy_id, mockup in (
        (FIXTURE_LISTING, HIKE, MOCKUP),
        (PARK_TEE, PARK, PARK_MOCKUP),
    ):
        applied(world.workspace, name, etsy_listing_id=etsy_id)
        photo(workspace_root / mockup)
        world.market.seed_listing(market_listing(etsy_id, shop_id=SHOP_ID))
    return world


def _etsy(given: dict[str, Any]) -> dict[str, Any]:
    return {"description": {"lead": ""}, "renewal": "manual", **given}


def seeded_simulator_options(workspace_root: Path, tmp_path: Path) -> dict[str, Any]:
    """``create_app`` options for the simulator with its seeded, really rendered pin week
    (technical design, *Simulator and tests*)."""
    set_etsy_shop_id(workspace_root, SHOP_ID)
    workspace = Workspace.discover(root_override=workspace_root)
    applied(workspace, etsy_listing_id=HIKE)
    mockup = workspace_root / MOCKUP
    mockup.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (2048, 2048), (90, 110, 60)).save(mockup)
    page = tmp_path / "simulator.html"
    page.write_bytes(b"<!doctype html>")
    return {
        "clients": FakeClients(cli_host=ScriptedCliHost(installed={})).factories(),
        "simulator": SimulatorMode(base_url="http://localhost:8100", page=page, seed_pin_week=True),
        "pin_renders": SynchronousPinRenders(workspace),
    }
