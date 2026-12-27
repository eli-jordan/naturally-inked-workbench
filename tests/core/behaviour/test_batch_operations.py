"""Staging, confirming, retrying and reviewing a batch, called directly -- no ``TestClient``
(batch-creation spec; ADR-0048, ADR-0051).

The upload validation, archive safety, name allocation and idempotent row
creation these operations coordinate are ``batches``' and tested beside it
(``test_batch_staging``, ``test_batch_archive``, ``test_batch_creation``);
here, that the operations around them refuse, lock, wake and steer the queue
as the batch pages expect. What a started queue then dispatches is
``test_batch_queue``'s, so these read the rows it would dispatch and whether
it has a wake to answer.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest

from etsy_listings.core.ai.listing_inputs import ListingAiInputs
from etsy_listings.core.ai.proposals import ProposalStore
from etsy_listings.core.application.ai.coordinator import AiCoordinator
from etsy_listings.core.application.batch_staging import (
    StagingEdit,
    cancel_staging,
    edit_staging,
    read_staging,
    stage_upload,
    staged_upload,
)
from etsy_listings.core.application.batch_workflow import (
    batch_row_upload,
    cancel_batch,
    confirm_batch,
    delete_batch,
    listing_batch,
    mark_reviewed,
    read_batch,
    recent_batches,
    rename_batch,
    resume_batch,
    retry_batch,
    retry_batch_row,
    row_proposal,
)
from etsy_listings.core.application.refusals import (
    AiDraftingBlockedError,
    BatchRowNotReviewableError,
)
from etsy_listings.core.batches import Batch, ConfirmRefusedError, StagingRefusedError, Upload
from etsy_listings.core.errors import ConflictError, MissingError
from etsy_listings.core.workspace.facts import WorkspaceFacts
from etsy_listings.core.workspace.workspace import InvalidNameError

from tests.support.ai_runs import ChainProvider, seed_proposal, seeded_market, wait_for
from tests.support.batches import LISTING_TEMPLATE, Batching, png, uploads

A, B = ("a.png", png(1)), ("b.png", png(2))

UNKNOWN: dict[str, tuple[Callable[[Batching, Batch], object], str]] = {
    "read-session": (
        lambda b, _: read_staging(b.workspace, b.records.staging, "0123abcd"),
        "no staging session '0123abcd'",
    ),
    "cancel-session": (
        lambda b, _: cancel_staging(b.workspace, b.records.staging, "0123abcd"),
        "no staging session",
    ),
    "confirm-session": (
        lambda b, _: confirm_batch(b.workspace, b.records, "0123abcd", queue=b.queue),
        "no staging session",
    ),
    "read-batch": (
        lambda b, _: read_batch(b.workspace, b.records.batches, "0123abcd"),
        "no batch '0123abcd'",
    ),
    "retry-batch": (
        lambda b, _: retry_batch(b.workspace, b.records, "0123abcd", queue=b.queue),
        "no batch '0123abcd'",
    ),
    "cancel-batch": (
        lambda b, _: cancel_batch(b.workspace, b.records.batches, "0123abcd", queue=b.queue),
        "no batch",
    ),
    "delete-batch": (
        lambda b, _: delete_batch(b.workspace, b.records, "0123abcd", queue=b.queue),
        "no batch",
    ),
    "rename-batch": (
        lambda b, _: rename_batch(b.workspace, b.records.batches, "0123abcd", "x"),
        "no batch",
    ),
    "retry-row": (
        lambda b, made: retry_batch_row(b.workspace, b.records, made.id, "nope", queue=b.queue),
        "no batch row 'nope'",
    ),
    "review-row": (
        lambda b, made: mark_reviewed(
            b.workspace, b.records.batches, made.id, "nope", reviewed=True
        ),
        "no batch row",
    ),
    "upload-of-row": (
        lambda b, made: batch_row_upload(b.workspace, b.records.batches, made.id, "nope"),
        "no batch row",
    ),
}


@pytest.mark.parametrize(("call", "message"), UNKNOWN.values(), ids=UNKNOWN)
def test_an_unknown_session_batch_or_row_is_refused(
    batching: Batching, call: Callable[[Batching, Batch], object], message: str
) -> None:
    batch = batching.batch(A)

    with pytest.raises(MissingError, match=message):
        call(batching, batch)

    assert batching.records.batches.all() == [batch]


def test_an_id_that_is_not_a_plain_name_is_refused(batching: Batching) -> None:
    workspace, records = batching.workspace, batching.records
    with pytest.raises(InvalidNameError):
        read_staging(workspace, records.staging, "a:b")
    with pytest.raises(InvalidNameError):
        read_batch(workspace, records.batches, "a:b")
    with pytest.raises(InvalidNameError):
        listing_batch(workspace, records.batches, "a:b")


class TestStaging:
    def test_an_upload_is_staged_against_a_listing_template(self, batching: Batching) -> None:
        session = batching.stage(A)

        assert session.listing_template == LISTING_TEMPLATE
        staging = batching.records.staging
        assert read_staging(batching.workspace, staging, session.id) == session
        (row,) = session.rows
        upload = staged_upload(batching.workspace, staging, session.id, row.id)
        assert upload.read_bytes() == png(1)
        with pytest.raises(MissingError, match="no staged row"):
            staged_upload(batching.workspace, staging, session.id, "nope")

    def test_a_refused_upload_leaves_nothing_on_disk(self, batching: Batching) -> None:
        with pytest.raises(MissingError, match="no listing template"):
            stage_upload(batching.records.staging, "nope", uploads(A))
        with pytest.raises(StagingRefusedError, match="26 different PNG designs"):
            batching.stage(*[(f"d{n}.png", png(n)) for n in range(26)])
        assert batching.workspace.staging_ids() == []

    def test_relabel_rename_and_remove_in_one_edit_move_the_expiry(
        self, batching: Batching
    ) -> None:
        workspace, staging = batching.workspace, batching.records.staging
        session = batching.stage(A, B)
        first, second = (row.id for row in session.rows)
        later = session.expires_at + timedelta(days=1)

        edited = edit_staging(
            workspace,
            staging,
            session.id,
            StagingEdit(label="  Autumn drop ", names={first: "take-a-hike"}, remove=[second]),
            now=later - timedelta(days=7),
        )

        assert edited.label == "Autumn drop"
        assert [(row.id, row.base, row.typed) for row in edited.rows] == [
            (first, "take-a-hike", True)
        ]
        assert edited.expires_at == later
        assert read_staging(workspace, staging, session.id) == edited

        blank = edit_staging(workspace, staging, session.id, StagingEdit(label="   "))
        assert blank.label == "Autumn drop"

    def test_an_unknown_row_refuses_the_whole_edit(self, batching: Batching) -> None:
        workspace, staging = batching.workspace, batching.records.staging
        session = batching.stage(A)
        with pytest.raises(MissingError, match="no staged row 'nope'"):
            edit_staging(workspace, staging, session.id, StagingEdit(label="New", remove=["nope"]))
        assert read_staging(workspace, staging, session.id) == session

    def test_cancel_removes_the_session_and_its_uploads(self, batching: Batching) -> None:
        session = batching.stage(A)
        cancel_staging(batching.workspace, batching.records.staging, session.id)
        assert batching.workspace.staging_ids() == []


class TestConfirm:
    def test_confirming_creates_the_listings_and_wakes_the_queue(self, batching: Batching) -> None:
        session = batching.stage(("Night Hike Club.png", png(1)), ("lake_loop.png", png(2)))

        batch = batching.confirm(session)

        assert [(r.name, r.creation, r.ai) for r in batch.rows] == [
            ("night-hike-club", "created", "queued"),
            ("lake-loop", "created", "queued"),
        ]
        assert batching.woken()
        assert batching.queue.order() == [(batch.id, row.id) for row in batch.rows]
        assert read_batch(batching.workspace, batching.records.batches, session.id) == batch

    def test_a_blocked_ai_refuses_a_new_batch_and_writes_nothing(self, batching: Batching) -> None:
        session = batching.stage(A)
        batching.workspace.brief_prompt_file().unlink()

        with pytest.raises(AiDraftingBlockedError) as refused:
            batching.confirm(session)

        assert str(refused.value) == "AI drafting can't run yet. prompts/brief.md is missing."
        assert isinstance(refused.value, ConfirmRefusedError)
        assert batching.records.batches.all() == []
        assert batching.created() == []
        assert batching.records.staging.load(session.id) == session
        assert not batching.woken()

    def test_a_confirm_finishing_a_batch_is_not_asked_about_ai_again(
        self, batching: Batching
    ) -> None:
        """Its listings are half made; a repeat (double click, a dropped
        response) finishes the same batch rather than making a second."""
        session = batching.stage(A)
        first = batching.confirm(session)
        batching.workspace.brief_prompt_file().unlink()

        assert batching.confirm(session).rows == first.rows
        assert batching.created() == ["a"]

    def test_two_confirms_at_once_make_one_batch_and_each_listing_once(
        self, batching: Batching
    ) -> None:
        session = batching.stage(A, B)

        with ThreadPoolExecutor(max_workers=2) as pool:
            one, two = pool.map(batching.confirm, [session, session])

        assert [b.id for b in batching.records.batches.all()] == [session.id]
        assert [r.name for r in one.rows] == [r.name for r in two.rows] == ["a", "b"]
        assert batching.created() == ["a", "b"]

    def test_a_name_to_fix_refuses_with_nothing_created(self, batching: Batching) -> None:
        session = batching.stage(("★★★.png", png(1)))
        with pytest.raises(ConfirmRefusedError, match=r"Fix 1 name to create the listings."):
            batching.confirm(session)
        assert batching.created() == []
        assert not batching.woken()


class TestRetry:
    def test_a_failed_creation_is_created_and_the_queue_woken(self, batching: Batching) -> None:
        with batching.unwritable_design("a"):
            batch = batching.batch(A)
        assert batch.rows[0].creation == "failed"

        retried = batching.retry(batch, batch.rows[0])

        assert (retried.rows[0].creation, retried.rows[0].ai) == ("created", "queued")
        assert batching.woken()

    @pytest.mark.parametrize("ai", ["failed", "stopped", "cancelled", "cancelled_by_deploy"])
    def test_a_created_row_s_ai_is_requeued(self, batching: Batching, ai: str) -> None:
        batch = batching.batch(A)
        batching.mark(batch, {"ai": ai, "ai_error": "it broke"})

        retried = batching.retry(batch, batch.rows[0])

        assert (retried.rows[0].ai, retried.rows[0].ai_error) == ("queued", None)
        assert batching.woken()

    @pytest.mark.parametrize(
        ("ai", "deleted"), [("queued", False), ("done", False), ("failed", True)]
    )
    def test_a_row_with_nothing_to_retry_is_refused(
        self, batching: Batching, ai: str, *, deleted: bool
    ) -> None:
        batch = batching.batch(A)
        batching.mark(batch, {"ai": ai, "deleted": deleted})

        with pytest.raises(ConflictError, match="a has nothing to retry"):
            batching.retry(batch, batch.rows[0])
        assert batching.rows(batch) == batch.rows
        assert not batching.woken()

    def test_retry_all_creates_failed_rows_then_requeues_failed_ai(
        self, batching: Batching
    ) -> None:
        with batching.unwritable_design("a"):
            batch = batching.batch(A, B)
        batching.mark(batch, {}, {"ai": "failed"})

        retried = retry_batch(batching.workspace, batching.records, batch.id, queue=batching.queue)

        assert [(r.creation, r.ai) for r in retried.rows] == [("created", "queued")] * 2
        assert batching.woken()


class TestSteerAndKeep:
    def test_cancel_stops_the_queued_rows_and_resume_queues_them_again(
        self, batching: Batching
    ) -> None:
        workspace, batches, queue = batching.workspace, batching.records.batches, batching.queue
        batch = batching.batch(A)

        cancelled = cancel_batch(workspace, batches, batch.id, queue=queue)
        assert [row.ai for row in cancelled.rows] == ["stopped"]

        resumed = resume_batch(workspace, batches, batch.id, queue=queue)
        assert [row.ai for row in resumed.rows] == ["queued"]
        assert batching.woken()

    def test_delete_cancels_its_work_then_removes_only_the_record(self, batching: Batching) -> None:
        """A running row's run is asked to stop, which kills its provider call."""
        workspace, batches = batching.workspace, batching.records.batches
        provider = ChainProvider()
        provider.gate("brief")
        market = seeded_market()
        ai = AiCoordinator(
            workspace,
            proposals=ProposalStore(workspace),
            batches=batches,
            providers=lambda _workspace, _ai: [provider],
            market_client=lambda _workspace: market,
        )
        batch = batching.batch(A, B)
        ai.start()
        try:
            wait_for(provider.started["brief"].is_set)
            run = ai.registry.latest("a")
            assert run is not None

            delete_batch(workspace, batching.records, batch.id, queue=ai.queue)

            wait_for(lambda: run.finished)
            assert (run.stop_reason, run.phase) == ("cancelled", "cancelled")
            assert ai.queue.wait_idle(timeout=15)
            assert provider.cancelled == provider.calls == ["brief"]
        finally:
            ai.stop()
        assert batches.all() == []
        assert ai.queue.order() == []
        assert batching.created() == ["a", "b"]
        assert workspace.design_file("a").is_file()

    def test_rename_changes_the_label_only_and_a_blank_keeps_it(self, batching: Batching) -> None:
        workspace, batches = batching.workspace, batching.records.batches
        batch = batching.batch(A)

        renamed = rename_batch(workspace, batches, batch.id, " Autumn drop ")
        assert renamed == batch.model_copy(update={"label": "Autumn drop"})
        assert rename_batch(workspace, batches, batch.id, "  ") == renamed
        assert batches.load(batch.id) == renamed

    def test_mark_reviewed_only_where_there_is_a_listing_to_review(
        self, batching: Batching
    ) -> None:
        workspace, batches = batching.workspace, batching.records.batches
        batch = batching.batch(A)
        row = batch.rows[0].id

        with pytest.raises(BatchRowNotReviewableError, match="a has no listing to review yet"):
            mark_reviewed(workspace, batches, batch.id, row, reviewed=True)
        batching.mark(batch, {"ai": "stopped"})

        assert mark_reviewed(workspace, batches, batch.id, row, reviewed=True).rows[0].reviewed

    def test_a_never_created_row_shows_its_kept_upload(self, batching: Batching) -> None:
        workspace, batches = batching.workspace, batching.records.batches
        with batching.unwritable_design("a"):
            batch = batching.batch(A)
        row = batch.rows[0]
        assert workspace.staging_ids() == []

        assert batch_row_upload(workspace, batches, batch.id, row.id).read_bytes() == png(1)
        workspace.batch_upload_file(batch.id, row.sha256).unlink()
        with pytest.raises(MissingError, match="has no upload kept"):
            batch_row_upload(workspace, batches, batch.id, row.id)


class TestReads:
    def test_recent_batches_lists_batches_and_unconfirmed_sessions_newest_first(
        self, batching: Batching
    ) -> None:
        now = datetime.now(UTC)
        staging = batching.records.staging
        confirmed = batching.batch(A)
        waiting = batching.stage(("c.png", png(3)))
        stale = stage_upload(
            staging,
            LISTING_TEMPLATE,
            [Upload("d.png", BytesIO(png(4)))],
            now=now - timedelta(days=8),
        )

        session, batch = recent_batches(
            batching.workspace, staging, batching.records.batches, now=datetime.now(UTC)
        )

        assert (session.kind, session.id) == ("staging", waiting.id)
        assert (session.standing, session.expires_at) == (None, waiting.expires_at)
        assert (batch.kind, batch.id) == ("batch", confirmed.id)
        assert batch.standing is not None
        assert batch.standing.listings == 1
        assert stale.id not in batching.workspace.staging_ids()

    def test_a_session_kept_for_a_failed_row_is_listed_once_as_its_batch(
        self, batching: Batching
    ) -> None:
        session = batching.stage(A, B)
        with batching.unwritable_design("a"):
            batching.confirm(session)
        batching.records.staging.save(session)  # as if the failed row's upload could not be moved

        recent = recent_batches(
            batching.workspace, batching.records.staging, batching.records.batches
        )

        assert [(entry.kind, entry.id) for entry in recent] == [("batch", session.id)]

    def test_a_listing_s_batch_is_the_newest_live_row_naming_it(self, batching: Batching) -> None:
        workspace, batches = batching.workspace, batching.records.batches
        batch = batching.batch(A)

        found = listing_batch(workspace, batches, "a")

        assert found is not None
        assert (found.batch.id, found.row.id) == (batch.id, batch.rows[0].id)
        assert listing_batch(workspace, batches, "take-a-hike") is None
        batches.mark_deleted("a")
        assert listing_batch(workspace, batches, "a") is None

    def test_a_row_s_proposal_is_judged_as_the_editor_judges_it(self, batching: Batching) -> None:
        workspace = batching.workspace
        (row,) = batching.batch(A).rows
        proposals = ProposalStore(workspace)
        facts = WorkspaceFacts.gather(workspace)

        assert row_proposal(workspace, proposals, row, facts=facts) == (None, [])

        record = seed_proposal(workspace.root, "a")
        judged = ListingAiInputs.read(workspace, "a", facts=facts).judge(record)
        assert row_proposal(workspace, proposals, row, facts=facts) == (
            "stale" if judged.stale.is_stale else "ready",
            judged.stale.reasons if judged.stale.is_stale else [],
        )
        deleted = row.model_copy(update={"deleted": True})
        assert row_proposal(workspace, proposals, deleted, facts=facts) == (None, [])
