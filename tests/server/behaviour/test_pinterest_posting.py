"""Posting a pin week (plan, PR 9; technical design, *Posting*, *Notifications*, *Timed jobs*):
the ``pinterest_turns`` job writes the bulk CSV and sends post turns into the week's thread, and
the agent answers with ``week uploaded`` (:class:`~tests.support.pinterest.PinWorld`).

The routes stamp the wall clock, so slots and the job's clock are set from it (``T0``)."""

from __future__ import annotations

import csv
import io
import re
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.application.pinterest.connection import disconnect_workspace
from etsy_listings.core.clients.pinterest import ApiBoard, Environment, PinterestError
from etsy_listings.core.pinterest import inventory_state
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.pinterest.model import (
    Board,
    PinMedia,
    PinStatus,
    PinWeek,
    Turn,
)
from etsy_listings.core.pinterest.slots import EASTERN

from tests.support.builders import FIXTURE_LISTING
from tests.support.cli_host import ScriptedCliHost
from tests.support.pinterest import (
    WEEK,
    PinWorld,
    fields,
    make_pin,
    missing,
    pin_id,
    pin_world,
    published,
    saved_by_an_earlier_version,
    saved_in_the_csv_days,
    variant,
)
from tests.support.pinterest_stats import sign_in
from tests.support.t3 import T3_PATH, THREAD, t3_refused

T0 = datetime.now(UTC).replace(microsecond=0)
PAGES = "https://eli-jordan.github.io/naturallyinkedstudio-pins/"
DAY, HOUR, MINUTE = timedelta(days=1), timedelta(hours=1), timedelta(minutes=1)
MONDAY = datetime.combine(WEEK, datetime.min.time(), tzinfo=EASTERN)


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """``T0`` is each test's own start, so a slow collection can't put the routes' clock
    minutes past it."""
    global T0  # noqa: PLW0603 -- the tests read T0 as the wall clock they run at
    T0 = datetime.now(UTC).replace(microsecond=0)
    world = pin_world(workspace_root, monkeypatch)
    world.now = T0
    world.own_board()
    return world


def _week(world: PinWorld, *slots: datetime, reminded: datetime | None = None) -> None:
    world.store.put_week(
        PinWeek(
            id=WEEK,
            status="ready",
            thread_id=THREAD,
            created_at=T0 - DAY,
            ready_at=T0 - DAY,
            slots=slots,
            reminder_sent_at=reminded,
        )
    )


def _pin(
    world: PinWorld, n: int, slot: datetime, status: PinStatus = "approved", **changes: Any
) -> None:
    """Pin ``n``, approved an hour ago unless ``changes`` say otherwise."""
    media = PinMedia(file=f".state/pinterest/{WEEK}/{pin_id(n)}.jpg", render="done")
    given = {"slot_at": slot, "media": media, "variant_id": f"v{n}", "approved_at": T0 - HOUR}
    world.store.put_pin(make_pin(n, status=status, **(given | changes)))


def _approved(world: PinWorld, count: int = 2) -> None:
    """A week whose first ``count`` days each have an approved pin."""
    _week(world, *(T0 + n * DAY for n in range(1, count + 1)))
    for n in range(1, count + 1):
        _pin(world, n, T0 + n * DAY)


def _statuses(world: PinWorld) -> list[str]:
    return [pin.status for pin in world.store.pins(WEEK)]


def _upload_id(world: PinWorld, nth: int) -> str:
    """As the ``nth`` post turn's brief names it."""
    found = re.search(r"^Upload: (\w+),", world.sent()[nth - 1], re.MULTILINE)
    assert found is not None
    return found[1]


def _upload_file(world: PinWorld, nth: int, kind: str = "json") -> str:
    return f"upload-{_upload_id(world, nth)}.{kind}"


def _uploaded(world: PinWorld, *numbers: int, upload: int = 1, ok: bool = True) -> dict[str, Any]:
    pins = ",".join(map(pin_id, numbers))
    named = _upload_id(world, upload)
    return world.ends("week", "uploaded", "--upload", named, "--pins", pins, ok=ok)


def _signed_out(world: PinWorld, *, upload: int = 1, ok: bool = True) -> dict[str, Any]:
    reason = ("--reason", "Chrome is signed out")
    return world.ends("turn", "failed", "--upload", _upload_id(world, upload), *reason, ok=ok)


def _titles(world: PinWorld) -> Sequence[str]:
    return [push.title for push in world.pushes]


# The post turn


def test_a_post_turn_waits_ten_minutes_after_the_last_approval_and_goes_once(
    world: PinWorld,
) -> None:
    _week(world, T0 + DAY, T0 + 2 * DAY)
    _pin(world, 1, T0 + DAY, approved_at=T0 - 30 * MINUTE)
    _pin(world, 2, T0 + 2 * DAY, approved_at=T0 - 9 * MINUTE)

    world.run()
    assert world.sent() == []
    world.run(at=T0 + MINUTE)
    world.run(at=T0 + 2 * MINUTE)

    [turn] = world.sent()
    assert not missing(
        turn, "pinterest-week skill", "Turn: post", f"Week: {WEEK}", _upload_file(world, 1, "csv")
    )
    assert world.week.turn is not None
    assert world.week.turn.kind == "post"
    upload = world.uploads.sending(WEEK)
    assert upload is not None
    assert upload.pin_ids == (pin_id(1), pin_id(2))
    assert _statuses(world) == ["approved", "approved"]
    # A pin approved while the turn is in flight waits for the next.
    _pin(world, 3, T0 + 3 * DAY)
    world.run(at=T0 + 20 * MINUTE)
    assert len(world.sent()) == 1


def test_the_upload_s_csv_and_media_list(world: PinWorld) -> None:
    _approved(world)
    _pin(world, 2, T0 + 2 * DAY, "pending")
    world.store.put_seo(FIXTURE_LISTING, (variant("v1", keywords=("hiking shirt",)),))

    world.run()

    text = (world.run_folder / _upload_file(world, 1, "csv")).read_text(encoding="utf-8")
    [row] = list(csv.DictReader(io.StringIO(text)))
    media = f"media/{WEEK}/{pin_id(1)}.jpg"
    assert (row["Title"], row["Keywords"]) == ("Hiking Shirt 1", "hiking shirt")
    assert row["Media URL"] == f"{PAGES}{media}"
    assert row["Publish date"] == (T0 + DAY).replace(tzinfo=None).isoformat()
    listed = world.run_file(_upload_file(world, 1))
    assert listed["pins"] == [pin_id(1)]
    assert listed["pages_repo"] == "eli-jordan/naturallyinkedstudio-pins"
    [copy] = listed["media"]
    assert Path(copy["from"]) == world.workspace.root / f".state/pinterest/{WEEK}/{pin_id(1)}.jpg"
    assert (copy["to"], copy["url"]) == (media, f"{PAGES}{media}")


def test_a_pin_less_than_three_hours_from_its_slot_is_dropped_with_a_reason(
    world: PinWorld,
) -> None:
    _week(world, T0 + 2 * HOUR, T0 + DAY)
    _pin(world, 1, T0 + 2 * HOUR)

    world.run()

    pin = world.pin(pin_id(1))
    assert pin.status == "dropped"
    assert "3 hours" in (pin.error or "")
    assert world.sent() == []


def test_a_pin_s_slot_passing_drops_it_unreviewed_but_doesn_t_post_it(world: PinWorld) -> None:
    _week(world, T0 + HOUR, T0 + 1.5 * HOUR)
    _pin(world, 1, T0 + HOUR, "pending")
    _pin(world, 2, T0 + 1.5 * HOUR, "scheduled")

    world.run(at=T0 + 59 * MINUTE)
    assert _statuses(world) == ["pending", "scheduled"]
    world.run(at=T0 + 2 * HOUR)

    assert _statuses(world) == ["dropped", "scheduled"]


# The upload


def test_week_uploaded_schedules_the_pins_pinterest_took_and_pushes_the_rest(
    world: PinWorld,
) -> None:
    world.store.put_seo(FIXTURE_LISTING, (variant("v1"),))
    _approved(world)
    world.run()

    _uploaded(world, 1)

    assert _statuses(world) == ["scheduled", "approved"]
    assert world.week.turn is None
    assert world.uploads.state(_upload_id(world, 1)) == "uploaded"
    [used] = world.store.seo(FIXTURE_LISTING)
    assert used.used_at is not None  # a pin's variant is used once it is uploaded
    assert world.pin(pin_id(2)).error == "Pinterest didn't take it from the upload"
    [push] = world.pushes
    assert (push.title, push.path) == ("Didn't post", f"/pinterest/pin/{pin_id(2)}")
    assert world.get(f"weeks/{WEEK}")["didnt_post"] == 1


def test_a_refused_pin_goes_up_again_after_a_wait_with_no_second_push(world: PinWorld) -> None:
    _approved(world)
    world.run()
    _uploaded(world, 1)

    world.run(at=T0 + 29 * MINUTE)
    assert len(world.sent()) == 1
    _pin(world, 3, T0 + 3 * DAY)
    world.run(at=T0 + 32 * MINUTE)

    assert ["Turn: post" in turn for turn in world.sent()] == [True, True]
    assert world.run_file(_upload_file(world, 2))["pins"] == [pin_id(2), pin_id(3)]
    _uploaded(world, 3, upload=2)
    assert _statuses(world) == ["scheduled", "approved", "scheduled"]
    assert len(world.pushes) == 1


def _refused_then_unanswered(world: PinWorld) -> None:
    """Pinterest refuses pin 2 from the first upload, and nobody answers for its second."""
    _approved(world)
    world.run()
    _uploaded(world, 1)
    world.run(at=T0 + 32 * MINUTE)
    assert world.run_file(_upload_file(world, 2))["pins"] == [pin_id(2)]
    world.run(at=T0 + 2 * HOUR)


def test_a_refused_pin_that_is_sent_again_counts_once(world: PinWorld) -> None:
    _refused_then_unanswered(world)

    week = world.get(f"weeks/{WEEK}")

    assert (week["uncertain"], week["didnt_post"]) == (1, 0)


@pytest.mark.parametrize("by", ["the seller", "its slot"])
def test_a_confirmed_upload_clears_an_earlier_refusal(world: PinWorld, by: str) -> None:
    _refused_then_unanswered(world)

    if by == "the seller":
        assert _answer(world, uploaded=True) == 200
    else:
        world.run(at=T0 + 2 * DAY)

    pin = world.pin(pin_id(2))
    assert (pin.status, pin.error) == ("scheduled", None)


def test_a_pin_left_uploading_by_an_older_version_is_scheduled(world: PinWorld) -> None:
    _week(world, T0 + DAY)
    _pin(world, 1, T0 + DAY, "uploading")

    world.run()

    assert _statuses(world) == ["scheduled"]


def test_week_uploaded_refuses_a_pin_the_turn_didn_t_send(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    _pin(world, 2, T0 + 2 * DAY)

    refused = _uploaded(world, 1, 2, ok=False)

    assert fields(refused["errors"]) == ["pins"]
    assert _statuses(world) == ["approved", "approved"]
    _pin(world, 1, T0 + DAY, "dropped")
    assert "approved" in _uploaded(world, 1, ok=False)["errors"][0]["message"]


def test_a_week_runs_from_its_monday(world: PinWorld) -> None:
    slot = MONDAY + 20 * HOUR
    _week(world, slot)
    _pin(world, 1, slot, "scheduled")

    for at, status in ((MONDAY - MINUTE, "ready"), (MONDAY, "running")):
        world.run(at=at)
        assert world.week.status == status


# Turns that fail


def test_a_failed_post_turn_shows_on_the_week_and_is_retried_after_the_wait(
    world: PinWorld,
) -> None:
    _approved(world, 1)
    world.run()

    _signed_out(world)

    assert world.week.turn is None
    assert world.week.needs_you is not None
    assert world.week.needs_you.reason == "Chrome is signed out"
    assert world.get(f"weeks/{WEEK}")["needs_you"] == "Chrome is signed out"
    [push] = world.pushes
    assert (push.title, push.body) == ("Pinterest posting needs you", "Chrome is signed out")
    world.run(at=T0 + 29 * MINUTE)
    assert len(world.sent()) == 1
    world.run(at=T0 + 31 * MINUTE)
    assert len(world.sent()) == 2
    _uploaded(world, 1, upload=2)
    assert world.week.needs_you is None


def test_try_again_on_the_week_retries_on_the_next_run(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    _signed_out(world)

    answer = world.post(f"weeks/{WEEK}/retry")

    assert (answer.status_code, answer.json()["needs_you"]) == (200, None)
    world.run(at=T0 + MINUTE)
    assert len(world.sent()) == 2


def test_a_post_turn_the_agent_never_ends_asks_the_seller_at_its_deadline(world: PinWorld) -> None:
    """Meanwhile its pin isn't dropped as too late, though its slot is within 3 hours."""
    _week(world, T0 + 3.5 * HOUR)
    _pin(world, 1, T0 + 3.5 * HOUR)
    world.run()

    world.run(at=T0 + 59 * MINUTE)
    assert (_unanswered(world), _statuses(world)) == ([], ["approved"])
    world.run(at=T0 + 60 * MINUTE)

    assert world.week.turn is None
    [asked] = _unanswered(world)
    assert asked["pins"] == [{"id": pin_id(1), "title": "Hiking Shirt 1"}]
    [push] = world.pushes
    assert push.title == "Pinterest posting needs you"
    assert "whether it uploaded 1 pin" in push.body


def test_a_thread_t3_won_t_take_a_turn_on_needs_you(world: PinWorld) -> None:
    world.host = ScriptedCliHost(installed={"t3": T3_PATH}, runs={("thread", "send"): t3_refused()})
    _approved(world, 1)

    world.run()

    assert (world.week.turn, world.uploads.state(_upload_id(world, 1))) == (None, None)
    assert world.week.needs_you is not None
    assert "T3 Code" in world.week.needs_you.reason
    assert _titles(world) == ["Pinterest posting needs you"]


def _unanswered(world: PinWorld) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = world.get(f"weeks/{WEEK}")["unanswered"]
    return found


def _answer(world: PinWorld, *, uploaded: bool, **changes: Any) -> int:
    """The seller's, for the oldest upload that waits for one."""
    asked = _unanswered(world)[0]
    body = {"upload": asked["upload"], "pins": [pin["id"] for pin in asked["pins"]]}
    answer = world.post(f"weeks/{WEEK}/unanswered", {**body, "uploaded": uploaded, **changes})
    return answer.status_code


def test_pins_an_upload_never_answered_for_stay_locked_until_the_seller_says(
    world: PinWorld,
) -> None:
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)

    world.run(at=T0 + 2 * HOUR)
    assert len(world.sent()) == 1
    shown = _slot_pin(world)
    assert shown["locked_reason"] == "It may be on Pinterest already"
    assert shown["posting"]["state"] == "uncertain"
    assert (world.get(f"weeks/{WEEK}")["uncertain"], world.week.needs_you) == (1, None)
    # Try again is about a failure, and says nothing of this one.
    assert world.post(f"weeks/{WEEK}/retry").status_code == 200
    assert _slot_pin(world)["locked"] is True

    assert _answer(world, uploaded=False) == 200
    assert (_slot_pin(world)["locked"], _unanswered(world)) == (False, [])
    world.run(at=T0 + 2 * HOUR + MINUTE)
    assert len(world.sent()) == 2


def test_the_seller_finds_an_unanswered_upload_s_pins_scheduled(world: PinWorld) -> None:
    world.store.put_seo(FIXTURE_LISTING, (variant("v1"),))
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)

    # An answer for other pins than those asked about is none.
    assert _answer(world, uploaded=True, pins=[pin_id(1), pin_id(2)]) == 422
    assert _answer(world, uploaded=True) == 200

    assert (_statuses(world), _unanswered(world)) == (["scheduled"], [])
    [used] = world.store.seo(FIXTURE_LISTING)
    assert used.used_at is not None
    world.run(at=T0 + 2 * HOUR)
    assert len(world.sent()) == 1


def test_trying_a_failed_upload_again_leaves_an_uncertain_one_alone(world: PinWorld) -> None:
    """The first may be on Pinterest; the second is known not to be."""
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)
    _pin(world, 2, T0 + 2 * DAY)
    world.run(at=T0 + 2 * HOUR)
    _signed_out(world, upload=2)

    assert world.get(f"weeks/{WEEK}")["needs_you"] == "Chrome is signed out"
    assert [pin["id"] for pin in _unanswered(world)[0]["pins"]] == [pin_id(1)]
    world.post(f"weeks/{WEEK}/retry")
    world.run(at=T0 + 2 * HOUR + MINUTE)

    assert world.run_file(_upload_file(world, 3))["pins"] == [pin_id(2)]
    _uploaded(world, 2, upload=3)
    assert _statuses(world) == ["approved", "scheduled"]
    assert len(_unanswered(world)) == 1


def test_an_upload_s_id_is_never_used_again(world: PinWorld) -> None:
    """Not even once its files are gone, so late word of it can't settle the next one."""
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)
    assert _answer(world, uploaded=False) == 200
    for file in world.run_folder.glob("upload-*"):
        file.unlink()
    world.run(at=T0 + 2 * HOUR)
    assert _upload_id(world, 1) != _upload_id(world, 2)

    _signed_out(world, upload=1, ok=False)

    assert world.week.turn is not None
    attempts = PostingLedger(world.workspace).open(Environment.PRODUCTION)
    assert [attempt.upload for attempt in attempts] == [_upload_id(world, 2)]


def test_an_upload_told_of_late_still_schedules_its_pins(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)

    _uploaded(world, 1)

    assert _statuses(world) == ["scheduled"]
    assert (_unanswered(world), _slot_pin(world)["locked_reason"]) == ([], None)
    assert world.uploads.state(_upload_id(world, 1)) == "uploaded"


def test_a_late_word_that_the_upload_failed_frees_its_pins(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)

    _signed_out(world)

    assert world.week.needs_you is not None
    assert world.week.needs_you.reason == "Chrome is signed out"
    assert _slot_pin(world)["locked"] is False


def test_a_late_failure_leaves_a_later_upload_alone(world: PinWorld) -> None:
    """The first upload's time ran out, and another goes up with the pins approved since."""
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)
    _pin(world, 2, T0 + 2 * DAY)
    world.run(at=T0 + 2 * HOUR)
    assert world.run_file(_upload_file(world, 2))["pins"] == [pin_id(2)]
    turn = world.week.turn
    assert turn is not None

    _signed_out(world, upload=1)

    assert world.week.turn == turn
    assert [world.uploads.state(_upload_id(world, n)) for n in (1, 2)] == [None, "sending"]
    attempts = PostingLedger(world.workspace).open(Environment.PRODUCTION)
    assert [attempt.pin.id for attempt in attempts] == [pin_id(2)]
    _uploaded(world, 2, upload=2)
    assert world.pin(pin_id(2)).status == "scheduled"


def test_a_late_upload_leaves_a_later_one_alone(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)
    _pin(world, 2, T0 + 2 * DAY)
    world.run(at=T0 + 2 * HOUR)

    _uploaded(world, 1, upload=1)

    assert _statuses(world) == ["scheduled", "approved"]
    assert world.week.turn is not None
    attempts = PostingLedger(world.workspace).open(Environment.PRODUCTION)
    assert [attempt.pin.id for attempt in attempts] == [pin_id(2)]


def _confirmed_while_another_runs(world: PinWorld) -> None:
    """Nobody answers for the first upload; the seller confirms it while the second runs, whose
    time then runs out too."""
    _week(world, *(T0 + n * DAY for n in (1, 2, 3)))
    _pin(world, 1, T0 + DAY)
    world.run()
    world.run(at=T0 + HOUR)
    _pin(world, 2, T0 + 2 * DAY)
    world.run(at=T0 + 2 * HOUR)
    assert world.run_file(_upload_file(world, 2))["pins"] == [pin_id(2)]
    assert _answer(world, uploaded=True) == 200
    assert world.week.turn is not None
    world.run(at=T0 + 3 * HOUR)


def test_confirming_an_older_upload_leaves_the_running_one_s_time_limit(world: PinWorld) -> None:
    _confirmed_while_another_runs(world)

    assert (world.week.turn, _statuses(world)) == (None, ["scheduled", "approved"])
    assert [asked["upload"] for asked in _unanswered(world)] == [_upload_id(world, 2)]
    assert _slot_pin(world, 2)["locked_reason"] == "It may be on Pinterest already"
    assert "whether it uploaded 1 pin" in world.pushes[-1].body


def test_late_word_of_an_older_upload_leaves_a_later_turn_alone(world: PinWorld) -> None:
    _confirmed_while_another_runs(world)
    _pin(world, 3, T0 + 3 * DAY)
    world.run(at=T0 + 4 * HOUR)
    turn = world.week.turn
    assert turn is not None

    _uploaded(world, 2, upload=2)

    assert _statuses(world) == ["scheduled", "scheduled", "approved"]
    assert world.week.turn == turn
    _uploaded(world, 3, upload=3)
    assert _statuses(world) == ["scheduled"] * 3


def test_an_answer_names_an_upload_that_waits_for_one(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()

    unnamed = world.ends("turn", "failed", "--reason", "No", ok=False)
    unknown = world.ends("turn", "failed", "--upload", "gone", "--reason", "No", ok=False)
    pins = ("--pins", pin_id(1))
    unnamed_success = world.ends("week", "uploaded", *pins, ok=False)

    refused = (unnamed, unknown, unnamed_success)
    assert [fields(answer["errors"]) for answer in refused] == [["upload"]] * 3
    assert _upload_id(world, 1) in unnamed["errors"][0]["message"]
    assert world.week.turn is not None
    _uploaded(world, 1)
    assert _uploaded(world, 1, ok=False)["errors"][0]["field"] == "upload"


def test_a_restart_after_the_last_slot_still_finds_an_unanswered_upload_s_pin(
    world: PinWorld,
) -> None:
    """The app was off from before the turn's deadline until after the week's only slot."""
    sign_in(world.workspace)
    slot = MONDAY + 20 * HOUR
    _week(world, slot)
    _pin(world, 1, slot, approved_at=slot - 6 * HOUR)
    world.run(at=slot - 4 * HOUR)
    assert len(world.sent()) == 1
    world.api.put_pin(published(world.pin(pin_id(1)), "101", "b-1"))

    world.run(at=slot + 3 * HOUR)

    pin = world.pin(pin_id(1))
    assert (pin.status, pin.pinterest_id) == ("posted", "101")
    assert world.pushes == []
    world.run(at=slot + 3 * HOUR + MINUTE)
    assert (world.week.status, world.week.needs_you) == ("done", None)


def test_a_week_that_ended_with_a_pin_still_claimed_goes_on(world: PinWorld) -> None:
    """As an earlier version left it, with the pin locked for good."""
    slot = MONDAY + 20 * HOUR
    _week(world, slot)
    _pin(world, 1, slot)
    ledger = PostingLedger(world.workspace)
    assert ledger.attempt_together(
        "gone", [world.pin(pin_id(1))], now=slot, also=lambda _conn: None
    )
    world.store.put_week(world.week.model_copy(update={"status": "done"}))

    world.run(at=slot + HOUR)

    assert (world.week.status, _statuses(world)) == ("running", ["scheduled"])
    assert ledger.open(Environment.PRODUCTION) == []


@pytest.mark.parametrize("named", [(), ("--upload", f"legacy-{WEEK}-1")], ids=["unnamed", "named"])
def test_an_upload_from_before_uploads_had_ids_is_still_answered(
    world: PinWorld, named: tuple[str, ...]
) -> None:
    """Its agent was at work while the app was upgraded, and its brief names no upload."""
    pins = [make_pin(n, status="approved", slot_at=T0 + n * DAY) for n in (1, 2)]
    sent = T0 - 10 * MINUTE
    upload = {"csv": "upload-1.csv", "sent_at": sent.isoformat(), "pin_ids": [pin_id(1)]}
    saved_in_the_csv_days(world.workspace, _posting_week(sent), pins, uploads=[upload])

    world.run()
    assert (_statuses(world), world.sent()) == (["approved", "approved"], [])
    assert _slot_pin(world)["locked_reason"] == "It's being uploaded to Pinterest"
    world.ends("week", "uploaded", *named, "--pins", pin_id(1))

    assert _statuses(world) == ["scheduled", "approved"]
    assert world.week.turn is None
    assert PostingLedger(world.workspace).open(Environment.PRODUCTION) == []


def _posting_week(sent: datetime) -> PinWeek:
    """Its post turn went to the agent at ``sent``."""
    return PinWeek(
        id=WEEK,
        status="ready",
        thread_id=THREAD,
        created_at=T0 - DAY,
        slots=(T0 + DAY, T0 + 2 * DAY),
        turn=Turn(kind="post", sent_at=sent, deadline=sent + HOUR),
    )


# Boards that may be the sandbox's


def _boards(world: PinWorld) -> list[str]:
    return [board.name for board in world.boards]


def _with_sandbox_board(world: PinWorld) -> None:
    """A sandbox board saved as the account's, and a pin approved for it."""
    _approved(world, 1)
    pin = world.pin(pin_id(1)).model_copy(update={"board": "Workbench API test"})
    world.store.put_pin(pin)
    world.sandbox.put_board(ApiBoard(id="sb-1", name="Workbench API test"))
    saved_by_an_earlier_version(world.workspace, Board(name="Workbench API test", id="sb-1"))


def test_no_pin_goes_up_on_a_sandbox_board_after_a_new_sign_in(world: PinWorld) -> None:
    for environment in Environment:
        sign_in(world.workspace, environment)
    _with_sandbox_board(world)

    disconnect_workspace(world.workspace, now=T0)
    assert _boards(world) == ["Hiking Shirts"]
    for environment in Environment:
        sign_in(world.workspace, environment)
    world.run()

    assert (world.sent(), _boards(world)) == ([], ["Hiking Shirts"])
    pin = world.pin(pin_id(1))
    # The seller's own words for it stay, as a board the CSV would make.
    assert (pin.status, pin.board, pin.new_board) == ("pending", "Workbench API test", True)


def test_a_board_saved_without_its_id_is_confirmed_before_a_pin_goes_up_on_it(
    world: PinWorld,
) -> None:
    """As a disconnect by an earlier version left it."""
    _with_sandbox_board(world)
    saved_by_an_earlier_version(world.workspace, Board(name="Workbench API test"))
    for environment in Environment:
        sign_in(world.workspace, environment)
    inventory_state.forget_reading(world.workspace)
    world.api.fail(PinterestError("Pinterest is down", status=503), on="boards")

    world.run()
    assert world.sent() == []
    world.run(at=T0 + 11 * MINUTE)

    assert (world.sent(), _boards(world)) == ([], ["Hiking Shirts"])
    assert world.pin(pin_id(1)).status == "pending"


def test_a_board_the_sandbox_can_t_vouch_for_holds_its_pins(world: PinWorld) -> None:
    sign_in(world.workspace)
    _with_sandbox_board(world)

    world.run()

    assert (world.sent(), _statuses(world)) == ([], ["approved"])


def test_a_pin_never_answered_for_is_looked_for_from_its_time(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)

    world.run(at=T0 + DAY)

    assert (_statuses(world), _unanswered(world)) == (["scheduled"], [])


def test_a_turn_t3_may_have_taken_isn_t_sent_twice(world: PinWorld) -> None:
    """T3 Code gave no answer in time, and the agent is working on it."""
    _approved(world, 1)

    def silent(*_args: object, **_kwargs: object) -> None:
        raise subprocess.TimeoutExpired("t3", 60)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(world.host, "run", silent)
        world.run()
    world.run(at=T0 + MINUTE)

    assert (world.week.needs_you, world.sent()) == (None, [])
    upload = world.uploads.sending(WEEK)
    assert upload is not None
    world.ends("week", "uploaded", "--upload", upload.id, "--pins", pin_id(1))
    assert _statuses(world) == ["scheduled"]


# What the seller approved is what goes up


def _slot_pin(world: PinWorld, slot: int = 1) -> dict[str, Any]:
    pin: dict[str, Any] = world.get(f"weeks/{WEEK}")["slots"][slot - 1]["pin"]
    return pin


def test_a_pin_being_uploaded_can_t_change(world: PinWorld) -> None:
    _approved(world)
    _pin(world, 2, T0 + 2 * DAY, "pending")
    world.run()
    before = world.pin(pin_id(1))
    assert _slot_pin(world)["locked_reason"] == "It's being uploaded to Pinterest"

    changes = [{"title": "Another"}, {"board": "Other"}, {"status": "pending"}]
    refused = [world.patch(pin_id(1), **change) for change in (*changes, {"status": "removed"})]
    refused.append(world.post(f"pins/{pin_id(1)}/move", {"slot": 2}))
    refused.append(world.post(f"pins/{pin_id(2)}/move", {"slot": 1}))
    image = {"pattern": "artwork", "colour": "#000000"}
    refused.append(world.post(f"pins/{pin_id(1)}/image", image))
    refused.append(world.post(f"pins/{pin_id(1)}/remake", {"pattern": "model"}))

    assert [answer.status_code for answer in refused] == [422] * 8
    assert "being uploaded" in refused[0].json()["detail"]
    assert world.pin(pin_id(1)) == before
    assert _slot_pin(world, 2)["locked"] is False

    _uploaded(world, 1)
    assert world.pin(pin_id(1)) == before.model_copy(update={"status": "scheduled"})


def test_the_agent_can_t_replace_a_pin_it_is_uploading(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()

    refused = world.replace(
        pin_id(1), ok=False, pattern="mockup", title="t", description="d", board="b"
    )

    assert "being uploaded" in refused["errors"][0]["message"]


def test_what_was_uploaded_is_scheduled_even_if_the_pin_changed_since(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    sent = world.pin(pin_id(1))
    world.store.put_pin(sent.model_copy(update={"title": "Another"}))

    _uploaded(world, 1)

    assert world.pin(pin_id(1)).title == sent.title


# The reminder


SUNDAY_6PM = datetime(2026, 12, 27, 18, 0).astimezone()
"""Sunday 6 pm on the PC's clock, the evening before the week of Dec 28."""


def test_the_reminder_goes_once_on_sunday_at_6_pm_while_pins_wait(world: PinWorld) -> None:
    slot = MONDAY + 2 * DAY + 20 * HOUR
    _week(world, slot, slot + DAY)
    _pin(world, 1, slot, approved_at=SUNDAY_6PM - 30 * MINUTE)
    world.run(at=SUNDAY_6PM)
    assert world.pushes == []

    _pin(world, 1, slot, "pending")
    _pin(world, 2, slot + DAY, "pending")
    world.run(at=SUNDAY_6PM - MINUTE)
    assert world.pushes == []
    world.run(at=SUNDAY_6PM)
    world.run(at=SUNDAY_6PM + MINUTE)

    [push] = world.pushes
    assert (push.body, push.path) == ("2 Pinterest pins still to review", "/pinterest")


# The review side


def test_approving_a_pin_stamps_the_approval_and_try_again_clears_its_error(
    world: PinWorld,
) -> None:
    _approved(world)
    _pin(world, 1, T0 + DAY, "pending", approved_at=None)
    _pin(world, 2, T0 + 2 * DAY, error="Pinterest couldn't fetch the image")

    approved = world.patch(pin_id(1), status="approved")
    retried = world.post(f"pins/{pin_id(2)}/retry")

    assert (approved.status_code, retried.status_code) == (200, 200)
    assert approved.json()["approved_at"] is not None
    assert (retried.json()["status"], retried.json()["error"]) == ("approved", None)
    assert world.post(f"pins/{pin_id(2)}/retry").status_code == 422
