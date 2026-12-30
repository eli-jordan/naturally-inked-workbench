"""Posting a pin week (plan, PR 9; technical design, *Posting*, *Notifications*, *Timed jobs*):
the ``pinterest_turns`` job writes the bulk CSV and sends post turns into the week's thread, and
the agent answers with ``week uploaded`` (:class:`~tests.support.pinterest.PinWorld`).

The routes stamp the wall clock, so slots and the job's clock are set from it (``T0``)."""

from __future__ import annotations

import csv
import io
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.pinterest.model import (
    PinMedia,
    PinStatus,
    PinWeek,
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
    variant,
)
from tests.support.t3 import T3_PATH, THREAD, t3_refused

T0 = datetime.now(UTC).replace(microsecond=0)
PAGES = "https://eli-jordan.github.io/naturallyinkedstudio-pins/"
DAY, HOUR, MINUTE = timedelta(days=1), timedelta(hours=1), timedelta(minutes=1)
SIGNED_OUT = ("turn", "failed", "--reason", "Chrome is signed out")
MONDAY = datetime.combine(WEEK, datetime.min.time(), tzinfo=EASTERN)


@pytest.fixture
def world(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> PinWorld:
    """``T0`` is each test's own start, so a slow collection can't put the routes' clock
    minutes past it."""
    global T0  # noqa: PLW0603 -- the tests read T0 as the wall clock they run at
    T0 = datetime.now(UTC).replace(microsecond=0)
    world = pin_world(workspace_root, monkeypatch)
    world.now = T0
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


def _uploaded(world: PinWorld, *numbers: int, ok: bool = True) -> dict[str, Any]:
    return world.ends("week", "uploaded", "--pins", ",".join(map(pin_id, numbers)), ok=ok)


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
    assert not missing(turn, "pinterest-week skill", "Turn: post", f"Week: {WEEK}", "upload-1.csv")
    assert world.week.turn is not None
    assert world.week.turn.kind == "post"
    [upload] = world.week.uploads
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

    text = (world.run_folder / "upload-1.csv").read_text(encoding="utf-8")
    [row] = list(csv.DictReader(io.StringIO(text)))
    media = f"media/{WEEK}/{pin_id(1)}.jpg"
    assert (row["Title"], row["Keywords"]) == ("Hiking Shirt 1", "hiking shirt")
    assert row["Media URL"] == f"{PAGES}{media}"
    assert row["Publish date"] == (T0 + DAY).replace(tzinfo=None).isoformat()
    listed = world.run_file("upload-1.json")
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
    [upload] = world.week.uploads
    assert upload.pin_ids == (pin_id(1),)
    assert upload.uploaded_at is not None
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
    assert world.run_file("upload-2.json")["pins"] == [pin_id(2), pin_id(3)]
    _uploaded(world, 3)
    assert _statuses(world) == ["scheduled", "approved", "scheduled"]
    assert len(world.pushes) == 1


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

    world.ends(*SIGNED_OUT)

    assert world.week.turn is None
    assert world.week.needs_you is not None
    assert world.week.needs_you.reason == "Chrome is signed out"
    assert world.get(f"weeks/{WEEK}")["needs_you"] == "Chrome is signed out"
    [push] = world.pushes
    assert (push.title, push.body) == ("Pinterest posting needs you", "Chrome is signed out")
    world.run(at=T0 + 29 * MINUTE)
    assert len(world.sent()) == 1
    world.run(at=T0 + 31 * MINUTE)
    [_first, second] = world.sent()
    assert "upload-2.csv" in second
    _uploaded(world, 1)
    assert world.week.needs_you is None


def test_try_again_on_the_week_retries_on_the_next_run(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    world.ends(*SIGNED_OUT)

    answer = world.post(f"weeks/{WEEK}/retry")

    assert (answer.status_code, answer.json()["needs_you"]) == (200, None)
    world.run(at=T0 + MINUTE)
    assert len(world.sent()) == 2


def test_a_post_turn_the_agent_never_ends_needs_you_at_its_deadline(world: PinWorld) -> None:
    """Meanwhile its pin isn't dropped as too late, though its slot is within 3 hours."""
    _week(world, T0 + 3.5 * HOUR)
    _pin(world, 1, T0 + 3.5 * HOUR)
    world.run()

    world.run(at=T0 + 59 * MINUTE)
    assert (world.week.needs_you, _statuses(world)) == (None, ["approved"])
    world.run(at=T0 + 60 * MINUTE)

    assert world.week.turn is None
    assert world.week.needs_you is not None
    assert _titles(world) == ["Pinterest posting needs you"]


def test_a_thread_t3_won_t_take_a_turn_on_needs_you(world: PinWorld) -> None:
    world.host = ScriptedCliHost(installed={"t3": T3_PATH}, runs={("thread", "send"): t3_refused()})
    _approved(world, 1)

    world.run()

    assert (world.week.turn, world.week.uploads) == (None, ())
    assert world.week.needs_you is not None
    assert "T3 Code" in world.week.needs_you.reason
    assert _titles(world) == ["Pinterest posting needs you"]


def test_pins_an_upload_never_answered_for_stay_locked_until_the_seller_tries_again(
    world: PinWorld,
) -> None:
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)
    needs = world.week.needs_you
    assert needs is not None
    assert "may be on Pinterest already" in needs.reason

    world.run(at=T0 + 2 * HOUR)
    assert len(world.sent()) == 1
    assert _slot_pin(world)["locked_reason"] == "It may be on Pinterest already"

    assert world.post(f"weeks/{WEEK}/retry").status_code == 200
    assert _slot_pin(world)["locked"] is False
    world.run(at=T0 + 2 * HOUR + MINUTE)
    assert len(world.sent()) == 2


def test_an_upload_told_of_late_still_schedules_its_pins(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)

    _uploaded(world, 1)

    assert _statuses(world) == ["scheduled"]
    assert (world.week.needs_you, _slot_pin(world)["locked_reason"]) == (None, None)
    [upload] = world.week.uploads
    assert upload.uploaded_at is not None


def test_a_late_word_that_the_upload_failed_frees_its_pins(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)

    world.ends(*SIGNED_OUT)

    assert world.week.needs_you is not None
    assert world.week.needs_you.reason == "Chrome is signed out"
    assert _slot_pin(world)["locked"] is False


def test_a_pin_never_answered_for_is_looked_for_from_its_time(world: PinWorld) -> None:
    _approved(world, 1)
    world.run()
    world.run(at=T0 + HOUR)

    world.run(at=T0 + DAY)

    assert (_statuses(world), world.week.needs_you) == (["scheduled"], None)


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
    _uploaded(world, 1)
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
