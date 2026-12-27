"""What a design run's work does to its order, driven through ``run_outcome``: each run's
versions, its photo check, a print file it supplies and how it ends."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.application.orders import run_outcome
from etsy_listings.core.clients.t3 import ThreadRun
from etsy_listings.core.orders import Version, transitions
from etsy_listings.core.orders.runs import RunJob, RunRecord
from etsy_listings.core.workspace import layout

from tests.support.custom_order import MODEL, RECEIPT, BoughtOrder, custom_shop
from tests.support.orders import order_run
from tests.support.t3 import key_design

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
SENTENCE = "Half of Maple's face is in shadow."
CROP = {"crop_saved": True}


@pytest.fixture
def order(workspace_root: Path) -> BoughtOrder:
    order = BoughtOrder(custom_shop(workspace_root))
    order.bought(NOW)
    return order


class _Runs:
    """The generate runs an accepted photo asks for."""

    def __init__(self) -> None:
        self.generated: list[tuple[int, str]] = []

    def generate(self, receipt: int, *, notes: str, at: datetime) -> None:
        self.generated.append((receipt, notes))


def _checking(order: BoughtOrder) -> None:
    transitions.run_requested(order.store, RECEIPT, job="photo-check", at=NOW)


def _checked(order: BoughtOrder, problem: str | None = None) -> None:
    """The photo check passed, so the design is generating, or failed with ``problem``."""
    _checking(order)
    transitions.photo_checked(order.store, RECEIPT, problem=problem, at=NOW)


def _run(order: BoughtOrder, job: RunJob, *versions: str, **fields: Any) -> RunRecord:
    record = order_run(order.workspace, RECEIPT, job=job, at=NOW, state="running")
    return record.model_copy(update={"versions": list(versions), **fields})


def _saved(order: BoughtOrder, record: RunRecord, version: str) -> RunRecord:
    """The run saves ``version``, as ``add-version`` does, and tells the module."""
    made = Version(id=version, model=MODEL, made_at=NOW)
    order.change(versions=[*order.part.versions, made])
    run_outcome.version_saved(order.store, record, version, at=NOW)
    return record.model_copy(update={"versions": [*record.versions, version]})


def _notes(order: BoughtOrder) -> list[str]:
    return [e.payload["note"] for e in order.store.events(RECEIPT) if e.payload.get("note")]


def _triggers(order: BoughtOrder) -> list[str]:
    return [status["trigger"] for status in order.payloads("status")]


def test_a_run_s_first_version_is_the_proof_and_its_finish_then_moves_nothing(
    order: BoughtOrder, caplog: pytest.LogCaptureFixture
) -> None:
    _checked(order)

    record = _saved(order, _run(order, "generate"), "v1")
    reviewed = order.part
    assert (reviewed.status, reviewed.current_version) == ("awaiting_review", "v1")
    assert run_outcome.wanted(record, reviewed), "the run carries on after its first version"

    record = _saved(order, record, "v2")
    before = order.store.events(RECEIPT)
    with caplog.at_level(logging.INFO):
        run_outcome.run_ended(order.store, record, ThreadRun("completed"), NOW)

    assert (order.status, order.part.current_version) == ("awaiting_review", "v1")
    assert order.store.events(RECEIPT) == before
    assert "moved on" not in caplog.text


@pytest.mark.parametrize(
    ("job", "saved", "ended", "after"),
    [
        # Resumed after it stopped to ask, finished on what it had saved: its first version.
        ("edit", {"versions": ["v3", "v4"]}, ThreadRun("completed"), ("awaiting_review", "v3")),
        ("generate", {}, ThreadRun("asking"), ("generating", None)),
        ("photo-check", {"photo_problem": SENTENCE}, ThreadRun("completed"), ("needs_photo", None)),
        ("photo-check", CROP, ThreadRun("completed"), ("generating", None)),
    ],
    ids=["its first version", "a question", "a photo that won't do", "a photo with its crop"],
)
def test_a_run_ends_by_moving_its_order_on(
    order: BoughtOrder, job: Any, saved: Any, ended: ThreadRun, after: tuple[str, str | None]
) -> None:
    (_checking if job == "photo-check" else _checked)(order)
    if saved == CROP:
        crop = order.folder / layout.ORDER_PHOTO_DIR / layout.ORDER_CROP_FILE
        crop.parent.mkdir(parents=True, exist_ok=True)
        crop.write_bytes(key_design())

    run_outcome.run_ended(order.store, _run(order, job, **saved), ended, NOW)

    assert (order.status, order.part.current_version) == after
    assert order.part.photo_problem == saved.get("photo_problem")


@pytest.mark.parametrize(
    ("job", "ended", "cause", "detail"),
    [
        ("generate", ThreadRun("completed"), "run_failed", run_outcome.NO_VERSIONS),
        ("photo-check", ThreadRun("completed"), "run_failed", run_outcome.NO_CROP),
        ("generate", ThreadRun("failed", error="It crashed."), "run_failed", "It crashed."),
        ("generate", ThreadRun("timed_out", error="20 minutes."), "run_failed", "20 minutes."),
        ("generate", ThreadRun("not_running", error="Start T3."), "t3_not_running", "Start T3."),
    ],
    ids=["no version", "no crop", "failed", "timed out", "T3 not running"],
)
def test_a_run_that_leaves_nothing_to_go_on_blocks_its_order_until_retried(
    order: BoughtOrder, job: Any, ended: ThreadRun, cause: str, detail: str
) -> None:
    (_checking if job == "photo-check" else _checked)(order)
    working = order.status

    run_outcome.run_ended(order.store, _run(order, job), ended, NOW)

    reason = order.part.blocked_reason
    assert order.status == "blocked"
    assert reason is not None
    assert (reason.cause, reason.detail, reason.resume) == (cause, detail, working)


def test_a_run_whose_order_moved_on_moves_nothing(
    order: BoughtOrder, caplog: pytest.LogCaptureFixture
) -> None:
    _checked(order)
    record = _run(order, "generate")
    transitions.cancelled(order.store, RECEIPT, at=NOW)

    with caplog.at_level(logging.INFO):
        run_outcome.run_ended(order.store, record, ThreadRun("failed", error="x"), NOW)

    assert order.status == "cancelled"
    assert not run_outcome.wanted(record, order.part)
    assert "moved on to cancelled" in caplog.text


def test_a_session_s_version_accepts_the_photo_and_is_the_proof(order: BoughtOrder) -> None:
    _checked(order, SENTENCE)

    _saved(order, _run(order, "session"), "v1")

    assert (order.status, order.part.current_version) == ("awaiting_review", "v1")
    assert order.part.photo_problem is None
    assert _triggers(order)[-2:] == ["photo_accepted", "run_finished"]
    assert _notes(order) == [run_outcome.PHOTO_ACCEPTED]


def test_a_session_s_photo_check_accepts_the_photo_or_rewrites_its_request(
    order: BoughtOrder,
) -> None:
    _checked(order, SENTENCE)
    session, runs = _run(order, "session"), _Runs()

    def checked(problem: str | None) -> tuple[str, str | None]:
        run_outcome.session_photo_checked(order.store, session, problem=problem, runs=runs, at=NOW)
        return order.status, order.part.photo_problem

    assert checked("Please send a side view.") == ("needs_photo", "Please send a side view.")
    assert runs.generated == []

    assert checked(None) == ("generating", None)
    assert _triggers(order)[-1] == "photo_accepted"
    assert runs.generated == [(RECEIPT, run_outcome.PHOTO_ACCEPTED)]


@pytest.mark.parametrize("job", ["photo-check", "generate"])
def test_a_run_asked_for_on_an_order_that_needs_a_photo_drops_its_sentence(
    order: BoughtOrder, job: Any
) -> None:
    """A buyer's new photo (checked again) or the seller's *generate anyway*: the photo
    request's sentence no longer applies, as when a session accepts the photo."""
    _checked(order, SENTENCE)

    transitions.run_requested(order.store, RECEIPT, job=job, at=NOW)

    assert order.part.photo_problem is None


def test_a_design_run_s_print_file_waits_for_its_version_to_be_approved(
    order: BoughtOrder,
) -> None:
    _checked(order)
    record = _saved(order, _run(order, "generate"), "v1")

    path = run_outcome.print_file_supplied(order.workspace, record, key_design(), [], at=NOW)

    assert path.read_bytes() == key_design()
    assert order.status == "awaiting_review"
    assert _notes(order) == ["The design agent supplied the print file for v1."]


@pytest.mark.parametrize(
    ("job", "status", "versions", "wanted"),
    [
        ("photo-check", "photo_check", (), True),
        ("photo-check", "generating", (), False),
        ("generate", "generating", (), True),
        ("edit", "generating", (), True),
        ("generate", "awaiting_review", ("v1",), True),
        ("generate", "proof_ready", ("v1",), False),
        ("generate", "awaiting_review", (), False),
        ("generate", "proof_sent", ("v1",), False),
        ("generate", "cancelled", ("v1",), False),
        ("session", "cancelled", (), True),
        ("classify", "cancelled", (), True),
    ],
)
def test_a_run_is_wanted_while_its_order_waits_on_its_work(
    order: BoughtOrder, job: Any, status: Any, versions: tuple[str, ...], *, wanted: bool
) -> None:
    record = _run(order, job, *versions)

    assert run_outcome.wanted(record, order.part.model_copy(update={"status": status})) is wanted
