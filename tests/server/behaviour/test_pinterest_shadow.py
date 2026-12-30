"""Shadow posting (D5, ADR-0082; technical design, *Shadow posting*, *Making a pin*): for the days
``pinterest.yaml`` gives, the ``pinterest_shadow`` job makes each approved pin in Pinterest's
sandbox too, at its slot time or as soon after as it can, and nothing the app shows or counts of
the real pins moves
(:class:`~tests.support.pinterest.PinWorld`)."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.application.pinterest import live_stats, sandbox, shadow
from etsy_listings.core.application.pinterest.connection import disconnect_workspace
from etsy_listings.core.application.pinterest.live_stats import LiveStats
from etsy_listings.core.application.pinterest.trial import trial_clean_days
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    ApiPin,
    Environment,
    NewBoard,
    NewPin,
    PinterestAuthError,
    PinterestError,
    PinterestRateLimitedError,
    PinterestUnreachableError,
)
from etsy_listings.core.pinterest.clean_days import CleanDays
from etsy_listings.core.pinterest.ledger import Claim, PostingLedger
from etsy_listings.core.pinterest.model import (
    Board,
    Pin,
    PinWeek,
    Readback,
    SandboxTest,
    ShadowCopy,
)
from etsy_listings.core.workspace.sqlite import state_db

from tests.support.builders import edit_listing
from tests.support.pinterest import (
    WEEK,
    PinWorld,
    evening,
    make_pin,
    pin_world,
    published,
    sandbox_test,
)
from tests.support.pinterest_stats import day, hold, sign_in
from tests.support.t3 import THREAD

T0 = evening(WEEK).astimezone(UTC)
SECOND, MINUTE, HOUR = timedelta(seconds=1), timedelta(minutes=1), timedelta(hours=1)
LINK = "https://naturallyinkedstudio.etsy.com/listing/4630158848"
HIKING, TRAIL = "b-1", "b-2"
TRAILS = {"board": "Trail Shirts", "new_board": True}
JPEG = b"\xff\xd8 a made-up picture"


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """Signed in to both, shadow posting from the week's Monday, the account's one board known."""
    edit_listing(workspace_root, etsy={"title": "Vintage Hiking Tee"})
    world = pin_world(workspace_root, monkeypatch)
    for environment in Environment:
        sign_in(world.workspace, environment)
    _shadow(world, WEEK)
    world.api.put_board(ApiBoard(id=HIKING, name="Hiking Shirts"))
    world.store.put_board(Board(name="Hiking Shirts", id=HIKING))
    world.store.put_own_boards({HIKING: "Hiking Shirts"}, now=T0)
    done = Readback(on=WEEK, sent_at=T0, done_at=T0)
    slots = (T0, T0 + 8 * HOUR)
    values = {"status": "running", "thread_id": THREAD, "created_at": T0, "slots": slots}
    world.store.put_week(PinWeek(id=WEEK, readback=done, **values))
    return world


def _shadow(world: PinWorld, start: date | None) -> None:
    value = "null" if start is None else start.isoformat()
    text = f"api:\n  sandbox_shadow:\n    start: {value}\n"
    (world.workspace.root / "pinterest.yaml").write_bytes(text.encode())


def _pin(world: PinWorld, n: int = 1, **changes: Any) -> Pin:
    file = f".state/pinterest/{WEEK}/media/{WEEK}-{n}.jpg"
    path = world.workspace.root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(JPEG)
    media = {"file": file, "render": "done"}
    given = {"slot_at": T0, "status": "scheduled", "link": LINK, "media": media}
    pin = make_pin(n, **(given | changes))
    world.store.put_pin(pin)
    return pin


def _tests(world: PinWorld, pin: Pin) -> list[SandboxTest]:
    return world.store.sandbox_tests(pin.id)


def _test(world: PinWorld, pin: Pin) -> SandboxTest:
    [test] = _tests(world, pin)
    return test


def _copies(world: PinWorld) -> list[ShadowCopy]:
    return PostingLedger(world.workspace).copies()


def _copy(world: PinWorld, pin: Pin) -> ShadowCopy:
    return next(copy for copy in _copies(world) if copy.pin.id == pin.id)


# When, and which pins


def test_a_pin_is_made_in_the_sandbox_once_at_its_time(world: PinWorld) -> None:
    pin = _pin(world)

    world.run(at=T0 - SECOND)
    assert (_tests(world, pin), world.sandbox.creates) == ([], [])
    for later in (timedelta(), MINUTE, 30 * MINUTE):
        world.run(at=T0 + later)

    test = _test(world, pin)
    assert (test.id, test.kind, test.status, test.created_at) == (
        f"{pin.id}-1",
        "shadow",
        "made",
        T0,
    )
    assert world.sandbox.creates == ["create_board", "create_pin"]
    assert test.sandbox_pin_id is not None
    sent = world.sandbox.sent[test.sandbox_pin_id]
    assert (sent.title, sent.link) == (pin.title, LINK)
    assert sent.alt_text == "Plain mockup of the Vintage Hiking Tee"
    assert base64.b64decode(sent.media_source.data) == JPEG
    # What went, without its picture.
    assert test.sent == sent.model_dump(exclude={"media_source"})
    assert world.pin(pin.id).status == "scheduled"
    assert not {"create_board", "create_pin"} & set(world.api.calls)


@pytest.mark.parametrize("status", ["pending", "skipped", "dropped"])
def test_a_pin_that_wasn_t_approved_isn_t_made(world: PinWorld, status: str) -> None:
    _pin(world, status=status, slot_at=T0 + 3 * HOUR)

    world.run(at=T0 + 3 * HOUR)

    assert world.sandbox.creates == []


@pytest.mark.parametrize(
    ("start", "made"),
    [
        (WEEK + timedelta(days=1), False),
        (WEEK, True),
        (WEEK - timedelta(days=13), True),
        (WEEK - timedelta(days=14), False),
        (None, False),
    ],
    ids=["before", "first day", "last day", "after", "off"],
)
def test_only_pins_of_the_window_s_days_are_made(
    world: PinWorld, start: date | None, *, made: bool
) -> None:
    _shadow(world, start)
    pin = _pin(world)

    world.run(at=T0)

    assert bool(_tests(world, pin)) is made


# Boards


def test_a_new_board_is_made_in_the_sandbox_once_and_used_again(world: PinWorld) -> None:
    pins = [_pin(world, 1, **TRAILS), _pin(world, 2, **TRAILS)]
    later = _pin(world, 3, slot_at=T0 + 8 * HOUR, **TRAILS)

    world.run(at=T0)
    world.run(at=T0 + 8 * HOUR)

    assert [_test(world, pin).status for pin in (*pins, later)] == ["made"] * 3
    assert world.sandbox.creates.count("create_board") == 1
    [board] = world.sandbox.boards()
    assert board.name == "Sandbox · Trail Shirts"
    assert board.id == world.store.sandbox_board("Trail Shirts")
    assert {sent.board_id for sent in world.sandbox.sent.values()} == {board.id}
    assert _test(world, later).board == "Trail Shirts"


def test_two_boards_whose_long_names_start_alike_get_a_sandbox_board_each(world: PinWorld) -> None:
    long = "Hiking and Camping Shirts for the Whole Family"
    pins = [_pin(world, n, board=f"{long} {n}", new_board=True) for n in (1, 2)]

    world.run(at=T0)

    boards = {board.id: board.name for board in world.sandbox.boards()}
    assert len(set(boards.values())) == 2
    assert all(len(name) <= 50 for name in boards.values())
    assert [world.store.sandbox_board(pin.board) for pin in pins] == [
        sent.board_id for sent in world.sandbox.sent.values()
    ]


def test_a_sandbox_board_named_as_the_account_s_is_left_out_and_not_used_again(
    world: PinWorld,
) -> None:
    """As earlier versions made them, in development workspaces only."""
    world.store.put_sandbox_board("Hiking Shirts", "sb-9", now=T0)
    world.sandbox.put_board(ApiBoard(id="sb-9", name="Hiking Shirts"))
    pin = _pin(world)

    world.run(at=T0)

    boards = {board.id: board.name for board in world.sandbox.boards()}
    [sent] = world.sandbox.sent.values()
    assert boards[sent.board_id] == "Sandbox · Hiking Shirts"
    assert _test(world, pin).status == "made"
    assert world.store.own_boards() == {HIKING: "Hiking Shirts"}


def test_a_board_is_on_record_even_when_its_pin_is_refused(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account's own list may have the board from now on."""
    pin = _pin(world, **TRAILS)
    made = world.sandbox.create_board

    def then_refuse(board: NewBoard) -> ApiBoard:
        answer = made(board)
        world.sandbox.fail(PinterestError("Pinterest refused it: title", status=400))
        return answer

    monkeypatch.setattr(world.sandbox, "create_board", then_refuse)

    world.run(at=T0)

    assert _test(world, pin).status == "failed"
    assert world.store.sandbox_board_ids() == {b.id for b in world.sandbox.boards()} != set()


# What isn't made


def test_a_slideshow_is_skipped(world: PinWorld) -> None:
    pin = _pin(world, pattern="video")

    world.run(at=T0)
    world.run(at=T0 + MINUTE)

    test = _test(world, pin)
    assert (test.status, test.error) == ("skipped", "Videos can't go in the sandbox")
    assert world.sandbox.creates == []


def test_a_refusal_is_kept_and_not_tried_again(world: PinWorld) -> None:
    refused, other = _pin(world, 1), _pin(world, 2)
    no = PinterestError("Pinterest refused it: board name too long", status=400)
    world.sandbox.fail(no, on="create_board")

    world.run(at=T0)
    world.run(at=T0 + MINUTE)

    test = _test(world, refused)
    assert (test.status, test.sandbox_pin_id) == ("failed", None)
    assert test.error == "Pinterest refused it: board name too long"
    assert _test(world, other).status == "made"


def test_a_pin_whose_picture_is_gone_fails(world: PinWorld) -> None:
    pin = _pin(world, media={"file": ".state/pinterest/gone.jpg", "render": "done"})

    world.run(at=T0)

    assert (_test(world, pin).status, _test(world, pin).error) == (
        "failed",
        "the pin's picture isn't on this PC",
    )
    assert world.sandbox.creates == []


def test_a_pin_waits_while_the_sandbox_needs_a_sign_in(world: PinWorld) -> None:
    pin = _pin(world)
    expired = PinterestAuthError(Environment.SANDBOX, "Expired")
    world.sandbox.fail(expired, on="create_board")

    world.run(at=T0)  # refused, and recorded
    world.run(at=T0 + 26 * HOUR)
    assert (_tests(world, pin), world.sandbox.creates) == ([], ["create_board"])
    assert _copy(world, pin).missed == "The sandbox needed a sign-in"

    sign_in(world.workspace, Environment.SANDBOX)
    world.run(at=T0 + 27 * HOUR)
    assert (_test(world, pin).status, _test(world, pin).created_at) == ("made", T0 + 27 * HOUR)
    assert _copy(world, pin).missed == "The sandbox needed a sign-in"


NOT_DONE = [
    PinterestRateLimitedError("Pinterest is limiting the app's calls", status=429),
    PinterestUnreachableError("The app couldn't reach Pinterest: refused", sent=False),
]
UNKNOWN = [
    PinterestError("Pinterest is down", status=503),
    PinterestError("Pinterest sent an answer the app couldn't read"),
    PinterestUnreachableError("The app couldn't reach Pinterest: timed out"),
]
"""After these Pinterest may have done what was asked."""


@pytest.mark.parametrize("error", NOT_DONE, ids=["429", "no connection"])
def test_a_create_that_never_happened_is_tried_again_after_a_pause(
    world: PinWorld, error: PinterestError
) -> None:
    pin = _pin(world)
    world.sandbox.fail(error, on="create_board")

    for minutes in (0, 1, 9):
        world.run(at=T0 + minutes * MINUTE)
    assert (_tests(world, pin), world.sandbox.creates) == ([], ["create_board"])
    world.run(at=T0 + 10 * MINUTE)

    assert _test(world, pin).status == "made"
    copy = _copy(world, pin)
    assert (copy.state, copy.missed, copy.is_clean) == ("made", str(error), False)


@pytest.mark.parametrize("error", UNKNOWN, ids=["5xx", "unreadable", "timeout"])
def test_a_copy_made_without_an_answer_is_found_not_made_again(
    world: PinWorld, error: PinterestError
) -> None:
    pin = _pin(world)
    world.sandbox.fail(error, on="create_pin", after=True)

    for minutes in (0, 1, 10, 11):
        world.run(at=T0 + minutes * MINUTE)

    [made] = world.sandbox.own_pins()
    test = _test(world, pin)
    assert (test.status, test.sandbox_pin_id, test.created_at) == ("made", made.id, T0)
    assert world.sandbox.creates == ["create_board", "create_pin"]
    assert PostingLedger(world.workspace).claims(Environment.SANDBOX) == []


def test_a_copy_made_as_the_seller_disconnects_is_kept_out_by_its_id_alone(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = _pin(world)
    make = world.sandbox.create_pin

    def disconnected_meanwhile(sent: NewPin) -> ApiPin:
        made = make(sent)
        disconnect_workspace(world.workspace, now=T0)
        return made

    monkeypatch.setattr(world.sandbox, "create_pin", disconnected_meanwhile)
    world.run(at=T0)

    [made] = world.sandbox.own_pins()
    assert made.id in world.store.sandbox_pin_ids()
    assert _tests(world, pin) == []
    # Found again, not made twice, once the sandbox is signed in to.
    monkeypatch.setattr(world.sandbox, "create_pin", make)
    sign_in(world.workspace, Environment.SANDBOX)
    world.run(at=T0 + 10 * MINUTE)
    assert len(world.sandbox.own_pins()) == 1
    assert (_tests(world, pin), world.store.sandbox_copy_ids()) == ([], {made.id})


def test_a_long_wait_pinterest_asks_for_is_kept_through_a_restart(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.rate_limit(retry_at=T0 + 3 * HOUR)

    for later in (timedelta(), 11 * MINUTE, 3 * HOUR - MINUTE):
        world.run(at=T0 + later)
    assert (_tests(world, pin), world.sandbox.creates) == ([], [])
    world.run(at=T0 + 3 * HOUR)

    assert _test(world, pin).status == "made"


def test_a_board_made_without_an_answer_is_used_not_made_again(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.fail(UNKNOWN[2], on="create_board", after=True)

    for minutes in (0, 10):
        world.run(at=T0 + minutes * MINUTE)

    [board] = world.sandbox.own_boards()
    assert _test(world, pin).status == "made"
    assert world.sandbox.creates == ["create_board", "create_pin"]
    assert world.store.sandbox_board_ids() == {board.id}


def test_a_copy_that_was_never_made_is_tried_again_once_that_is_known(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.fail(UNKNOWN[2], on="create_pin")

    world.run(at=T0)
    world.run(at=T0 + 10 * MINUTE)
    # One listing without it isn't enough.
    assert world.sandbox.creates.count("create_pin") == 1
    world.run(at=T0 + 10 * MINUTE + 29 * SECOND)
    assert world.sandbox.creates.count("create_pin") == 1
    world.run(at=T0 + 11 * MINUTE)

    assert _test(world, pin).status == "made"
    assert len(world.sandbox.own_pins()) == 1


def test_a_copy_the_sandbox_lists_late_isn_t_made_twice(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = _pin(world)
    world.sandbox.fail(UNKNOWN[2], on="create_pin", after=True)
    world.run(at=T0)
    listed = world.sandbox.pins
    monkeypatch.setattr(world.sandbox, "pins", lambda **_: [])
    world.run(at=T0 + 10 * MINUTE)
    monkeypatch.setattr(world.sandbox, "pins", listed)
    world.run(at=T0 + 11 * MINUTE)

    [made] = world.sandbox.own_pins()
    assert _test(world, pin).sandbox_pin_id == made.id
    assert world.sandbox.creates.count("create_pin") == 1


def test_a_pin_like_it_from_before_isn_t_taken_for_the_copy(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.put_board(ApiBoard(id="sb-9", name="Sandbox · Hiking Shirts"))
    world.sandbox.put_pin(published(pin, "901", "sb-9", created_at=T0 - MINUTE))
    # Within the seconds the two clocks may differ by, but listed before the create left.
    world.sandbox.put_pin(published(pin, "902", "sb-9", created_at=T0 - SECOND))
    world.sandbox.fail(UNKNOWN[2], on="create_pin")

    world.run(at=T0)
    world.run(at=T0 + 10 * MINUTE)
    assert _tests(world, pin) == []
    world.run(at=T0 + 11 * MINUTE)

    assert _test(world, pin).sandbox_pin_id not in (None, "901", "902")
    assert world.sandbox.creates == ["create_pin", "create_pin"]


def test_several_pins_that_could_be_the_copy_leave_it_uncertain(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.put_board(ApiBoard(id="sb-9", name="Sandbox · Hiking Shirts"))
    world.sandbox.fail(UNKNOWN[2], on="create_pin", after=True)
    world.run(at=T0)
    world.sandbox.put_pin(published(pin, "901", "sb-9", created_at=T0 + MINUTE))

    for minutes in (10, 11, 40):
        world.run(at=T0 + minutes * MINUTE)

    test = _test(world, pin)
    assert (test.status, test.sandbox_pin_id) == ("uncertain", None)
    assert (_copy(world, pin).state, _copy(world, pin).is_clean) == ("uncertain", False)
    assert _shown(world)["status"] == "uncertain"
    assert world.sandbox.creates.count("create_pin") == 1


def test_a_copy_the_app_stopped_in_the_middle_of_is_looked_for_first(world: PinWorld) -> None:
    pin = _pin(world)
    ledger = PostingLedger(world.workspace)
    world.sandbox.put_board(ApiBoard(id="sb-9", name="Sandbox · Hiking Shirts"))
    claim = Claim(environment=Environment.SANDBOX, kind="shadow", pin=pin, claimed_at=T0)
    assert ledger.claim(claim.model_copy(update={"sent_at": T0, "board_id": "sb-9"}))
    world.sandbox.put_pin(published(pin, "901", "sb-9"))

    world.run(at=T0 + MINUTE)
    assert _tests(world, pin) == []
    world.run(at=T0 + 5 * MINUTE)

    assert _test(world, pin).sandbox_pin_id == "901"
    assert world.sandbox.creates == []


# Catching up


def test_slots_missed_while_the_app_was_off_are_caught_up_on_oldest_first(world: PinWorld) -> None:
    pins = [_pin(world, n, slot_at=T0 + n * HOUR, title=f"Shirt {n}") for n in range(1, 8)]
    now = T0 + 7 * HOUR

    world.run(at=now)
    titles = [sent.title for sent in world.sandbox.sent.values()]
    # The slot that has just come goes before the backlog.
    assert titles == ["Shirt 7", "Shirt 1", "Shirt 2", "Shirt 3", "Shirt 4"]
    world.run(at=now + MINUTE)

    assert [_test(world, pin).status for pin in pins] == ["made"] * 7
    assert [_copy(world, pin).is_clean for pin in pins] == [False] * 6 + [True]
    assert _test(world, pins[0]).slot_at == T0 + HOUR
    assert _test(world, pins[0]).created_at == now


def test_a_pin_too_late_for_the_csv_is_still_made(world: PinWorld) -> None:
    pin = _pin(world, status="approved", slot_at=T0 + HOUR)

    world.run(at=T0)
    assert world.pin(pin.id).status == "dropped"
    world.run(at=T0 + HOUR)

    assert _test(world, pin).status == "made"


def test_the_window_s_end_doesn_t_cancel_what_it_still_owes(world: PinWorld) -> None:
    pin = _pin(world)
    world.run(at=T0 - MINUTE)

    world.run(at=T0 + timedelta(days=20))

    assert _test(world, pin).status == "made"


def test_an_approval_withdrawn_before_a_late_copy_cancels_it(world: PinWorld) -> None:
    # Too lately approved for the CSV, which would hold it.
    pin = _pin(world, status="approved", slot_at=T0 + 4 * HOUR, approved_at=T0 - MINUTE)
    world.run(at=T0)
    assert _copy(world, pin).state == "waiting"

    world.store.put_pin(pin.model_copy(update={"status": "pending"}))
    world.run(at=T0 + 4 * HOUR)

    assert (_copies(world), world.sandbox.creates) == ([], [])


def test_a_copy_the_seller_already_made_isn_t_made_twice(world: PinWorld) -> None:
    same, changed = _pin(world, 1), _pin(world, 2, title="Before")
    for pin in (same, changed):
        sandbox.make_copy(world.workspace, world.sandbox, pin, "post_now", clock=lambda: T0 - HOUR)
    world.store.put_pin(changed.model_copy(update={"title": "After"}))

    world.run(at=T0)

    assert [test.kind for test in _tests(world, same)] == ["post_now"]
    assert [test.kind for test in _tests(world, changed)] == ["post_now", "shadow"]
    assert (_copy(world, same).by_hand, _copy(world, changed).by_hand) == (True, False)


def _posted_by_hand(world: PinWorld) -> Pin:
    """A pin whose copy the seller made, on the trial's record before its time."""
    pin = _pin(world, slot_at=T0 + HOUR, title="Before")
    sandbox.make_copy(world.workspace, world.sandbox, pin, "post_now", clock=lambda: T0 - HOUR)
    world.run(at=T0)
    assert _copy(world, pin).by_hand
    return pin


def test_a_pin_changed_after_the_seller_s_copy_is_owed_one_again(world: PinWorld) -> None:
    pin = _posted_by_hand(world)
    world.store.put_pin(pin.model_copy(update={"title": "After"}))

    world.run(at=T0 + HOUR)

    assert [test.kind for test in _tests(world, pin)] == ["post_now", "shadow"]
    assert [sent.title for sent in world.sandbox.sent.values()] == ["Before", "After"]
    assert (_copy(world, pin).by_hand, _copy(world, pin).is_clean) == (False, True)


def test_the_seller_s_copy_follows_the_pin_s_approval_and_time(world: PinWorld) -> None:
    pin = _posted_by_hand(world)

    world.store.put_pin(pin.model_copy(update={"slot_at": T0 + 2 * HOUR}))
    world.run(at=T0 + MINUTE)
    assert (_copy(world, pin).slot_at, _copy(world, pin).by_hand) == (T0 + 2 * HOUR, True)

    world.store.put_pin(pin.model_copy(update={"slot_at": T0 + timedelta(days=30)}))
    world.run(at=T0 + 2 * MINUTE)
    assert _copies(world) == []

    world.store.put_pin(pin)
    world.run(at=T0 + 3 * MINUTE)
    assert _copy(world, pin).by_hand
    world.store.put_pin(pin.model_copy(update={"status": "pending"}))
    world.run(at=T0 + 4 * MINUTE)
    assert _copies(world) == []
    # What the seller made stays on record.
    assert [test.kind for test in _tests(world, pin)] == ["post_now"]


def test_a_copy_by_hand_that_may_have_been_made_isn_t_made_again(world: PinWorld) -> None:
    """It stays for the seller to look at, and the day shows nothing of the app."""
    pin = _pin(world, status="approved", approved_at=T0)
    world.sandbox.put_board(ApiBoard(id="sb-9", name="Sandbox · Hiking Shirts"))
    world.sandbox.fail(UNKNOWN[2], on="create_pin", after=True)
    before = world.now = T0 - 20 * MINUTE
    with pytest.raises(PinterestError):
        sandbox.make_copy(world.workspace, world.sandbox, pin, "post_now", clock=lambda: before)
    world.sandbox.put_pin(published(pin, "901", "sb-9", created_at=before + MINUTE))

    for minutes in (-10, 0, 1):
        world.run(at=T0 + minutes * MINUTE)

    assert [(test.kind, test.status) for test in _tests(world, pin)] == [("post_now", "uncertain")]
    assert world.sandbox.creates.count("create_pin") == 1
    copy = _copy(world, pin)
    assert (copy.state, copy.by_hand, copy.is_clean) == ("uncertain", True, False)
    assert _trial(world, T0 + 12 * HOUR) == CleanDays(0, WEEK, "manual")


def _change_first(monkeypatch: pytest.MonkeyPatch, change: Callable[[], object]) -> None:
    """``change`` comes after the job picked a copy that is due and before it makes it."""
    make = shadow.make_copy

    def later(*args: Any, **options: Any) -> SandboxTest | None:
        change()
        return make(*args, **options)

    monkeypatch.setattr(shadow, "make_copy", later)


def test_a_copy_made_by_hand_meanwhile_isn_t_made_again(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = _pin(world)

    def by_hand() -> None:
        sandbox.make_copy(world.workspace, world.sandbox, pin, "post_now", clock=lambda: T0)

    _change_first(monkeypatch, by_hand)
    world.run(at=T0)

    assert [test.kind for test in _tests(world, pin)] == ["post_now"]
    assert world.sandbox.creates.count("create_pin") == 1
    assert _copy(world, pin).by_hand
    assert _trial(world, T0 + 12 * HOUR) == CleanDays(0, WEEK, "manual")


@pytest.mark.parametrize(
    ("changes", "made"),
    [
        ({"status": "pending"}, []),
        ({"slot_at": T0 + 6 * HOUR}, []),
        ({"title": "After"}, ["After"]),
    ],
    ids=["withdrawn", "moved", "reworded"],
)
def test_a_copy_is_of_the_pin_as_it_is_when_it_is_made(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any], made: list[str]
) -> None:
    pin = _pin(world, title="Before")
    changed = pin.model_copy(update=changes)
    _change_first(monkeypatch, lambda: world.store.put_pin(changed))

    world.run(at=T0)

    assert [sent.title for sent in world.sandbox.sent.values()] == made


def _trial(world: PinWorld, at: datetime) -> CleanDays:
    found = trial_clean_days(world.workspace, at)
    assert found is not None
    return found


def _days(world: PinWorld, slots: tuple[datetime, ...]) -> None:
    world.store.put_week(world.week.model_copy(update={"slots": slots}))


def test_a_day_counts_only_once_all_its_slots_have_passed(world: PinWorld) -> None:
    first, second = T0 - 4 * HOUR, T0
    slots = [first + timedelta(days=n) for n in range(3)] + [second + timedelta(days=2)]
    _days(world, tuple(slots))
    for n, slot in enumerate(slots, start=1):
        _pin(world, n, slot_at=slot)

    for slot in slots[:3]:
        world.run(at=slot)
    assert _trial(world, slots[2] + MINUTE).count == 2
    # The day's last copy comes late.
    world.run(at=slots[3] + HOUR)

    assert _trial(world, slots[3] + HOUR) == CleanDays(0, WEEK + timedelta(days=2), "broken")


def test_an_empty_last_slot_keeps_its_day_open_too(world: PinWorld) -> None:
    _days(world, (T0 - 4 * HOUR, T0))
    _pin(world, slot_at=T0 - 4 * HOUR)

    world.run(at=T0 - 4 * HOUR)

    assert _trial(world, T0 - HOUR) == CleanDays()
    assert _trial(world, T0) == CleanDays(1, WEEK, "clean")


def test_a_day_whose_first_try_was_refused_isn_t_clean(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.fail(PinterestAuthError(Environment.SANDBOX, "Expired"), on="create_pin")
    world.run(at=T0)
    sign_in(world.workspace, Environment.SANDBOX)
    world.run(at=T0 + 2 * MINUTE)

    assert (_test(world, pin).status, _copy(world, pin).is_clean) == ("made", False)
    assert _trial(world, T0 + HOUR).outcome == "broken"


def test_a_day_of_only_the_seller_s_copies_neither_counts_nor_breaks(world: PinWorld) -> None:
    _pin(world, 1, slot_at=T0 - timedelta(days=1))
    _shadow(world, WEEK - timedelta(days=1))
    world.run(at=T0 - timedelta(days=1))
    by_hand = _pin(world, 2)
    sandbox.make_copy(world.workspace, world.sandbox, by_hand, "post_now", clock=lambda: T0 - HOUR)

    world.run(at=T0)

    assert _trial(world, T0) == CleanDays(1, WEEK, "manual")


def test_three_posting_days_in_a_row_on_time_are_counted(world: PinWorld) -> None:
    for n in range(4):
        _pin(world, n + 1, slot_at=T0 + timedelta(days=n))
    assert world.get("connection")["shadow_clean_days"] is None

    # Two minutes late is on time; the second day is caught up on.
    for days, late in ((0, 2 * MINUTE), (1, 3 * HOUR), (2, timedelta()), (3, timedelta())):
        world.run(at=T0 + timedelta(days=days) + late)

    counted = [_trial(world, T0 + timedelta(days=n)).count for n in range(4)]
    assert counted == [1, 0, 1, 2]


def test_production_is_never_asked_to_make_a_test_copy(world: PinWorld) -> None:
    pin = _pin(world)

    with pytest.raises(ValueError, match="sandbox only"):
        sandbox.make_copy(world.workspace, world.api, pin, "post_now", clock=lambda: T0)

    assert (world.api.calls, _tests(world, pin)) == ([], [])


# Signing out and in again


def test_a_new_sign_in_uses_the_sandbox_s_boards_again(world: PinWorld) -> None:
    before = _pin(world, 1, **TRAILS)
    after = _pin(world, 2, slot_at=T0 + 8 * HOUR, **TRAILS)
    world.run(at=T0)

    disconnect_workspace(world.workspace, now=T0)
    for environment in Environment:
        sign_in(world.workspace, environment)
    world.run(at=T0 + MINUTE)
    assert world.sandbox.creates == ["create_board", "create_pin"]
    world.run(at=T0 + 8 * HOUR)

    assert world.sandbox.creates == ["create_board", "create_pin", "create_pin"]
    assert (_tests(world, before), _test(world, after).status) == ([], "made")


def test_a_pin_shows_nothing_of_a_copy_from_before_a_disconnect(world: PinWorld) -> None:
    _shadow(world, datetime.now(UTC).date() - timedelta(days=1))
    pin = _pin(world)
    for n, kind in enumerate(("shadow", "post_now"), start=1):
        made = sandbox_test(n, pin=pin.id, kind=kind, sandbox_pin_id=f"90{n}")
        world.store.put_sandbox_test(made)
    assert _shown(world) is not None

    disconnect_workspace(world.workspace, now=T0)
    assert _shown(world) is None

    world.run(at=T0)
    assert world.sandbox.creates == []
    sandbox.make_copy(world.workspace, world.sandbox, pin, "post_now", clock=lambda: T0)
    assert _shown(world)["status"] == "made"


def test_a_disconnect_leaves_nothing_of_pinterest_s_on_the_trial_s_record(world: PinWorld) -> None:
    pin = _pin(world, status="posted", pinterest_id="101", url="https://p/101")
    world.run(at=T0)
    assert _copy(world, pin).pin.pinterest_id is None

    disconnect_workspace(world.workspace, now=T0)

    rows = state_db(world.workspace).rows("SELECT payload_json FROM pinterest_shadow")
    assert rows
    assert not any("101" in payload for (payload,) in rows)


def test_a_copy_nobody_answered_for_keeps_only_its_id_after_a_disconnect(world: PinWorld) -> None:
    pin = _pin(world)
    world.sandbox.fail(UNKNOWN[2], on="create_pin", after=True)
    world.run(at=T0)
    disconnect_workspace(world.workspace, now=T0)
    for environment in Environment:
        sign_in(world.workspace, environment)

    world.run(at=T0 + 10 * MINUTE)

    [made] = world.sandbox.own_pins()
    kept = state_db(world.workspace).rows("SELECT payload_json FROM pinterest_sandbox")
    assert [json.loads(payload) for (payload,) in kept] == [{"sandbox_pin_id": made.id}]
    assert (_tests(world, pin), world.store.sandbox_copy_ids()) == ([], {made.id})
    assert PostingLedger(world.workspace).claims(Environment.SANDBOX) == []


# What it leaves alone


def test_nothing_of_the_real_pins_changes(world: PinWorld) -> None:
    pin = _pin(world, status="posted", pinterest_id="101")
    posted = _pin(world, 2, status="posted", pinterest_id="102", slot_at=T0 + 8 * HOUR)
    # A slot still to come keeps the week on the page.
    slots = (*world.week.slots, T0 + 72 * HOUR)
    world.store.put_week(world.week.model_copy(update={"slots": slots}))
    today = datetime.now(UTC).date()
    hold(world.workspace, world.live, {"101": [day(today, 1)], "102": [day(today, 4)]})

    def shown() -> tuple[Any, Any, list[Pin]]:
        [week] = world.get("weeks")
        for slot in week["slots"][:2]:
            slot["pin"].pop("sandbox")
        stats = world.get("stats", **{"from": today.isoformat(), "to": today.isoformat()})
        return week, stats, [world.pin(pin.id), world.pin(posted.id)]

    before = shown()
    world.sandbox.fail(PinterestError("Refused", status=400), on="create_board")
    for slot in (T0, T0 + 8 * HOUR):
        world.run(at=slot)

    assert [_test(world, each).status for each in (pin, posted)] == ["failed", "made"]
    assert shown() == before


def test_a_shadow_pin_in_the_account_s_own_list_is_never_taken_for_the_real_one(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One account serving both lists, as Pinterest's does (D4, D5)."""
    found, lost = _pin(world, 1, **TRAILS), _pin(world, 2, slot_at=T0 + 8 * HOUR, **TRAILS)

    world.run(at=T0)
    copy = _test(world, found).sandbox_pin_id
    assert copy in {pin.id for pin in world.api.pins()}
    world.run(at=T0 + 20 * SECOND)
    assert (world.pin(found.id).status, world.pin(found.id).pinterest_id) == ("scheduled", None)

    # The CSV's own board and pin arrive.
    world.api.put_board(ApiBoard(id=TRAIL, name="Trail Shirts"))
    world.api.put_pin(published(found, "101", TRAIL))
    world.run(at=T0 + MINUTE)
    assert (world.pin(found.id).status, world.pin(found.id).pinterest_id) == ("posted", "101")

    for later in (timedelta(), 20 * SECOND, MINUTE):
        world.run(at=T0 + 8 * HOUR + later)
    assert _test(world, lost).status == "made"
    monday = datetime.combine(WEEK + timedelta(weeks=1), time(9)).astimezone()
    world.run(at=monday)
    assert world.week.readback is not None
    assert world.week.readback.on == monday.date()
    assert (world.pin(lost.id).status, world.pin(lost.id).pinterest_id) == ("scheduled", None)
    assert {board.id for board in world.store.boards()} == {HIKING, TRAIL}

    monkeypatch.setattr(live_stats, "CALL_GAP_SECONDS", 0)
    services = world.client.app.state.services  # type: ignore[attr-defined]  # -- TestClient types app as ASGIApp
    live = LiveStats(world.workspace, services.pinterest_connection, now=lambda: monday)
    live.read_if_due()
    read = live.numbers()
    assert read is not None
    assert set(read.pins) == {"101"}


def test_a_copy_made_while_the_account_is_listed_isn_t_taken_for_the_real_one(
    world: PinWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = _pin(world)

    def listed(*, since: datetime | None = None) -> list[ApiPin]:
        world.store.put_sandbox_board("Sandbox · Hiking Shirts", "sb-1", now=T0)
        world.sandbox.put_board(ApiBoard(id="sb-1", name="Sandbox · Hiking Shirts"))
        return [published(pin, "901", "sb-1")]

    monkeypatch.setattr(world.api, "pins", listed)
    world.post(f"pins/{pin.id}/check")

    assert (world.pin(pin.id).status, world.pin(pin.id).pinterest_id) == ("scheduled", None)


# What the page is told


def _shown(world: PinWorld) -> Any:
    [week] = world.get("weeks")
    return week["slots"][0]["pin"]["sandbox"]


def test_a_pin_shows_its_latest_copy_while_the_window_is_open(world: PinWorld) -> None:
    today = datetime.now(UTC).date()
    _shadow(world, today - timedelta(days=1))
    pin = _pin(world)
    assert _shown(world) is None

    at = T0 + MINUTE
    world.store.put_sandbox_test(sandbox_test(1, pin=pin.id, created_at=T0))
    world.store.put_sandbox_test(
        sandbox_test(2, pin=pin.id, created_at=at, status="failed", error="No")
    )

    shown = _shown(world)
    assert (shown["status"], shown["error"]) == ("failed", "No")
    assert datetime.fromisoformat(shown["at"]) == at
    assert shown["late_minutes"] is None

    late = sandbox_test(3, pin=pin.id, created_at=T0 + 3 * HOUR, slot_at=T0)
    world.store.put_sandbox_test(late)
    assert _shown(world)["late_minutes"] == 180


@pytest.mark.parametrize(("kind", "shown"), [("shadow", False), ("post_now", True)])
def test_after_the_window_only_a_pin_the_seller_tested_shows_it(
    world: PinWorld, kind: str, *, shown: bool
) -> None:
    _shadow(world, date(2026, 1, 5))
    pin = _pin(world)
    world.store.put_sandbox_test(sandbox_test(1, pin=pin.id, kind=kind))

    assert (_shown(world) is not None) is shown


def test_after_the_window_a_late_copy_is_shown_with_the_reason(world: PinWorld) -> None:
    pin = _pin(world)
    _days(world, (T0, T0 + timedelta(days=20)))  # which keeps the week on the page
    world.sandbox.fail(PinterestAuthError(Environment.SANDBOX, "Expired"), on="create_pin")
    world.run(at=T0)
    assert _shown(world)["status"] == "waiting"
    sign_in(world.workspace, Environment.SANDBOX)
    world.run(at=T0 + timedelta(days=17))

    assert _test(world, pin).late_by == timedelta(days=17)
    _shadow(world, date(2026, 1, 5))  # long over
    assert _shown(world)["late_minutes"] == 17 * 24 * 60


def test_the_trial_s_history_says_how_each_copy_went(world: PinWorld) -> None:
    pins = [_pin(world, n, slot_at=T0 + n * HOUR, title=f"Shirt {n}") for n in range(4)]
    ledger = PostingLedger(world.workspace)
    for pin, changes in zip(
        pins,
        (
            {"state": "made", "finished_at": T0},
            {"state": "made", "finished_at": T0 + 3 * HOUR, "missed": "Pinterest is down"},
            {"state": "uncertain", "finished_at": T0 + 2 * HOUR, "missed": "No answer"},
            {"state": "waiting", "missed": "The sandbox needed a sign-in"},
        ),
        strict=True,
    ):
        assert pin.slot_at is not None
        ledger.put_copy(ShadowCopy(pin=pin, slot_at=pin.slot_at, **changes))

    shown = world.get("shadow-history")

    assert [(each["title"], each["outcome"], each["reason"]) for each in shown] == [
        ("Shirt 3", "waiting", "The sandbox needed a sign-in"),
        ("Shirt 2", "uncertain", "No answer"),
        ("Shirt 1", "late", "Pinterest is down"),
        ("Shirt 0", "on_time", None),
    ]


def test_a_pin_s_ai_labels_are_the_ones_pinterest_is_sent(world: PinWorld) -> None:
    _pin(world, pattern="model")

    [week] = world.get("weeks")

    assert week["slots"][0]["pin"]["ai_labels"] == ["AI_MODIFIED", "SYNTHETIC_PERFORMER"]


def test_the_connection_says_until_when_pins_are_shadowed(world: PinWorld) -> None:
    today = datetime.now(UTC).date()

    _shadow(world, today)
    until = world.get("connection")["sandbox_shadow_until"]
    _shadow(world, today - timedelta(days=30))
    after = world.get("connection")["sandbox_shadow_until"]

    assert (until, after) == ((today + timedelta(days=13)).isoformat(), None)


def test_a_pinterest_yaml_that_can_t_be_read_hides_no_pin(world: PinWorld) -> None:
    pin = _pin(world)
    world.store.put_sandbox_test(sandbox_test(1, pin=pin.id))
    (world.workspace.root / "pinterest.yaml").write_bytes(b"api: [\n")

    assert _shown(world) is None
    assert world.get("connection")["sandbox_shadow_until"] is None
