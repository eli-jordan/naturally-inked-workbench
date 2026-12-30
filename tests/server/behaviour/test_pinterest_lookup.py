"""One look at Pinterest per run (pinterest-architecture technical design, *PR 5: one lookup*):
how often each environment is listed, in which order, and what a listing may be used for
(:class:`~tests.support.pinterest.PinWorld`)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.application.pinterest import connection as pinterest_connection
from etsy_listings.core.application.pinterest.checks import check_published
from etsy_listings.core.application.pinterest.connection import disconnect_workspace
from etsy_listings.core.application.pinterest.jobs import (
    SHADOW_JOB,
    STATS_JOB,
    TURNS_JOB,
    PinterestPushes,
)
from etsy_listings.core.application.pinterest.post_now import settle_posts
from etsy_listings.core.application.pinterest.sandbox import make_copy, settle_copies
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    Environment,
    PinterestSignedOutError,
    PinterestUnreachableError,
)
from etsy_listings.core.clients.pinterest.fakes import FakePinterest
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.matching import Found, Sought
from etsy_listings.core.pinterest.model import Candidate, Dispatch, Pin, PinWeek, Readback
from etsy_listings.core.push.devices import DeviceStore
from etsy_listings.core.workspace.sqlite import state_db

from tests.support.builders import edit_listing
from tests.support.pinterest import WEEK, PinWorld, evening, make_pin, pin_world, published
from tests.support.pinterest_stats import sign_in
from tests.support.t3 import THREAD

T0 = evening(WEEK).astimezone(UTC)
SECOND, MINUTE, HOUR = timedelta(seconds=1), timedelta(minutes=1), timedelta(hours=1)
MONDAY_9AM = datetime.combine(WEEK, time(9)).astimezone()
LINK = "https://naturallyinkedstudio.etsy.com/listing/4630158848"
HIKING, TRAIL, TWIN = "b-1", "b-2", "sb-1"
LOST = PinterestUnreachableError("The app couldn't reach Pinterest: timed out")


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """Signed in to both, shadow posting from the week's Monday, the pin's board in both."""
    edit_listing(workspace_root, etsy={"title": "Vintage Hiking Tee"})
    world = pin_world(workspace_root, monkeypatch)
    for environment in Environment:
        sign_in(world.workspace, environment)
    shadow = f"api:\n  sandbox_shadow:\n    start: {WEEK.isoformat()}\n"
    (world.workspace.root / "pinterest.yaml").write_bytes(shadow.encode())
    world.own_board(board_id=HIKING)
    world.sandbox.put_board(ApiBoard(id=TWIN, name="Sandbox · Hiking Shirts"))
    _week(world, readback=Readback(on=WEEK, sent_at=T0, done_at=T0))
    return world


def _week(world: PinWorld, **given: Any) -> None:
    values = {"status": "running", "thread_id": THREAD, "created_at": T0, "slots": (T0,), **given}
    world.store.put_week(PinWeek(id=WEEK, **values))


def _pin(world: PinWorld, n: int = 1, **changes: Any) -> Pin:
    file = f".state/pinterest/{WEEK}/media/{WEEK}-{n}.jpg"
    path = world.workspace.root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8 a made-up picture")
    media = {"file": file, "render": "done"}
    given = {"slot_at": T0, "status": "scheduled", "link": LINK, "media": media}
    pin = make_pin(n, **(given | changes))
    world.store.put_pin(pin)
    return pin


def _listings(api: FakePinterest) -> dict[str, int]:
    """How often ``api`` was listed since the last time this was asked."""
    counted = Counter(name for name in api.calls if name in ("pins", "boards"))
    api.calls.clear()
    return dict(counted)


# How often


def test_a_shadow_run_lists_the_sandbox_once(world: PinWorld) -> None:
    lost = _pin(world, 1)
    due = [_pin(world, n, slot_at=T0 + 11 * MINUTE) for n in range(2, 7)]
    world.sandbox.fail(LOST, on="create_pin", after=True)
    world.run(SHADOW_JOB, at=T0)
    world.sandbox.calls.clear()

    world.run(SHADOW_JOB, at=T0 + 11 * MINUTE)

    made = [test.status for pin in (lost, *due) for test in world.store.sandbox_tests(pin.id)]
    assert made == ["made"] * 6
    assert _listings(world.sandbox) == {"pins": 1, "boards": 1}
    # ADR-0082: the sandbox is listed after every create there.
    world.run(SHADOW_JOB, at=T0 + 12 * MINUTE)
    assert _listings(world.sandbox) == {"pins": 1, "boards": 1}
    world.run(SHADOW_JOB, at=T0 + 13 * MINUTE)
    assert _listings(world.sandbox) == {}


def test_a_turns_run_lists_the_account_once(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unanswered live post, a publish check and Monday's read-back."""
    monkeypatch.setattr(pinterest_connection, "STANDARD_ACCESS", True)
    _week(world)
    at = MONDAY_9AM
    lost = _pin(world, 1, status="approved", slot_at=at + 72 * HOUR)
    checked = _pin(world, 2, slot_at=at - MINUTE)
    unlinked = _pin(world, 3, slot_at=at - 72 * HOUR, status="posted")
    ledger = PostingLedger(world.workspace)
    attempt = ledger.attempt("post_now", Environment.PRODUCTION, lost, now=at - 11 * MINUTE)
    attempt = ledger.sending(attempt, now=at - 11 * MINUTE, board_id=HIKING)
    ledger.unanswered(attempt, str(LOST))
    world.api.put_pin(published(lost, "101", HIKING, created_at=at - 11 * MINUTE))
    for n, pin in ((102, checked), (103, unlinked)):
        world.api.put_pin(published(pin, str(n), HIKING))

    world.run(at=at)

    found = [world.pin(pin.id).verified_id for pin in (lost, checked, unlinked)]
    assert found == ["101", "102", "103"]
    assert world.week.readback is not None
    assert _listings(world.api) == {"pins": 1, "boards": 1}


def test_a_board_met_after_the_sandbox_was_read_has_it_read_again(world: PinWorld) -> None:
    """The one case of two: only a listing made after the board was seen tells whose it is."""
    pin = _pin(world, board="Trail Shirts", new_board=True)
    world.run(SHADOW_JOB, at=T0 - HOUR)  # which finds the account's boards settled
    world.run(at=T0 - HOUR)
    world.api.put_board(ApiBoard(id=TRAIL, name="Trail Shirts"))
    world.api.put_pin(published(pin, "101", TRAIL))
    (world.workspace.root / "pinterest.yaml").write_bytes(b"")
    world.sandbox.calls.clear()

    # The day is over, so the run reads the sandbox before it looks for the pin.
    world.run(at=T0 + 24 * HOUR)

    assert world.pin(pin.id).verified_id == "101"
    assert _listings(world.sandbox) == {"pins": 2, "boards": 2}


# In which order, and what counts


def _just_before(
    monkeypatch: pytest.MonkeyPatch, api: FakePinterest, name: str, then: Callable[[], object]
) -> None:
    """``then`` happens as the first call named ``name`` leaves."""
    called, waiting = FakePinterest._called, [then]

    def watched(self: FakePinterest, call: str) -> Exception | None:
        if self is api and call == name and waiting:
            waiting.pop()()
        return called(self, call)

    monkeypatch.setattr(FakePinterest, "_called", watched)


def test_the_account_is_listed_before_the_sandbox(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A board made in the sandbox between the two, by other means, and one just before."""
    _week(world)
    for environment in Environment:
        sign_in(world.workspace, environment)
    world.connection.refresh()
    made = ApiBoard(id="sb-8", name="Made before")
    _just_before(monkeypatch, world.api, "boards", lambda: world.sandbox.put_board(made))
    between = ApiBoard(id="sb-9", name="Made between")
    _just_before(monkeypatch, world.sandbox, "boards", lambda: world.sandbox.put_board(between))

    world.run(at=MONDAY_9AM)

    assert world.identity.own_board_names() == {HIKING: "Hiking Shirts"}
    assert [board.id for board in world.boards] == [HIKING]
    assert (_listings(world.api), _listings(world.sandbox)) == (
        {"boards": 1},
        {"boards": 1, "pins": 1},
    )


def test_a_look_begun_before_a_check_was_due_doesn_t_count(world: PinWorld) -> None:
    pin = _pin(world)
    world.now = T0 + 19 * SECOND
    lookup = world.lookup()
    lookup.production(since=T0 - 48 * HOUR)
    pushes = PinterestPushes(DeviceStore(world.workspace), world.sender)

    world.now = T0 + 21 * SECOND
    check_published(lookup, pushes)
    assert world.pin(pin.id).checks == 0
    check_published(world.lookup(), pushes)

    assert world.pin(pin.id).checks == 1


def test_two_looks_in_one_run_are_one_look(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.fail(LOST, on="create_pin")
    world.run(SHADOW_JOB, at=T0)
    world.connection.clock = lambda: world.now
    world.now = T0 + 10 * MINUTE
    run = world.lookup()

    settle_copies(run)
    world.now += MINUTE
    settle_copies(run)
    ledger = PostingLedger(world.workspace)
    assert ledger.on(Environment.SANDBOX, pin.id) is not None
    settle_copies(world.lookup())

    assert ledger.on(Environment.SANDBOX, pin.id) is None


def test_a_post_sent_after_the_account_was_listed_isn_t_judged_by_that_list(
    world: PinWorld,
) -> None:
    pin = _pin(world, status="approved")
    world.connection.clock = lambda: world.now
    world.now = T0
    run = world.lookup()
    run.production(since=T0 - HOUR)
    ledger = PostingLedger(world.workspace)
    attempt = ledger.attempt("post_now", Environment.PRODUCTION, pin, now=T0 + SECOND)
    ledger.unanswered(ledger.sending(attempt, now=T0 + SECOND, board_id=HIKING), str(LOST))

    def asked() -> str | None:
        on_record = ledger.on(Environment.PRODUCTION, pin.id)
        assert on_record is not None
        return on_record.review

    world.now = T0 + MINUTE
    settle_posts(run)
    assert asked() is None
    settle_posts(world.lookup())

    assert asked() is not None


def test_a_copy_made_meanwhile_has_the_sandbox_listed_again(world: PinWorld) -> None:
    pins = [_pin(world, n) for n in (1, 2)]
    world.connection.clock = lambda: world.now
    world.now = T0
    run = world.lookup()
    run.sandbox()
    make_copy(world.lookup(), pins[0], "post_now")  # another thread's
    world.sandbox.calls.clear()

    make_copy(run, pins[1], "shadow")
    assert _listings(world.sandbox) == {"pins": 1, "boards": 1}
    # Its own don't.
    make_copy(run, pins[1], "post_now")

    assert _listings(world.sandbox) == {}
    assert len(run.sandbox().pins()) == 3


def test_a_snapshot_saves_nothing_after_its_sign_in_ended(world: PinWorld) -> None:
    pin = _pin(world)
    world.api.put_pin(published(pin, "101", HIKING))
    world.now = T0 + MINUTE
    lookup = world.lookup()
    listed = lookup.look_for([pin])
    assert isinstance(listed.match_locked([Sought(pin)])[pin.id], Found)
    disconnect_workspace(world.workspace, now=T0)
    sign_in(world.workspace)

    with pytest.raises(PinterestSignedOutError), listed.committing():
        pass
    check_published(lookup, PinterestPushes(DeviceStore(world.workspace), world.sender))

    after = world.pin(pin.id)
    assert (after.status, after.pinterest_id, after.checks) == ("scheduled", None, 0)


def _nobody_can_tell(world: PinWorld) -> Pin:
    """Scheduled, and past its last publish check: Pinterest lists the pin but not its board."""
    pin = _pin(world, board="Trail Shirts", new_board=True)
    world.api.put_pin(published(pin, "101", "b-404"))
    for after in (20 * SECOND, MINUTE, 10 * MINUTE, 30 * MINUTE, HOUR, 2 * HOUR):
        world.run(at=T0 + after)
    return pin


@pytest.mark.parametrize("first", [TURNS_JOB, STATS_JOB])
def test_a_pin_waits_on_one_clock(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    monkeypatch.setattr(world.live, "_now", lambda: world.now)
    _nobody_can_tell(world)
    world.run(STATS_JOB)  # the one look for each sign-in
    _listings(world.api)
    jobs = sorted((TURNS_JOB, STATS_JOB), key=lambda job: job != first)

    looked: list[int] = []
    for minutes in range(1, 80):
        for job in jobs:
            world.run(job, at=T0 + 2 * HOUR + minutes * MINUTE)
        looked += [minutes] * _listings(world.api).get("pins", 0)

    assert looked == [10, 30, 70]


def test_the_seller_is_asked_which_of_several_a_scheduled_pin_is(world: PinWorld) -> None:
    """Looking for it again never puts older candidates back."""
    sent = Dispatch(sent_at=T0, board_id=HIKING, candidates=(Candidate(id="99"),))
    pin = _pin(world, dispatch=sent, checks=5)
    for found in ("102", "103"):
        world.api.put_pin(published(pin, found, HIKING))

    world.run(at=T0 + 2 * HOUR)

    [week] = world.get("weeks")
    shown = week["slots"][0]["pin"]
    assert [each["id"] for each in shown["candidates"]] == ["102", "103"]
    assert (shown["state"], shown["error"], week["didnt_post"]) == ("uncertain", None, 0)
    assert world.pushes == []
    world.api.put_pin(published(pin, "104", HIKING))
    again = world.post(f"pins/{pin.id}/check").json()
    assert [each["id"] for each in again["candidates"]] == ["102", "103", "104"]


def test_a_disconnect_leaves_no_id_of_pinterest_s_in_a_look(world: PinWorld) -> None:
    pin = _nobody_can_tell(world)
    posted = _pin(world, 2, status="posted", pinterest_id="102", id_verified=False)
    world.run(STATS_JOB)
    assert [world.pin(each.id).look_again is None for each in (pin, posted)] == [False, False]

    disconnect_workspace(world.workspace, now=T0)

    db = state_db(world.workspace)
    looks = db.rows("SELECT json_extract(payload_json, '$.look_again') FROM pinterest_pins")
    kept = [json.loads(look) for (look,) in looks]
    fields = {"reason", "looks", "retry_at", "sandbox_signed_in", "sign_in", "went_up_on"}
    assert [set(look) for look in kept] == [fields] * 2
    assert not {"101", "102"} & {str(value) for look in kept for value in look.values()}
    [(inventory,)] = db.rows("SELECT payload_json FROM kv_state WHERE key = 'pinterest_inventory'")
    assert "looks" not in json.loads(inventory)
