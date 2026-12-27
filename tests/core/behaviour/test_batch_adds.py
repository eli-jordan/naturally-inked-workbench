"""Adding designs to a batch that already exists, through the operations the
batch pages call (Batches section spec, *Adding designs*, *Refusals*).

An add is a staging session that names its batch. Confirming it appends rows
to that batch and creates their listings from the batch's frozen template.
What is on disk afterwards is the assertion.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest

from etsy_listings.core.application.batch_staging import (
    StagingEdit,
    edit_staging,
    read_staging,
    stage_batch_upload,
)
from etsy_listings.core.application.batch_workflow import delete_batch, recent_batches
from etsy_listings.core.application.listing_template_library import (
    delete_listing_template,
    rename_listing_template,
)
from etsy_listings.core.application.refusals import AiDraftingBlockedError
from etsy_listings.core.batches import (
    AddPendingError,
    Batch,
    ConfirmRefusedError,
    StagingRefusedError,
    StagingSession,
    Upload,
    review,
)
from etsy_listings.core.errors import MissingError, RefusedError

from tests.support.batches import (
    LISTING_TEMPLATE,
    LOCAL_PICTURE,
    Batching,
    crash_at_write,
    png,
    uploads,
)

A, B, C, D = ((f"{name}.png", png(seed)) for seed, name in enumerate("abcd", start=1))


@pytest.fixture
def batch(batching: Batching) -> Batch:
    """A batch of one design, ``a``."""
    return batching.batch(A)


class TestConfirmAnAdd:
    def test_new_rows_join_the_end_of_the_same_batch_and_queue(self, batching: Batching) -> None:
        batch = batching.batch(A, B)

        added = batching.confirm(batching.stage_add(batch, C, D))

        assert added.model_copy(update={"rows": added.rows[:2]}) == batch
        assert [(r.name, r.creation, r.ai) for r in added.rows] == [
            (name, "created", "queued") for name in "abcd"
        ]
        assert batching.workspace.design_file("c").read_bytes() == png(3)
        assert batching.listing("d")["design"] == {"default": "designs/d.png"}
        assert batching.records.batches.all() == [added]
        assert batching.workspace.staging_ids() == []
        assert batching.queue.order() == [(batch.id, row.id) for row in added.rows]

    @pytest.mark.parametrize("change", ["edited", "renamed", "deleted"])
    def test_added_listings_match_the_batch_whatever_became_of_its_template(
        self, batching: Batching, batch: Batch, change: str
    ) -> None:
        workspace = batching.workspace
        if change == "edited":
            batching.edit_template()
        elif change == "renamed":
            rename_listing_template(workspace, LISTING_TEMPLATE, "tee", records=batching.records)
        else:
            delete_listing_template(workspace, LISTING_TEMPLATE)

        session = batching.stage_add(batch, B)
        assert (session.template, session.template_saved_at) == (
            batch.template,
            batch.template_saved_at,
        )
        batching.confirm(session)

        before, after = batching.listing("a"), batching.listing("b")
        assert after["colors"] == before["colors"] == ["black", "blue-jean", "ivory", "moss"]
        assert after["media"] == before["media"]
        first, second = (
            (workspace.listing_dir(name) / "assets" / LOCAL_PICTURE).read_bytes() for name in "ab"
        )
        assert first == second

    def test_rows_drafting_stopped_or_held_by_a_deploy_are_left_as_they_were(
        self, batching: Batching
    ) -> None:
        batch = batching.batch(A, B, C)
        states = ["running", "stopped", "cancelled_by_deploy"]
        batching.mark(batch, *({"ai": ai} for ai in states))

        added = batching.confirm(batching.stage_add(batch, D))

        assert [r.ai for r in added.rows] == [*states, "queued"]
        assert batching.queue.order() == [(batch.id, added.rows[-1].id)]
        assert batching.woken()

    @pytest.mark.parametrize("refusal", ["ai-blocked", "batch-gone"])
    def test_a_refused_add_writes_nothing(
        self, batching: Batching, batch: Batch, refusal: str
    ) -> None:
        session = batching.stage_add(batch, B)
        if refusal == "ai-blocked":
            batching.workspace.brief_prompt_file().unlink()
            with pytest.raises(AiDraftingBlockedError):
                batching.confirm(session)
            assert batching.records.batches.all() == [batch]
        else:
            batching.records.batches.remove(batch.id)
            with pytest.raises(ConfirmRefusedError, match="no longer exists"):
                batching.confirm(session)
            assert batching.records.batches.all() == []

        assert batching.created() == ["a"]
        assert not batching.workspace.design_file("b").exists()
        assert batching.workspace.staging_ids() == [session.id]

    def test_a_second_confirm_finds_the_add_gone_and_creates_nothing(
        self, batching: Batching, batch: Batch
    ) -> None:
        session = batching.stage_add(batch, B)
        batching.confirm(session)

        with pytest.raises(MissingError, match="no staging session"):
            batching.confirm(session)

        assert [row.name for row in batching.rows(batch)] == ["a", "b"]
        assert batching.created() == ["a", "b"]

    # Thirteen durable writes for two added rows: each kept upload, the batch record, then
    # per row the claim, the design, the owned picture, listing.yaml and "created".
    @pytest.mark.parametrize("crash_at", range(1, 14))
    def test_confirming_again_after_a_crash_at_any_write_never_duplicates_a_listing(
        self,
        batching: Batching,
        batch: Batch,
        monkeypatch: pytest.MonkeyPatch,
        crash_at: int,
    ) -> None:
        session = batching.stage_add(batch, B, C)
        with crash_at_write(monkeypatch, crash_at):
            batching.confirm(session)

        added = batching.confirm(session)

        assert [(row.name, row.creation, row.ai) for row in added.rows] == [
            (name, "created", "queued") for name in "abc"
        ]
        assert batching.created() == ["a", "b", "c"]
        assert batching.workspace.staging_ids() == []

    def test_a_failed_added_row_is_retried_after_the_add_has_gone(
        self, batching: Batching, batch: Batch
    ) -> None:
        with batching.unwritable_design("b"):
            added = batching.confirm(batching.stage_add(batch, B))
        assert added.rows[-1].creation == "failed"
        assert batching.workspace.staging_ids() == []

        retried = batching.retry(batch, added.rows[-1])

        assert (retried.rows[-1].creation, retried.rows[-1].ai) == ("created", "queued")
        assert batching.workspace.design_file("b").read_bytes() == png(2)


class TestDesignsAlreadyInTheBatch:
    def test_an_identical_design_is_flagged_and_refuses_the_confirm_until_removed(
        self, batching: Batching, batch: Batch
    ) -> None:
        session = batching.stage_add(batch, ("a copy.png", png(1)), B)

        rows = review(batching.workspace, session)
        assert [(row.state, row.message) for row in rows] == [
            ("invalid", "Already in this batch as a."),
            ("ready", None),
        ]
        with pytest.raises(ConfirmRefusedError, match="Remove 1 design already in this batch"):
            batching.confirm(session)
        assert batching.rows(batch) == batch.rows

        self._edit(batching, session, StagingEdit(remove=[rows[0].id]))

        assert [row.name for row in batching.confirm(session).rows] == ["a", "b"]
        assert batching.created() == ["a", "b"]

    def test_a_deleted_row_s_design_is_not_flagged_and_its_file_is_reused(
        self, batching: Batching, batch: Batch
    ) -> None:
        batching.records.batches.mark_deleted("a")
        session = batching.stage_add(batch, ("again.png", png(1)))

        (row,) = review(batching.workspace, session)
        assert (row.state, row.reuse) == ("ready", "a")
        added = batching.confirm(session)

        assert [(r.name, r.design, r.deleted) for r in added.rows] == [
            ("a", "a", True),
            ("again", "a", False),
        ]
        assert len({r.id for r in added.rows}) == 2

    def test_a_design_from_outside_the_batch_is_reused(
        self, batching: Batching, batch: Batch
    ) -> None:
        batching.workspace.design_file("fjord-mornings").write_bytes(png(5))

        added = batching.confirm(batching.stage_add(batch, ("fjord.png", png(5))))

        assert (added.rows[-1].name, added.rows[-1].design) == ("fjord", "fjord-mornings")
        assert batching.listing("fjord")["design"] == {"default": "designs/fjord-mornings.png"}

    def test_a_name_the_batch_holds_is_suffixed_and_a_typed_one_is_refused(
        self, batching: Batching, batch: Batch
    ) -> None:
        session = batching.stage_add(batch, ("a.png", png(2)), ("b.png", png(3)))
        typed = self._edit(batching, session, StagingEdit(names={session.rows[1].id: "a"}))

        generated, clash = review(batching.workspace, typed)
        assert (generated.name, generated.note) == (
            "a-2",
            "Taken by a listing in this batch; it will be saved as a-2",
        )
        assert (clash.state, clash.message) == ("name", "a is already a listing in this batch.")

    def _edit(
        self, batching: Batching, session: StagingSession, edit: StagingEdit
    ) -> StagingSession:
        return edit_staging(batching.workspace, batching.records.staging, session.id, edit)


class TestOneAddPerBatch:
    def test_an_add_staged_meanwhile_is_found_again_before_saving(
        self, batching: Batching, batch: Batch
    ) -> None:
        """Both adds pass the first check; the one whose upload ends second is refused by the
        check repeated under the batch's lock, and leaves nothing behind."""
        first: list[str] = []

        class Meanwhile(BytesIO):
            def read(self, size: int | None = -1, /) -> bytes:
                if not first:
                    first.append(batching.stage_add(batch, C).id)
                return super().read(size)

        with pytest.raises(AddPendingError) as refused:
            stage_batch_upload(batching.records, batch.id, [Upload("b.png", Meanwhile(png(2)))])

        assert refused.value.session == first[0]
        assert batching.workspace.staging_ids() == first

    def test_a_second_add_is_refused_while_one_is_pending_and_the_batch_names_it(
        self, batching: Batching, batch: Batch
    ) -> None:
        pending = batching.stage_add(batch, B)

        with pytest.raises(AddPendingError) as refused:
            batching.stage_add(batch, C)

        assert refused.value.session == pending.id
        assert batching.workspace.staging_ids() == [pending.id]
        assert self._listed(batching) == [("batch", batch.id, pending.id)]

    def test_an_unknown_batch_is_refused_with_nothing_staged(self, batching: Batching) -> None:
        with pytest.raises(MissingError, match="no batch"):
            stage_batch_upload(batching.records, "0123abcd", uploads(A))
        assert batching.workspace.staging_ids() == []

    def test_deleting_the_batch_removes_its_pending_add(
        self, batching: Batching, batch: Batch
    ) -> None:
        batching.stage_add(batch, B)
        waiting = batching.stage(C)

        delete_batch(batching.workspace, batching.records, batch.id, queue=batching.queue)

        assert batching.records.batches.all() == []
        assert batching.workspace.staging_ids() == [waiting.id]

    def test_an_expired_add_goes_and_leaves_the_batch(
        self, batching: Batching, batch: Batch
    ) -> None:
        week_old = datetime.now(UTC) - timedelta(days=8)
        stage_batch_upload(batching.records, batch.id, uploads(B), now=week_old)

        assert self._listed(batching) == [("batch", batch.id, None)]
        assert batching.workspace.staging_ids() == []
        assert batching.rows(batch) == batch.rows
        batching.stage_add(batch, B)

    def _listed(self, batching: Batching) -> list[tuple[str, str, str | None]]:
        records = batching.records
        listed = recent_batches(batching.workspace, records.staging, records.batches)
        return [(entry.kind, entry.id, entry.pending_add) for entry in listed]


class TestTheAddSession:
    def test_it_takes_the_batch_label_and_refuses_a_label_edit(
        self, batching: Batching, batch: Batch
    ) -> None:
        staging = batching.records.staging
        session = batching.stage_add(batch, B)
        assert (session.batch, session.label) == (batch.id, batch.label)
        assert session.id != batch.id

        edit = StagingEdit(label="Autumn drop", remove=[session.rows[0].id])
        with pytest.raises(RefusedError, match="renamed from its own page"):
            edit_staging(batching.workspace, staging, session.id, edit)

        assert read_staging(batching.workspace, staging, session.id) == session

    def test_more_than_25_designs_are_refused_before_staging(
        self, batching: Batching, batch: Batch
    ) -> None:
        with pytest.raises(StagingRefusedError) as refused:
            batching.stage_add(batch, *[(f"d{n}.png", png(n)) for n in range(10, 41)])

        assert refused.value.message == "This upload has 31 PNGs."
        assert refused.value.remedy == (
            "A batch takes up to 25 at a time: choose 25 now and add the rest after. "
            "Nothing was uploaded or changed."
        )
        assert batching.workspace.staging_ids() == []

    def test_a_record_written_before_adds_existed_still_starts_a_batch(
        self, batching: Batching
    ) -> None:
        session = batching.stage(A)
        path = batching.workspace.staging_session_file(session.id)
        document = json.loads(path.read_text(encoding="utf-8"))
        del document["batch"]
        path.write_text(json.dumps(document), encoding="utf-8")

        loaded = read_staging(batching.workspace, batching.records.staging, session.id)
        assert loaded.batch is None
        assert batching.confirm(session).id == session.id
