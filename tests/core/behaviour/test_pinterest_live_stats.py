"""``LiveStats`` (D2, ADR-0082; technical design, *Stats*): the daily read of each posted
pin, the numbers in memory, and the cache file that outlives a restart for less than a day."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from etsy_listings.core import connections
from etsy_listings.core.application.pinterest.connection import (
    PinterestConnection,
    disconnect_workspace,
)
from etsy_listings.core.application.pinterest.live_stats import LiveStats
from etsy_listings.core.clients.pinterest import (
    ApiPin,
    Environment,
    PinDay,
    PinterestAuthError,
    PinterestError,
)
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.pinterest.model import PinWeek
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest import make_pin, record_sandbox
from tests.support.pinterest_stats import day, linked, sign_in

T0 = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)
"""Still Dec 29 in New York, but Pinterest's days are UTC."""
TODAY = date(2026, 12, 30)
WEEK = date(2026, 12, 21)


class RecordingPinterest(FakePinterest):
    """Notes when each pin's analytics were asked for, and runs ``during`` first."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[tuple[str, date, date]] = []
        self.during: Callable[[], None] = lambda: None

    def pin_analytics(self, pin_id: str, start: date, end: date) -> list[PinDay]:
        self.asked.append((pin_id, start, end))
        self.during()
        return super().pin_analytics(pin_id, start, end)


@dataclass
class World:
    workspace: Workspace
    now: datetime = T0
    api: RecordingPinterest = field(init=False)
    connection: PinterestConnection = field(init=False)
    live: LiveStats = field(init=False)

    def __post_init__(self) -> None:
        self.api = RecordingPinterest()
        self.connection = PinterestConnection(
            self.workspace,
            lambda _workspace, _environment: self.api,
            now=lambda: self.now,
            on_refresh=self._signed_in,
        )
        self.restart()

    def restart(self) -> None:
        self.live = LiveStats(self.workspace, self.connection, now=lambda: self.now)
        self.live.start()

    def _signed_in(self) -> None:
        self.live.refresh()

    def pin(self, n: int, slot: datetime | None = None, clicks: int = 1, **changes: object) -> None:
        store = PinterestStore(self.workspace)
        store.put_week(PinWeek(id=WEEK, status="running", created_at=T0))
        given = {"status": "posted", "pinterest_id": f"id-{n}", "slot_at": slot or T0}
        store.put_pin(make_pin(n, week=WEEK, **(given | changes)))
        self.api.put_pin(ApiPin(id=f"id-{n}"), [day(TODAY, clicks)])

    def clicks(self) -> dict[str, int] | None:
        held = self.live.numbers()
        if held is None:
            return None
        return {pin: sum(d.outbound_clicks for d in days) for pin, days in held.pins.items()}

    @property
    def file(self) -> Path:
        return self.workspace.pinterest_stats_file()


@pytest.fixture
def world(workspace_root: Path) -> World:
    workspace = Workspace.discover(root_override=workspace_root)
    sign_in(workspace, at=T0)
    linked(workspace)
    world = World(workspace)
    for n in (1, 2, 3):
        world.pin(n)
    return world


def test_the_read_asks_once_for_each_posted_pin_of_the_last_90_days(world: World) -> None:
    first = datetime(2026, 10, 2, tzinfo=UTC)
    world.pin(4, first)
    world.pin(5, first - timedelta(minutes=1))
    world.pin(6, status="scheduled")
    world.pin(7, pinterest_id=None)

    world.live.read_if_due()

    assert [pin for pin, _, _ in world.api.asked] == ["id-4", "id-1", "id-2", "id-3"]
    # Today and 89 days before it.
    assert {(start, end) for _, start, end in world.api.asked} == {(date(2026, 10, 2), TODAY)}


def test_the_read_never_asks_for_a_pin_made_in_the_sandbox(world: World) -> None:
    world.pin(1)
    world.pin(2)
    record_sandbox(world.workspace, pins=["id-2"])

    world.live.read_if_due()

    asked = [pin for pin, *_ in world.api.asked]
    assert "id-1" in asked
    assert "id-2" not in asked


def test_a_complete_read_replaces_the_numbers_and_the_file_once_a_day(world: World) -> None:
    world.live.read_if_due()
    assert world.clicks() == {"id-1": 1, "id-2": 1, "id-3": 1}
    first = world.file.read_bytes()

    world.pin(1, clicks=8)
    world.now += timedelta(hours=12)
    world.live.read_if_due()
    assert len(world.api.asked) == 3

    world.now += timedelta(hours=11, minutes=59)
    world.live.read_if_due()

    assert world.clicks() == {"id-1": 8, "id-2": 1, "id-3": 1}
    assert world.file.read_bytes() != first


@pytest.mark.parametrize("answered", [0, 2], ids=["failed", "partial"])
def test_a_read_cut_short_deletes_the_file_and_keeps_memory_under_a_day(
    world: World, answered: int
) -> None:
    world.live.read_if_due()
    world.now += timedelta(hours=23)
    calls = len(world.api.asked) + answered

    def fail_later() -> None:
        if len(world.api.asked) > calls:
            raise PinterestError("Pinterest refused the request with 503: busy", status=503)

    world.api.during = fail_later
    world.live.read_if_due()

    assert not world.file.exists()
    assert world.clicks() == {"id-1": 1, "id-2": 1, "id-3": 1}
    world.now += timedelta(hours=1)
    assert world.clicks() is None


def test_a_failed_read_says_why_and_tries_again_in_30_minutes(world: World) -> None:
    world.api.fail(PinterestError("Pinterest refused the request with 503: busy", status=503))
    world.live.read_if_due()
    assert (world.live.status().loading, world.live.status().error) == (
        False,
        "Pinterest refused the request with 503: busy",
    )

    world.now += timedelta(minutes=29)
    world.live.read_if_due()
    assert len(world.api.asked) == 1

    world.now += timedelta(minutes=1)
    world.live.read_if_due()
    assert world.clicks() == {"id-1": 1, "id-2": 1, "id-3": 1}
    assert world.live.status().error is None


def test_a_defect_in_the_read_backs_off_too_and_reaches_the_log(world: World) -> None:
    world.api.fail(KeyError("secret detail"))

    with pytest.raises(KeyError):
        world.live.read_if_due()
    world.live.read_if_due()

    assert len(world.api.asked) == 1
    assert "secret" not in (world.live.status().error or "")


def test_a_pin_deleted_on_pinterest_doesn_t_stop_the_read(world: World) -> None:
    PinterestStore(world.workspace).put_pin(
        make_pin(9, week=WEEK, status="posted", pinterest_id="gone", slot_at=T0)
    )

    world.live.read_if_due()

    assert world.clicks() == {"id-1": 1, "id-2": 1, "id-3": 1, "gone": 0}


def test_a_restart_loads_a_fresh_file_without_calling_pinterest(world: World) -> None:
    world.live.read_if_due()
    before = world.live.numbers()
    world.now += timedelta(hours=5)

    world.restart()
    world.live.read_if_due()

    assert world.live.numbers() == before
    assert len(world.api.asked) == 3


@pytest.mark.parametrize("stale", ["a day old", "unreadable"])
def test_a_stale_or_unreadable_file_is_deleted_at_startup(world: World, stale: str) -> None:
    world.live.read_if_due()
    if stale == "unreadable":
        world.file.write_bytes(b"{")
    else:
        world.now += timedelta(days=1)

    world.restart()

    assert not world.file.exists()
    assert world.live.status().loading is True


def test_the_minute_check_drops_numbers_a_day_old_and_their_file(world: World) -> None:
    world.live.read_if_due()

    world.now += timedelta(hours=23, minutes=59)
    world.live.expire()
    assert world.file.exists()

    world.now += timedelta(minutes=1)
    world.live.expire()
    assert (world.file.exists(), world.live.numbers()) == (False, None)


def test_the_minute_check_forgets_once_the_sign_in_is_gone(world: World) -> None:
    world.live.read_if_due()
    connections.pinterest_tokens_file(world.workspace.root, Environment.PRODUCTION).unlink()

    world.live.expire()

    assert (world.file.exists(), world.live.numbers()) == (False, None)
    status = world.live.status()
    assert (status.connected, status.loading) == (False, False)


def test_forget_empties_memory_and_ends_a_read_under_way(world: World) -> None:
    world.live.read_if_due()
    world.live.forget()
    assert (world.file.exists(), world.live.numbers()) == (False, None)

    asked = len(world.api.asked)

    def disconnect() -> None:
        disconnect_workspace(world.workspace, now=world.now)
        world.live.forget()

    world.api.during = disconnect
    world.live.read_if_due()

    assert len(world.api.asked) == asked + 1
    assert (world.file.exists(), world.live.numbers()) == (False, None)


def _sign_in_again(world: World) -> None:
    """In the CLI, whose word to the server may never come."""
    sign_in(world.workspace, at=world.now)
    linked(world.workspace)


@pytest.mark.parametrize("told", [True, False])
@pytest.mark.parametrize("answered", [1, 2])
def test_a_new_sign_in_keeps_nothing_of_a_read_under_way(
    world: World, *, told: bool, answered: int
) -> None:
    def signs_in() -> None:
        if len(world.api.asked) == answered:
            for n in (1, 2, 3):
                world.pin(n, clicks=35)
            _sign_in_again(world)
            if told:
                world.connection.refresh()
                linked(world.workspace)

    world.api.during = signs_in
    world.live.read_if_due()
    assert (world.live.numbers(), world.file.exists()) == (None, False)

    world.live.read_if_due()

    assert _asked(world)[answered:] == ["id-1", "id-2", "id-3"]
    assert world.clicks() == {"id-1": 35, "id-2": 35, "id-3": 35}


def test_a_new_sign_in_drops_a_read_cut_short_and_the_numbers_held(world: World) -> None:
    world.live.read_if_due()
    before = world.file.read_bytes()
    _sign_in_again(world)
    assert world.live.numbers() is None
    # Nor does a server that starts then take the file.
    world.file.write_bytes(before)
    world.restart()
    assert (world.live.numbers(), world.file.exists()) == (None, False)

    _busy_after(world, 5)
    world.live.read_if_due()
    _sign_in_again(world)
    world.api.during = lambda: None
    world.now += timedelta(minutes=30)
    world.live.read_if_due()

    assert _asked(world)[-3:] == ["id-1", "id-2", "id-3"]
    assert world.live.complete() is not None


def test_a_failure_of_the_sign_in_before_doesn_t_hold_up_the_new_one(world: World) -> None:
    def fails() -> None:
        _sign_in_again(world)
        raise PinterestError("Pinterest refused the request with 400", status=400)

    world.api.during = fails
    world.live.read_if_due()
    world.api.during = lambda: None

    assert world.live.status().error is None
    world.live.read_if_due()
    assert world.clicks() == {"id-1": 1, "id-2": 1, "id-3": 1}


def test_a_stopping_server_ends_the_read_and_leaves_no_file(world: World) -> None:
    world.api.during = world.live.stop

    world.live.read_if_due()

    assert len(world.api.asked) == 1
    assert (world.file.exists(), world.live.numbers()) == (False, None)


def test_loading_lasts_until_the_first_read_ends(world: World) -> None:
    seen: list[bool] = []
    world.api.during = lambda: seen.append(world.live.status().loading)
    assert world.live.status().loading is True

    world.live.read_if_due()

    assert seen == [True, True, True]
    status = world.live.status()
    assert (status.loading, status.read_at, status.pins) == (False, T0, 3)


def test_nothing_is_read_while_pinterest_needs_the_seller_and_auth_starts_a_read(
    world: World,
) -> None:
    world.api.fail(PinterestAuthError(Environment.PRODUCTION, "Expired"))
    world.live.read_if_due()
    world.now += timedelta(hours=1)
    world.live.read_if_due()
    assert len(world.api.asked) == 1
    assert (world.live.status().connected, world.live.status().loading) == (False, False)

    sign_in(world.workspace, at=world.now)
    world.connection.refresh()
    assert world.live.status().loading is True
    world.live.read_if_due()

    assert world.clicks() == {"id-1": 1, "id-2": 1, "id-3": 1}


def _asked(world: World) -> list[str]:
    return [pin for pin, *_ in world.api.asked]


def _busy_after(world: World, answered: int) -> None:
    def busy() -> None:
        if len(world.api.asked) > answered:
            raise PinterestError("Pinterest refused the request with 503: busy", status=503)

    world.api.during = busy


def test_a_read_cut_short_goes_on_where_it_stopped(world: World) -> None:
    _busy_after(world, 2)
    world.live.read_if_due()
    assert world.clicks() is None

    world.api.during = lambda: None
    world.now += timedelta(minutes=30)
    world.live.read_if_due()

    assert _asked(world) == ["id-1", "id-2", "id-3", "id-3"]
    assert world.clicks() == {"id-1": 1, "id-2": 1, "id-3": 1}
    # The first numbers are the oldest, and none may be kept over a day.
    assert world.live.status().read_at == T0


def test_a_read_cut_short_yesterday_starts_again(world: World) -> None:
    world.now = T0.replace(hour=23, minute=50)
    _busy_after(world, 2)
    world.live.read_if_due()

    world.api.during = lambda: None
    world.now += timedelta(minutes=30)
    world.live.read_if_due()

    assert _asked(world)[3:] == ["id-1", "id-2", "id-3"]


def test_a_pin_whose_id_turns_up_later_is_added_to_the_numbers_held(world: World) -> None:
    world.live.read_if_due()
    read = world.live.complete()
    world.pin(4, T0 - timedelta(days=36), clicks=9)
    assert (read, world.live.complete()) == (world.live.numbers(), None)

    world.now += timedelta(hours=1)
    world.live.read_if_due()
    world.live.read_if_due()

    assert _asked(world)[3:] == ["id-4"]
    assert world.clicks() == {"id-1": 1, "id-2": 1, "id-3": 1, "id-4": 9}
    assert world.live.complete() == world.live.numbers()
    assert world.live.status().read_at == T0
    world.restart()
    assert world.clicks() is not None


def test_a_pin_posted_after_the_read_waits_for_tomorrow_s(world: World) -> None:
    world.live.read_if_due()

    world.now += timedelta(hours=22)
    world.pin(4, world.now)
    world.live.read_if_due()

    assert len(world.api.asked) == 3
    assert world.live.complete() is not None


def test_no_number_is_kept_when_the_temporary_file_of_a_write_is_left_over(world: World) -> None:
    world.live.read_if_due()
    leftover = world.file.with_name(f".{world.file.name}.k3j2a9.tmp")
    leftover.write_bytes(world.file.read_bytes())

    world.live.forget()

    assert not world.file.exists()
    assert not leftover.exists()
