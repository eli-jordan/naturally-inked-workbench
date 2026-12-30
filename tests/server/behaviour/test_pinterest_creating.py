"""Making a pin through Pinterest's API (ADR-0083): the same cases for a copy in the sandbox and for
a live post, and the locks no call is made under."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core.application.pinterest import connection as pinterest_connection
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.creating import CreateRoute, Failed, create, settle
from etsy_listings.core.application.pinterest.jobs import SHADOW_JOB
from etsy_listings.core.application.pinterest.locks import WEEK_LOCK
from etsy_listings.core.application.pinterest.post_now import ProductionCreate
from etsy_listings.core.application.pinterest.sandbox import SandboxCreate
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    Environment,
    PinterestError,
    PinterestUnreachableError,
)
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.clock import utc_now
from etsy_listings.core.pinterest.ledger import Attempt, ClaimedError, PostingLedger
from etsy_listings.core.pinterest.model import Pin, PinWeek, Readback

from tests.support.builders import edit_listing
from tests.support.pinterest import WEEK, PinWorld, evening, make_pin, pin_world, published
from tests.support.pinterest_stats import sign_in
from tests.support.t3 import THREAD

T0 = evening(WEEK).astimezone(UTC)
SECOND, MINUTE = timedelta(seconds=1), timedelta(minutes=1)
LINK = "https://naturallyinkedstudio.etsy.com/listing/4630158848"
HIKING, TWIN = "b-1", "sb-1"
REFUSED = PinterestError("The image can't be read", status=400)
LOST = PinterestUnreachableError("The app couldn't reach Pinterest: timed out")


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """Signed in to both, shadow posting from the week's Monday, the pin's board in both."""
    edit_listing(workspace_root, etsy={"title": "Vintage Hiking Tee"})
    world = pin_world(workspace_root, monkeypatch)
    world.now = T0
    for environment in Environment:
        sign_in(world.workspace, environment)
    shadow = f"api:\n  sandbox_shadow:\n    start: {WEEK.isoformat()}\n"
    (world.workspace.root / "pinterest.yaml").write_bytes(shadow.encode())
    world.own_board(board_id=HIKING)
    world.sandbox.put_board(ApiBoard(id=TWIN, name="Sandbox · Hiking Shirts"))
    done = Readback(on=WEEK, sent_at=T0, done_at=T0)
    values = {"status": "running", "thread_id": THREAD, "created_at": T0, "slots": (T0,)}
    world.store.put_week(PinWeek(id=WEEK, readback=done, **values))
    return world


def _pin(world: PinWorld) -> Pin:
    file = f".state/pinterest/{WEEK}/media/{WEEK}-1.jpg"
    path = world.workspace.root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8 a made-up picture")
    media = {"file": file, "render": "done"}
    pin = make_pin(1, slot_at=T0, status="approved", approved_at=T0, link=LINK, media=media)
    world.store.put_pin(pin)
    return pin


def _connection(world: PinWorld) -> PinterestConnection:
    connection: PinterestConnection = world.client.app.state.services.pinterest_connection  # type: ignore[attr-defined]  # -- TestClient types app as ASGIApp
    return connection


@dataclass
class Side:
    """One place pins are made, and what there is on record of the one pin."""

    world: PinWorld
    environment: Environment
    pin: Pin

    @property
    def is_sandbox(self) -> bool:
        return self.environment is Environment.SANDBOX

    @property
    def api(self) -> FakePinterest:
        return self.world.sandbox if self.is_sandbox else self.world.api

    def _clock(self) -> datetime:
        return self.world.now

    def _route(self) -> CreateRoute:
        workspace, connection = self.world.workspace, _connection(self.world)
        if self.is_sandbox:
            client = connection.client(Environment.SANDBOX)
            return SandboxCreate(workspace, client, clock=self._clock)
        return ProductionCreate(workspace, connection, clock=self._clock)

    def create(self) -> str | None:
        """Why Pinterest refused it, whether that was recorded or raised."""
        try:
            outcome = create(self._route(), lambda: self.pin, clock=self._clock)
        except PinterestError as exc:
            return str(exc)
        return outcome.why if isinstance(outcome, Failed) else None

    def settle(self, after: timedelta) -> None:
        self.world.now = T0 + after
        settle(self._route(), clock=self._clock)

    def open(self) -> Attempt | None:
        return PostingLedger(self.world.workspace).on(self.environment, self.pin.id)

    def made(self) -> list[str]:
        """Pinterest's id of the pin, once the app has it on record."""
        if self.is_sandbox:
            return sorted(self.world.store.sandbox_copy_ids())
        return sorted(self.world.store.pinterest_ids())

    def listed(self) -> list[str]:
        return [pin.id for pin in self.api.own_pins()]


@pytest.fixture(params=list(Environment), ids=lambda environment: environment.value)
def side(world: PinWorld, request: pytest.FixtureRequest) -> Iterator[Side]:
    connection = _connection(world)
    connection.clock = lambda: world.now
    yield Side(world, request.param, _pin(world))
    connection.clock = utc_now


def test_an_answered_create_is_on_record(side: Side) -> None:
    assert side.create() is None

    assert len(side.listed()) == 1
    assert (side.made(), side.open()) == (side.listed(), None)


def test_a_refused_create_leaves_the_pin_free(side: Side) -> None:
    side.api.fail(REFUSED, on="create_pin")

    assert side.create() == str(REFUSED)

    assert (side.made(), side.open()) == ([], None)
    # Only a copy's refusal is kept: of a live post the seller hears at once.
    kept = [(test.status, test.error) for test in side.world.store.sandbox_tests(side.pin.id)]
    assert kept == ([("failed", str(REFUSED))] if side.is_sandbox else [])


def test_a_create_with_no_answer_is_found(side: Side) -> None:
    side.api.fail(LOST, on="create_pin", after=True)
    assert side.create() == str(LOST)
    attempt = side.open()
    assert attempt is not None
    assert attempt.unanswered == str(LOST)

    side.settle(11 * MINUTE)

    assert len(side.listed()) == 1
    assert (side.made(), side.open()) == (side.listed(), None)


def test_none_of_several_is_taken_for_a_create_with_no_answer(side: Side) -> None:
    side.api.fail(LOST, on="create_pin", after=True)
    side.create()
    board = TWIN if side.is_sandbox else HIKING
    side.api.put_pin(published(side.pin, "102", board, created_at=T0 + SECOND))

    side.settle(11 * MINUTE)

    assert (side.made(), side.api.creates) == ([], ["create_pin"])
    attempt = side.open()
    if side.is_sandbox:
        [test] = side.world.store.sandbox_tests(side.pin.id)
        assert (test.status, attempt) == ("uncertain", None)
    else:
        assert attempt is not None
        assert {candidate.id for candidate in attempt.candidates} == set(side.listed())


def test_a_create_with_no_answer_that_isn_t_listed(side: Side) -> None:
    """The sandbox takes a second try once two listings 30 seconds apart don't have it. The
    account takes none: the seller is asked after the first."""
    side.api.fail(LOST, on="create_pin")
    side.create()

    side.settle(11 * MINUTE)
    side.settle(11 * MINUTE + 29 * SECOND)
    attempt = side.open()
    assert attempt is not None
    assert (attempt.review is None) == side.is_sandbox
    side.settle(11 * MINUTE + 30 * SECOND)

    if side.is_sandbox:
        assert side.open() is None
        assert side.create() is None
        assert side.made() == side.listed() != []
    else:
        with pytest.raises(ClaimedError):
            side.create()
        assert (side.api.creates, side.made()) == (["create_pin"], [])


def test_no_call_to_pinterest_is_made_under_the_week_or_commit_lock(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    commit, committing, called = [0], PinterestConnection.committing, FakePinterest._called
    calls: list[tuple[str, bool]] = []

    @contextmanager
    def counted(connection: PinterestConnection, env: Environment, sign_in: int) -> Iterator[None]:
        with committing(connection, env, sign_in):
            commit[0] += 1
            try:
                yield
            finally:
                commit[0] -= 1

    def watched(api: FakePinterest, name: str) -> Exception | None:
        calls.append((f"{api.environment}:{name}", WEEK_LOCK.locked() or commit[0] > 0))
        return called(api, name)

    monkeypatch.setattr(PinterestConnection, "committing", counted)
    monkeypatch.setattr(FakePinterest, "_called", watched)
    pin = _pin(world)

    world.run(SHADOW_JOB, at=T0)
    world.api.clock = utc_now  # the route's
    world.api.fail(LOST, on="create_pin", after=True)
    lost = world.post(f"pins/{pin.id}/post-now")
    assert "still finding out" in lost.json()["detail"], lost.text
    world.run(at=datetime.now(UTC) + 11 * MINUTE)  # settles it

    assert [name for name, held in calls if held] == []
    assert {"sandbox:create_pin", "production:create_pin"} <= {name for name, _held in calls}
    assert world.pin(pin.id).status == "posted"
