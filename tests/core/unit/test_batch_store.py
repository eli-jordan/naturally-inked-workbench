"""`BatchStore`'s listing hooks and review flag: a row follows its listing's current name, is
marked deleted with it, and is marked reviewed only while there is a listing to review.

A row names its listing exactly, as a proposal record does: two listings
differing only in case can coexist on a case-sensitive filesystem, and
renaming or deleting one must not reach the other's row.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

import pytest

from etsy_listings.core.batches import (
    Batch,
    BatchRow,
    BatchStore,
    ImageFlag,
    NotReviewableError,
    SetupAnswer,
)
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace

CREATED = datetime(2026, 9, 27, 11, 42, tzinfo=UTC)
KEPT = SetupAnswer(choice="listing", had={"pricing_plan": "pricing-plans/sale.yaml"})
USED = SetupAnswer(choice="batch", had={"text": "Its own words"})


def _row(name: str, **fields: Any) -> BatchRow:
    values: dict[str, Any] = {
        "id": f"row-{name}",
        "creation": "created",
        "ai": "done",
        "design": name,
    } | fields
    return BatchRow(
        sha256="0" * 64,
        sources=[f"{name}.png"],
        base=name,
        name=name,
        **values,
    )


def _save(store: BatchStore, batch_id: str, *rows: BatchRow) -> None:
    store.save(
        Batch(
            id=batch_id,
            listing_template="heavyweight-tee",
            template={},
            template_saved_at=CREATED,
            label=batch_id,
            created_at=CREATED,
            rows=list(rows),
        )
    )


def _rows(store: BatchStore, batch_id: str = "b1") -> list[BatchRow]:
    batch = store.load(batch_id)
    assert batch is not None
    return batch.rows


def _each(store: BatchStore, field: str, batch_id: str = "b1") -> list[Any]:
    return [getattr(row, field) for row in _rows(store, batch_id)]


def _flags(store: BatchStore) -> list[list[tuple[str, str | None]]]:
    return [[(flag.image, flag.version) for flag in flags] for flags in _each(store, "flags")]


@pytest.fixture
def store(workspace: Workspace) -> BatchStore:
    """Holds batch ``b1`` with two drafted listings, ``cedar`` and ``lake``."""
    store = BatchStore(workspace)
    _save(store, "b1", _row("cedar"), _row("lake"))
    return store


# ---------------------------------------------------------------- rename


def test_renaming_a_listing_renames_its_row_in_every_batch(store: BatchStore) -> None:
    _save(store, "b2", _row("lake"), _row("cedar"))
    _save(store, "b3", _row("cedar", deleted=True))
    store.flag("b1", "row-cedar", "cafe", "v1")
    store.answer("b1", "row-cedar", "pricing", KEPT)

    store.rename_listing("cedar", "ridge")

    assert _each(store, "name") == ["ridge", "lake"]
    assert _each(store, "design") == ["cedar", "lake"]
    assert _each(store, "flags") == [[ImageFlag(image="cafe", version="v1")], []]
    assert _each(store, "setup") == [{"pricing": KEPT}, {}]
    assert _each(store, "name", "b2") == ["lake", "ridge"]
    # A deleted row names a listing that is gone; a new one given the name
    # is not its listing.
    assert _each(store, "name", "b3") == ["cedar"]


def test_a_rename_or_a_delete_matches_the_exact_name_not_its_casefold(store: BatchStore) -> None:
    _save(store, "b1", _row("cedar"), _row("Cedar"))

    store.mark_deleted("Cedar")
    assert _each(store, "deleted") == [False, True]

    _save(store, "b1", _row("cedar"), _row("Cedar"))
    store.rename_listing("Cedar", "ridge")
    assert _each(store, "name") == ["cedar", "ridge"]

    store.rename_listing("cedar", "Cedar")
    assert _each(store, "name") == ["Cedar", "ridge"]


def test_a_rename_that_fails_leaves_the_rows_alone(store: BatchStore) -> None:
    """The listings API moves the directory inside `following_rename`; a
    move refused there -- the new name taken -- must not rename the rows."""
    with pytest.raises(FileExistsError), store.following_rename("cedar", "ridge"):
        raise FileExistsError("ridge")

    assert _each(store, "name") == ["cedar", "lake"]


# ---------------------------------------------------------------- delete and restore


@pytest.mark.parametrize(
    ("was", "deleted", "ai"),
    [
        ({"ai": "queued"}, True, "cancelled"),
        # Its run is asked to stop by the delete, and records its own end.
        ({"ai": "running"}, True, "running"),
        ({"creation": "failed", "ai": None}, False, None),
    ],
    ids=["queued", "running", "never-created"],
)
def test_deleting_a_listing_marks_its_row_and_takes_it_out_of_the_queue(
    store: BatchStore, was: dict[str, Any], *, deleted: bool, ai: str | None
) -> None:
    _save(store, "b1", _row("cedar", **was), _row("lake", ai="queued"))

    store.mark_deleted("cedar")

    assert _each(store, "deleted") == [deleted, False]
    assert _each(store, "ai") == [ai, "queued"]


def test_a_restore_brings_back_only_the_rows_for_that_listing_s_design(store: BatchStore) -> None:
    """A row for an earlier listing wiped under the same name names another
    design, and stays deleted."""
    _save(store, "b1", _row("cedar", deleted=True))
    _save(store, "b2", _row("cedar", deleted=True, design="cedar-old"))

    store.restore_listing("cedar", "designs/cedar.png")

    assert _each(store, "deleted") == [False]
    assert _each(store, "deleted", "b2") == [True]


# ---------------------------------------------------------------- review, flags and answers


def test_a_flag_takes_the_approval_away_and_approving_takes_the_flags_off(
    store: BatchStore,
) -> None:
    for row in ("row-cedar", "row-lake"):
        store.review("b1", row, reviewed=True)
    assert _each(store, "reviewed") == [True, True]

    store.flag("b1", "row-cedar", "cafe", "v1")
    store.flag("b1", "row-cedar", "./clip.mp4", None)
    assert _flags(store) == [[("cafe", "v1"), ("./clip.mp4", None)], []]
    assert _each(store, "reviewed") == [False, True]

    store.review("b1", "row-cedar", reviewed=False)
    assert len(_flags(store)[0]) == 2

    store.review("b1", "row-cedar", reviewed=True)
    assert _flags(store) == [[], []]
    assert _each(store, "reviewed") == [True, True]

    store.review("b1", "row-cedar", reviewed=False)
    assert _each(store, "reviewed") == [False, True]


def test_an_image_is_flagged_as_the_picture_it_has_now_until_its_flag_is_taken_off(
    store: BatchStore,
) -> None:
    store.flag("b1", "row-cedar", "fence", "v1")
    store.flag("b1", "row-cedar", "cafe", "v1")
    store.flag("b1", "row-cedar", "cafe", "v2")
    assert _flags(store)[0] == [("fence", "v1"), ("cafe", "v2")]

    store.unflag("b1", "row-cedar", "cafe")
    store.unflag("b1", "row-cedar", "never-flagged")

    assert _flags(store)[0] == [("fence", "v1")]
    assert _each(store, "reviewed") == [False, False]


def test_images_that_left_the_gallery_take_their_flags_with_them(store: BatchStore) -> None:
    for name in ("cedar", "lake"):
        store.flag("b1", f"row-{name}", "cafe", "v1")
    store.flag("b1", "row-cedar", "fence", "v1")

    store.drop_flags("cedar", {"cafe", "never-flagged"})

    assert _flags(store) == [[("fence", "v1")], [("cafe", "v1")]]


def test_an_answer_is_kept_for_its_part_until_it_is_dropped(store: BatchStore) -> None:
    store.review("b1", "row-cedar", reviewed=True)

    store.answer("b1", "row-cedar", "pricing", KEPT)
    store.answer("b1", "row-cedar", "description", USED)
    assert _rows(store)[0].setup == {"pricing": KEPT, "description": USED}

    store.answer("b1", "row-cedar", "pricing", None)
    store.answer("b1", "row-cedar", "garment", None)
    assert _rows(store)[0].setup == {"description": USED}
    assert _rows(store)[0].reviewed


CHANGES = {
    "review": lambda store, batch, row: store.review(batch, row, reviewed=True),
    "flag": lambda store, batch, row: store.flag(batch, row, "cafe", "v1"),
    "unflag": lambda store, batch, row: store.unflag(batch, row, "cafe"),
    "answer": lambda store, batch, row: store.answer(batch, row, "pricing", KEPT),
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_a_row_with_no_listing_to_look_at_is_refused_and_left_as_it_was(
    store: BatchStore, change: Any
) -> None:
    rows = [_row("queued", ai="queued"), _row("gone", deleted=True)]
    _save(store, "b1", *rows)

    for row in rows:
        with pytest.raises(NotReviewableError):
            change(store, "b1", row.id)
    for batch, unknown in (("b1", "row-nope"), ("nope", "row-queued")):
        with pytest.raises(KeyError):
            change(store, batch, unknown)

    assert _rows(store) == rows


# ---------------------------------------------------------------- deployed


def test_a_deploy_approves_the_listing_s_row_in_every_batch_and_takes_its_flags_off(
    store: BatchStore,
) -> None:
    for name in ("cedar", "lake"):
        store.flag("b1", f"row-{name}", "cafe", "v1")
    _save(store, "b2", _row("cedar", ai="failed"))

    store.mark_deployed("cedar")

    assert _flags(store) == [[], [("cafe", "v1")]]
    assert _each(store, "reviewed") == [True, False]
    assert _each(store, "reviewed", "b2") == [True]


def test_a_deploy_leaves_a_row_the_seller_could_not_approve(store: BatchStore) -> None:
    """A CLI apply beside the UI server's queue can deploy a listing whose
    row is still drafting; a deleted row's listing is not this one."""
    gone = _row("cedar", id="row-cedar-deleted", deleted=True)
    _save(store, "b1", _row("cedar", ai="running"), gone)

    store.mark_deployed("cedar")

    assert _each(store, "reviewed") == [False, False]


# ---------------------------------------------------------------- storage


def test_batches_and_rows_persist_in_state_db(store: BatchStore, workspace: Workspace) -> None:
    def status() -> tuple[Any, ...]:
        with state_db(workspace).read() as conn:
            return conn.execute("SELECT id, label, status FROM batches").fetchone()

    assert workspace.state_db_file().is_file()
    assert status() == ("b1", "b1", "in_review")
    with state_db(workspace).read() as conn:
        rows = conn.execute(
            "SELECT batch_id, row_id, position, listing_name FROM batch_rows ORDER BY position"
        ).fetchall()
    assert rows == [("b1", "row-cedar", 0, "cedar"), ("b1", "row-lake", 1, "lake")]

    store.review("b1", "row-cedar", reviewed=True)
    store.review("b1", "row-lake", reviewed=True)
    assert status() == ("b1", "b1", "complete")


def test_remove_forgets_the_record_and_its_directory(
    store: BatchStore, workspace: Workspace
) -> None:
    workspace.batch_upload_file("b1", "0" * 64).parent.mkdir(parents=True)

    store.remove("b1")

    assert store.load("b1") is None
    assert store.all() == []
    assert not workspace.batch_dir("b1").exists()
    with state_db(workspace).read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM batches").fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM batch_rows").fetchone() == (0,)


def test_a_row_saved_before_flags_existed_loads_without_any(
    store: BatchStore, workspace: Workspace
) -> None:
    _save(store, "b1", _row("cedar", reviewed=True))
    with state_db(workspace).write() as conn:
        conn.execute(
            "UPDATE batch_rows SET payload_json = json_remove(payload_json, '$.flags', '$.setup')"
        )

    (row,) = _rows(store)
    assert (row.name, row.reviewed, row.flags, row.setup) == ("cedar", True, [], {})


@pytest.mark.parametrize("payload", ["not json", '{"schema": 99}'])
def test_unreadable_or_unknown_schema_batch_is_no_batch(
    store: BatchStore, workspace: Workspace, payload: str
) -> None:
    with state_db(workspace).write() as conn:
        conn.execute("UPDATE batches SET payload_json = ?", (payload,))

    assert store.load("b1") is None
    assert store.all() == []


def test_changes_to_one_row_and_to_two_at_the_same_time_all_land(
    store: BatchStore, workspace: Workspace
) -> None:
    def flag(write: tuple[str, str]) -> int:
        local = BatchStore(workspace)
        local.flag("b1", *write, "v1")
        return len(_rows(local))

    writes = [(row, f"image-{n}") for n in range(8) for row in ("row-cedar", "row-lake")]
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert set(pool.map(flag, writes)) == {2}

    images = [{image for image, _ in flags} for flags in _flags(store)]
    assert images == [{f"image-{n}" for n in range(8)}] * 2


def test_approvals_at_the_same_time_all_land(store: BatchStore, workspace: Workspace) -> None:
    names = [f"item-{n}" for n in range(6)]
    _save(store, "b1", *map(_row, names))

    def approve(name: str) -> None:
        BatchStore(workspace).review("b1", f"row-{name}", reviewed=True)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(approve, names))

    assert _each(store, "reviewed") == [True] * 6


def test_stores_over_one_workspace_share_a_record_s_lock(workspace: Workspace) -> None:
    """The engine makes its own store to mark a deploy; it must wait on the
    UI server's store mid-write rather than interleave with it."""
    first = BatchStore(workspace)
    second = BatchStore(Workspace.discover(root_override=workspace.root))
    taken = threading.Event()

    def try_second() -> None:
        with second.lock("b1"):
            taken.set()

    with first.lock("b1"):
        waiter = threading.Thread(target=try_second)
        waiter.start()
        assert not taken.wait(0.2)
    waiter.join(5)
    assert taken.is_set()
