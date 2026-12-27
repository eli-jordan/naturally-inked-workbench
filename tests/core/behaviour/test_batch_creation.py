"""Confirming a staging session (spec *Confirming a batch*, *Frozen staging*; name allocation,
idempotent row creation).

What is on disk afterwards is the assertion: the listings, their designs and
their files. A crash is simulated at the writes a crash can split: the atomic
rename every file ends in, and the batch record's save.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from datetime import UTC, datetime
from io import BytesIO
from typing import Any

import pytest

from etsy_listings.core.batches import ConfirmRefusedError, Upload, creation, retry_row, stage_pngs
from etsy_listings.core.config.defaults import Defaults
from etsy_listings.core.workspace import locks
from etsy_listings.core.workspace.locks import LockDomain
from etsy_listings.core.workspace.trees import remove_tree
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.batches import (
    LISTING_TEMPLATE,
    LOCAL_PICTURE,
    Batching,
    crash_at_write,
    png,
)
from tests.support.builders import copy_listing

HIKE, CEDAR, LAKE = DESIGNS = (
    ("Night Hike Club.png", png(1)),
    ("cedar-trail.png", png(2)),
    ("lake_loop.png", png(3)),
)
NAMELESS = [("★★★.png", png(8)), ("☆☆☆.png", png(9))]
NAMES = ["night-hike-club", "cedar-trail", "lake-loop"]


class TestConfirm:
    def test_each_design_becomes_an_ordinary_listing_and_staging_goes(
        self, batching: Batching
    ) -> None:
        workspace = batching.workspace
        session = batching.stage(*DESIGNS)

        batch = batching.confirm(session)

        assert [(row.name, row.creation) for row in batch.rows] == [
            (name, "created") for name in NAMES
        ]
        assert batching.created() == sorted(NAMES)
        listing = batching.listing("night-hike-club")
        assert listing["design"] == {"default": "designs/night-hike-club.png"}
        assert (listing["brief"], listing["etsy"]["title"], listing["etsy"]["tags"]) == ("", "", [])
        assert listing["colors"] == ["black", "blue-jean", "ivory", "moss"]
        assert workspace.design_file("night-hike-club").read_bytes() == png(1)
        assert workspace.load_listing("night-hike-club").media[-1] == (
            "./assets/shots/size-chart.png"
        )
        assert (workspace.listing_dir("night-hike-club") / "assets" / LOCAL_PICTURE).is_file()
        assert not workspace.staging_dir(session.id).exists()
        assert batching.rows(batch) == batch.rows

    def test_invalid_rows_are_left_out_and_do_not_block(self, batching: Batching) -> None:
        batch = batching.batch(HIKE, ("sketch.png", png(9, mode="RGB")))

        assert [row.name for row in batch.rows] == ["night-hike-club"]
        assert batching.created() == ["night-hike-club"]

    @pytest.mark.parametrize(("unnamed", "said"), [(1, "Fix 1 name to"), (2, "Fix 2 names to")])
    def test_a_name_problem_refuses_with_nothing_written(
        self, batching: Batching, unnamed: int, said: str
    ) -> None:
        session = batching.stage(HIKE, *NAMELESS[:unnamed])

        with pytest.raises(ConfirmRefusedError, match=f"{said} create the listings."):
            batching.confirm(session)

        assert batching.created() == []
        assert batching.records.batches.load(session.id) is None

    def test_a_shared_ref_that_broke_since_staging_refuses_confirm(
        self, batching: Batching
    ) -> None:
        session = batching.stage(HIKE)
        batching.workspace.garment_profile_file("comfort-colors-1717").unlink()

        with pytest.raises(ConfirmRefusedError, match="can no longer make listings"):
            batching.confirm(session)

        assert batching.created() == []

    def test_a_name_claimed_between_staging_and_confirm_gets_a_fresh_suffix(
        self, batching: Batching
    ) -> None:
        session = batching.stage(*DESIGNS)
        copy_listing(batching.workspace.root, "cedar-trail")

        batch = batching.confirm(session)

        assert [row.name for row in batch.rows] == ["night-hike-club", "cedar-trail-2", "lake-loop"]
        assert batching.listing("cedar-trail-2")["design"] == {
            "default": "designs/cedar-trail-2.png"
        }
        assert batching.listing("cedar-trail")["design"] == {"default": "designs/take-a-hike.png"}

    def test_every_row_is_created_against_the_shop_the_batch_started_with(
        self, batching: Batching, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The template's prices are NOK. Switching the shop to EUR halfway
        through must not fail the rows still to create."""
        live = batching.workspace
        euros = live.defaults.model_dump()
        euros["etsy"]["currency"] = "EUR"
        real = creation._create
        currencies: list[str] = []

        def create(workspace: Workspace, *args: Any) -> Any:
            currencies.append(workspace.defaults.etsy.currency)
            row = real(workspace, *args)
            live.defaults = Defaults.model_validate(euros)
            return row

        monkeypatch.setattr(creation, "_create", create)

        batch = batching.batch(*DESIGNS)

        assert currencies == ["NOK", "NOK", "NOK"]
        assert [row.creation for row in batch.rows] == ["created"] * 3


class TestDesignReuse:
    """Identical bytes already under ``designs/`` are reused, not written again
    (spec, *Content deduplication*)."""

    def test_a_design_already_in_designs_is_referenced_under_the_staged_name(
        self, batching: Batching
    ) -> None:
        batching.workspace.design_file("fjord-mornings").write_bytes(png(4))

        batch = batching.batch(("fjord-mornings-final.png", png(4)), CEDAR)

        assert [(row.name, row.design) for row in batch.rows] == [
            ("fjord-mornings-final", "fjord-mornings"),
            ("cedar-trail", "cedar-trail"),
        ]
        assert batching.listing("fjord-mornings-final")["design"] == {
            "default": "designs/fjord-mornings.png"
        }
        assert not batching.workspace.design_file("fjord-mornings-final").exists()

    def test_the_same_artwork_in_a_second_batch_makes_a_new_suffixed_listing(
        self, batching: Batching
    ) -> None:
        batching.batch(CEDAR)

        (row,) = batching.batch(CEDAR).rows

        assert (row.name, row.design, row.creation) == ("cedar-trail-2", "cedar-trail", "created")
        assert batching.listing("cedar-trail-2")["design"] == {"default": "designs/cedar-trail.png"}
        assert batching.created() == ["cedar-trail", "cedar-trail-2"]
        assert not batching.workspace.design_file("cedar-trail-2").exists()

    def test_a_reusing_row_that_must_be_suffixed_at_confirm_keeps_the_design(
        self, batching: Batching
    ) -> None:
        batching.workspace.design_file("fjord-mornings").write_bytes(png(4))
        session = batching.stage(("fjord-mornings-final.png", png(4)))
        copy_listing(batching.workspace.root, "fjord-mornings-final")

        (row,) = batching.confirm(session).rows

        assert (row.name, row.design) == ("fjord-mornings-final-2", "fjord-mornings")


class TestFailureAndRetry:
    def test_a_write_failure_on_one_row_leaves_the_others_and_retry_creates_it(
        self, batching: Batching
    ) -> None:
        with batching.unwritable_design("cedar-trail"):
            batch = batching.batch(*DESIGNS)

        assert [(row.name, row.creation) for row in batch.rows] == [
            ("night-hike-club", "created"),
            ("cedar-trail", "failed"),
            ("lake-loop", "created"),
        ]
        failed = batch.rows[1]
        assert (failed.error or "").startswith("Couldn't write designs/cedar-trail.png: ")
        # The input moved beside the batch, so staging could go.
        assert not batching.workspace.staging_dir(batch.id).exists()

        assert batching.retry(batch, failed).rows[1].creation == "created"
        assert batching.workspace.design_file("cedar-trail").read_bytes() == png(2)
        assert batching.created() == sorted(NAMES)

    def test_a_row_whose_name_was_taken_after_it_wrote_its_design_keeps_that_design(
        self, batching: Batching, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = batching.stage(CEDAR)
        listing_yaml = 5
        with crash_at_write(monkeypatch, listing_yaml):
            batching.confirm(session)
        assert batching.workspace.design_file("cedar-trail").is_file()
        assert not batching.workspace.listing_file("cedar-trail").exists()
        remove_tree(batching.workspace.listing_dir("cedar-trail"))
        copy_listing(batching.workspace.root, "cedar-trail")

        (row,) = batching.confirm(session).rows

        assert (row.name, row.design, row.creation) == ("cedar-trail-2", "cedar-trail", "created")
        assert not batching.workspace.design_file("cedar-trail-2").exists()

    # Sixteen durable writes for three rows: the batch record, then per row
    # the claim, the design, the owned picture, listing.yaml and "created".
    @pytest.mark.parametrize("crash_at", range(1, 17))
    def test_confirming_again_after_a_crash_at_any_write_never_duplicates_a_listing(
        self, batching: Batching, monkeypatch: pytest.MonkeyPatch, crash_at: int
    ) -> None:
        workspace, records = batching.workspace, batching.records
        session = batching.stage(*DESIGNS)
        with crash_at_write(monkeypatch, crash_at):
            batching.confirm(session)

        batch = batching.confirm(session)
        batch = retry_row(workspace, records.staging, records.batches, session.id, batch.rows[0].id)

        assert [row.creation for row in batch.rows] == ["created"] * 3
        assert batching.created() == sorted(NAMES)
        assert sorted(p.stem for p in workspace.designs_dir().iterdir()) == sorted(
            [*NAMES, "take-a-hike"]
        )


class ReadBy(BytesIO):
    """An upload that calls ``first`` when its bytes are first read."""

    def __init__(self, data: bytes, first: Callable[[], None]) -> None:
        super().__init__(data)
        self._first: Callable[[], None] | None = first

    def read(self, size: int | None = -1, /) -> bytes:
        if self._first is not None:
            first, self._first = self._first, None
            first()
        return super().read(size)


class TestFrozenTemplate:
    def test_capture_observes_the_template_lock_but_upload_does_not_hold_it(
        self, batching: Batching, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        held: list[str] = []
        acquired: list[str] = []
        real = locks.hold

        @contextlib.contextmanager
        def hold(at: Workspace, domain: LockDomain, name: str, *more: str):
            with real(at, domain, name, *more):
                if domain == "listing-template":
                    acquired.append(name)
                    held.append(name)
                    batching.edit_template()
                try:
                    yield
                finally:
                    held.clear()

        monkeypatch.setattr(locks, "hold", hold)

        def uploading() -> None:
            assert (acquired, held) == ([LISTING_TEMPLATE], [])

        self._confirms_as(batching, uploading, colours=["black"], picture=png(99))

    @pytest.mark.parametrize("change", ["edit", "delete", "rename"])
    def test_template_content_is_frozen_before_the_upload_is_read(
        self, batching: Batching, change: str
    ) -> None:
        workspace = batching.workspace
        path = workspace.listing_template_file(LISTING_TEMPLATE)
        saved = path.stat().st_mtime

        def changing() -> None:
            if change == "delete":
                workspace.remove_listing_template(LISTING_TEMPLATE)
            elif change == "rename":
                path.parent.rename(workspace.listing_template_dir("renamed-tee"))
            else:
                batching.edit_template()
                os.utime(path, (saved + 60, saved + 60))

        self._confirms_as(
            batching,
            changing,
            colours=["black", "blue-jean", "ivory", "moss"],
            picture=(path.parent / "assets" / LOCAL_PICTURE).read_bytes(),
            saved=saved,
        )

    def _confirms_as(
        self,
        batching: Batching,
        uploading: Callable[[], None],
        *,
        colours: list[str],
        picture: bytes,
        saved: float | None = None,
    ) -> None:
        """Staging with ``uploading`` called mid-upload makes a listing with these parts."""
        workspace = batching.workspace
        upload = Upload("cedar-trail.png", ReadBy(png(2), uploading))
        session = stage_pngs(batching.records.staging, LISTING_TEMPLATE, [upload])
        if saved is None:
            saved = workspace.listing_template_file(LISTING_TEMPLATE).stat().st_mtime
        assert session.template_saved_at == datetime.fromtimestamp(saved, tz=UTC)

        batching.confirm(session)

        assert batching.listing("cedar-trail")["colors"] == colours
        copied = workspace.listing_dir("cedar-trail") / "assets" / LOCAL_PICTURE
        assert copied.read_bytes() == picture
