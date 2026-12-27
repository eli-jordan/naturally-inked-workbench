"""Reading, editing, renaming and deleting a listing, called directly -- no ``TestClient``.

Each operation owns its coordination: it takes the listing's write lock
around the read-merge-write or the name check and move, re-checks the listing
is still there once it holds it, and carries the files and records that
follow a listing with it. Which files those are is ``test_listing_artifacts``';
what an outcome becomes on the wire (404, 409, a 200 with ``field_errors``) is
the listings API tests' business.

Competing writes are made to overlap through the persistence seam: the first
operation to take the listing's lock holds it at a bounded gate, and its
contender starts only once it has (``tests/support/gates.py``).
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any

import pytest
import yaml

from etsy_listings.core.application.ai.registry import AiRunRegistry
from etsy_listings.core.application.listing_creation import create_listing
from etsy_listings.core.application.listing_edits import edit_listing
from etsy_listings.core.application.listing_identity import (
    Deletion,
    delete_listing,
    rename_listing,
)
from etsy_listings.core.application.listing_reads import (
    ListingView,
    describe_draft,
    list_listings,
    read_listing,
)
from etsy_listings.core.application.refusals import (
    InvalidListing,
    ListingMissingError,
    ListingNameTakenError,
)
from etsy_listings.core.batches import BatchStore
from etsy_listings.core.config.listing import EMPTY_DRAFT
from etsy_listings.core.errors import ConflictError
from etsy_listings.core.market import snapshot as market_snapshot
from etsy_listings.core.workspace.listing_documents import ListingDocuments
from etsy_listings.core.workspace.workspace import InvalidNameError, Workspace

from tests.support.ai_runs import has_proposal, seed_proposal, seed_snapshot
from tests.support.builders import FIXTURE_LISTING
from tests.support.builders import edit_listing as edit_listing_file
from tests.support.gates import LockGate, contend
from tests.support.listings import (
    ai_run,
    applied,
    batch_naming,
    batch_rows,
    etsy_reports,
)

NAME = FIXTURE_LISTING


def _document(workspace: Workspace, name: str = NAME) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(
        workspace.listing_file(name).read_text(encoding="utf-8")
    )
    return loaded


def _blocks(view: ListingView) -> set[str]:
    return {issue.where for issue in view.issues if issue.severity == "block"}


def _read(workspace: Workspace, etsy: dict[int, str] | None = None) -> ListingView:
    return read_listing(workspace, NAME, etsy_states=etsy_reports(etsy))


def _edit(workspace: Workspace, patch: dict[str, Any], name: str = NAME) -> InvalidListing | None:
    return edit_listing(workspace, name, patch, batches=BatchStore(workspace))


def _rename(
    workspace: Workspace, new: str, old: str = NAME, runs: AiRunRegistry | None = None
) -> None:
    rename_listing(
        workspace, old, new, batches=BatchStore(workspace), ai_runs=runs or AiRunRegistry()
    )


def _delete(
    workspace: Workspace,
    name: str = NAME,
    runs: AiRunRegistry | None = None,
    etsy: dict[int, str] | None = None,
) -> Deletion:
    return delete_listing(
        workspace,
        name,
        batches=BatchStore(workspace),
        ai_runs=runs or AiRunRegistry(),
        etsy_states=etsy_reports(etsy),
    )


# ------------------------------------------------------------------ reads


class TestReadListing:
    def test_describes_the_listing_on_disk_and_what_it_still_needs(
        self, workspace: Workspace
    ) -> None:
        view = _read(workspace)

        assert (view.name, view.status, view.gestures) == (NAME, "draft", ("delete",))
        assert view.listing.colors == ["black", "blue-jean", "ivory", "moss"]
        assert view.field_errors == {}
        assert view.modified_at is not None
        assert view.garment_profile is not None
        assert view.design_content_hash is not None
        assert view.resolved_prices
        assert {price.size for price in view.resolved_prices} <= set(view.listing.prices)
        # Blank copy is a business blocker, from `check_listing` itself.
        assert any(
            i.tab == "details" and i.severity == "block" and "title" in i.message.lower()
            for i in view.issues
        )

    def test_a_missing_listing_is_refused(self, workspace: Workspace) -> None:
        with pytest.raises(ListingMissingError):
            read_listing(workspace, "does-not-exist", etsy_states=etsy_reports())

    def test_asks_etsy_about_a_published_listing(self, workspace: Workspace) -> None:
        applied(workspace, etsy_listing_id=555)

        view = _read(workspace, {555: "active"})

        assert (view.status, view.gestures) == ("live", ("retire",))
        assert view.etsy_listing_id == 555

    def test_a_pricing_plan_that_will_not_load_prices_as_though_there_were_none(
        self, workspace: Workspace
    ) -> None:
        plain = _read(workspace)
        broken = workspace.pricing_plans_dir() / "broken.yaml"
        broken.parent.mkdir(parents=True, exist_ok=True)
        broken.write_bytes(b"name: [unclosed\n")
        edit_listing_file(workspace.root, pricing_plan="pricing-plans/broken.yaml")

        view = _read(workspace)

        assert view.pricing_plan_name is None
        assert view.resolved_prices == plain.resolved_prices


class TestDescribeDraft:
    def test_the_empty_draft_blocks_on_each_thing_still_to_pick(self, workspace: Workspace) -> None:
        view = describe_draft(workspace, EMPTY_DRAFT)

        assert {"Artwork", "Pricing", "Variants › Colours"} <= _blocks(view)
        assert (view.name, view.status, view.gestures) == ("", "draft", ())

    def test_an_incomplete_candidate_is_described_as_it_stands_and_not_written(
        self, workspace: Workspace
    ) -> None:
        candidate = {
            "garment_profile": "comfort-colors-1717",
            "design": {"default": "designs/take-a-hike.png"},
            "colors": ["black"],
            "brief": "",
            "media": [],
        }
        before = sorted((workspace.root / "listings").iterdir())

        view = describe_draft(workspace, candidate)

        assert view.field_errors == {}
        assert view.listing.colors == ["black"]
        assert "Pricing" in _blocks(view)
        assert "Variants › Colours" not in _blocks(view)
        assert sorted((workspace.root / "listings").iterdir()) == before

    def test_a_malformed_candidate_answers_field_errors_over_the_empty_draft(
        self, workspace: Workspace
    ) -> None:
        """Incomplete is described; malformed is not (ADR-0043), so there is
        nothing but the empty draft to describe beside the errors."""
        view = describe_draft(workspace, {"colors": ["black"], "prices": {"S": 349}})

        assert view.field_errors
        assert view.listing.colors == []


class TestListListings:
    def test_asks_etsy_once_for_every_row(self, workspace: Workspace) -> None:
        applied(workspace, etsy_listing_id=555)
        asked: list[list[int]] = []
        etsy = etsy_reports({555: "active"})

        def counting(ids: Any) -> Any:
            asked.append(list(ids))
            return etsy(ids)

        rows = list_listings(workspace, etsy_states=counting)

        assert [(r.name, r.status) for r in rows] == [(NAME, "live")]
        assert asked == [[555]]

    def test_a_lockfile_only_row_is_one_block_and_no_gestures(self, workspace: Workspace) -> None:
        applied(workspace, etsy_listing_id=555)
        workspace.listing_file(NAME).unlink()

        [row] = list_listings(workspace, etsy_states=etsy_reports())

        assert row.listing is None
        assert [i.severity for i in row.issues] == ["block"]
        assert row.gestures == ()


# ------------------------------------------------------------------ edits


class TestEditListing:
    def test_merges_a_slice_of_etsy_over_its_siblings(self, workspace: Workspace) -> None:
        """Each editor tab owns a slice of ``etsy:``; one tab's autosave must
        not erase what another wrote."""
        _edit(workspace, {"etsy": {"title": "Take A Hike Tee"}})
        _edit(workspace, {"etsy": {"tags": ["hiking"]}})

        written = _document(workspace)["etsy"]
        assert (written["title"], written["tags"]) == ("Take A Hike Tee", ["hiking"])

    def test_pinning_one_designs_placement_keeps_the_others(self, workspace: Workspace) -> None:
        """Deploy's "Use Printify's placement" patches only the design that drifted."""
        art = "designs/take-a-hike.png"
        pin = {"x": 0.5, "y": 0.4, "scale": 1}
        _edit(workspace, {"design": {"on-light": art, "on-dark": art}})
        _edit(workspace, {"printify_placement": {"on-light": pin}})
        _edit(workspace, {"printify_placement": {"on-dark": pin}})

        assert sorted(_document(workspace)["printify_placement"]) == ["on-dark", "on-light"]

    def test_an_incomplete_edit_is_written(self, workspace: Workspace) -> None:
        """ADR-0043: an incomplete listing is still the seller's to save."""
        assert _edit(workspace, {"colors": [], "media": []}) is None
        assert (_document(workspace)["colors"], _document(workspace)["media"]) == ([], [])

    def test_a_malformed_edit_answers_field_errors_and_writes_nothing(
        self, workspace: Workspace
    ) -> None:
        before = workspace.listing_file(NAME).read_bytes()

        refused = _edit(workspace, {"prices": {"S": "not-a-price"}})

        assert isinstance(refused, InvalidListing)
        assert any(key.startswith("prices") for key in refused.field_errors)
        assert workspace.listing_file(NAME).read_bytes() == before

    def test_a_null_lifecycle_removes_the_key(self, workspace: Workspace) -> None:
        """Un-retire and Cancel delete the key rather than writing ``active``."""
        _edit(workspace, {"lifecycle": "retired"})
        assert _document(workspace)["lifecycle"] == "retired"

        _edit(workspace, {"lifecycle": None})

        assert "lifecycle" not in _document(workspace)

    def test_a_missing_listing_is_refused(self, workspace: Workspace) -> None:
        with pytest.raises(ListingMissingError):
            _edit(workspace, {"brief": "x"}, name="does-not-exist")

        assert not workspace.listing_dir("does-not-exist").exists()

    def test_cancelling_a_pending_delete_brings_its_batch_rows_back(
        self, workspace: Workspace
    ) -> None:
        """The listing never went, so the rows the delete marked return -- only once the
        lifecycle actually changes."""
        # As batch creation writes it: the design keyed, the form
        # `BatchStore.restore_listing` matches a row's design against.
        edit_listing_file(workspace.root, design={"default": "designs/take-a-hike.png"})
        applied(workspace, product_id="abc123")
        store = batch_naming(workspace, "b1", NAME)

        def deleted() -> bool:
            return batch_rows(store, "b1")[0].deleted

        _delete(workspace)
        assert deleted()
        _edit(workspace, {"brief": "Still pending."})
        assert deleted()
        _edit(workspace, {"lifecycle": None})
        assert not deleted()


# ---------------------------------------------------------------- rename


class TestRenameListing:
    def test_takes_its_files_and_batch_rows_along_and_forgets_its_ai_run(
        self, workspace: Workspace
    ) -> None:
        """A new listing given the old name must not reattach to the old one's run."""
        seed_proposal(workspace.root, NAME)
        store = batch_naming(workspace, "b1", NAME, "someone-else")
        runs, run = ai_run(NAME, finished=True)

        _rename(workspace, "hike-away", runs=runs)

        assert workspace.listing_names() == ["hike-away"]
        assert has_proposal(workspace.root, "hike-away")
        assert not has_proposal(workspace.root, NAME)
        assert [row.name for row in batch_rows(store, "b1")] == ["hike-away", "someone-else"]
        assert (runs.latest(NAME), run.stop_reason) == (None, None)

    def test_the_same_name_changes_nothing(self, workspace: Workspace) -> None:
        """Blur commits an unchanged name constantly."""
        runs, run = ai_run(NAME, finished=True)

        _rename(workspace, NAME, runs=runs)

        assert workspace.listing_file(NAME).is_file()
        assert runs.latest(NAME) is run

    @pytest.mark.parametrize(
        ("old", "new", "refusal"),
        [
            (NAME, "taken", ListingNameTakenError),
            ("no-such", "whatever", ListingMissingError),
            (NAME, "../elsewhere", InvalidNameError),
        ],
        ids=["name-taken", "missing", "not-a-path-segment"],
    )
    def test_a_refused_rename_changes_nothing(
        self, workspace: Workspace, old: str, new: str, refusal: type[Exception]
    ) -> None:
        workspace.listing_dir("taken").mkdir(parents=True)
        seed_proposal(workspace.root, NAME)
        store = batch_naming(workspace, "b1", NAME)

        with pytest.raises(refusal):
            _rename(workspace, new, old=old)

        assert workspace.listing_names() == [NAME]
        assert has_proposal(workspace.root, NAME)
        assert [row.name for row in batch_rows(store, "b1")] == [NAME]


# ---------------------------------------------------------------- delete


class TestDeleteListing:
    @pytest.mark.parametrize("remote", [False, True], ids=["no-remotes", "remotes"])
    def test_is_wiped_unless_an_apply_has_remotes_to_retract(
        self, workspace: Workspace, *, remote: bool
    ) -> None:
        """The market snapshot and the proposal go now either way."""
        if remote:
            applied(workspace, product_id="abc123")
        seed_snapshot(workspace.root, NAME)
        seed_proposal(workspace.root, NAME)

        assert _delete(workspace) == Deletion(wiped=not remote, etsy_state=None)

        if remote:
            assert _document(workspace)["lifecycle"] == "deleted"
        else:
            assert not workspace.listing_dir(NAME).exists()
        assert market_snapshot.load(workspace, NAME) is None
        assert not has_proposal(workspace.root, NAME)

    def test_a_published_listing_is_refused_and_nothing_changes(self, workspace: Workspace) -> None:
        """ADR-0035: retire it instead."""
        applied(workspace, etsy_listing_id=555)
        seed_proposal(workspace.root, NAME)
        store = batch_naming(workspace, "b1", NAME)
        runs, run = ai_run(NAME)
        before = workspace.listing_file(NAME).read_bytes()

        with pytest.raises(ConflictError, match="published"):
            _delete(workspace, runs=runs, etsy={555: "active"})

        assert workspace.listing_file(NAME).read_bytes() == before
        assert has_proposal(workspace.root, NAME)
        assert not batch_rows(store, "b1")[0].deleted
        assert (run.stop_reason, runs.latest(NAME)) == (None, run)

    def test_a_draft_etsy_listing_may_be_deleted(self, workspace: Workspace) -> None:
        applied(workspace, etsy_listing_id=555)

        assert _delete(workspace, etsy={555: "draft"}) == Deletion(wiped=False, etsy_state="draft")

    def test_its_batch_rows_are_marked_deleted_and_then_its_ai_run_is_stopped(
        self, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = batch_naming(workspace, "b1", NAME, "someone-else")
        runs, run = ai_run(NAME)
        rows_at_stop: list[list[bool]] = []
        stop = run.request_stop

        def request_stop(reason: Any) -> None:
            rows_at_stop.append([row.deleted for row in batch_rows(store, "b1")])
            stop(reason)

        monkeypatch.setattr(run, "request_stop", request_stop)

        _delete(workspace, runs=runs)

        assert rows_at_stop == [[True, False]]
        assert run.stop_reason == "cancelled"
        assert run.cancel_event.is_set()

    def test_forgets_the_listings_finished_ai_run(self, workspace: Workspace) -> None:
        """A new listing given the name must not reattach to it."""
        runs, _run = ai_run(NAME, finished=True)

        _delete(workspace, runs=runs)

        assert runs.latest(NAME) is None

    def test_a_missing_listing_is_refused_and_touches_no_batch_row(
        self, workspace: Workspace
    ) -> None:
        store = batch_naming(workspace, "b1", "gone")
        runs, run = ai_run("gone", finished=True)

        with pytest.raises(ListingMissingError):
            _delete(workspace, name="gone", runs=runs)

        assert not batch_rows(store, "b1")[0].deleted
        assert runs.latest("gone") is run


# ------------------------------------------------------- competing writes


@pytest.fixture
def listing_lock(monkeypatch: pytest.MonkeyPatch) -> LockGate:
    """Arms a gate on the listings' persistence seam: the first operation to
    take a listing's lock holds it until the test releases it."""
    gate = LockGate("the listing")
    real = ListingDocuments.lock

    def gated(self: ListingDocuments, name: str, *more: str) -> AbstractContextManager[None]:
        return gate.around(lambda: real(self, name, *more))

    monkeypatch.setattr(ListingDocuments, "lock", gated)
    return gate


class TestCompetingWrites:
    def test_two_concurrent_edits_both_land(
        self, workspace: Workspace, listing_lock: LockGate
    ) -> None:
        first, second = contend(
            listing_lock,
            lambda: _edit(workspace, {"brief": "A sunset hike."}),
            lambda: _edit(workspace, {"etsy": {"title": "Take A Hike Tee"}}),
        )

        assert (first, second) == (None, None)
        written = _document(workspace)
        assert written["brief"] == "A sunset hike."
        assert written["etsy"]["title"] == "Take A Hike Tee"

    def test_an_edit_queued_behind_a_rename_finds_the_listing_gone(
        self, workspace: Workspace, listing_lock: LockGate
    ) -> None:
        """It must not write a fresh ``listing.yaml`` under the old name."""
        rename, edit = contend(
            listing_lock,
            lambda: _rename(workspace, "hike-away"),
            lambda: _edit(workspace, {"brief": "Too late."}),
        )

        assert rename is None
        assert isinstance(edit, ListingMissingError)
        assert not workspace.listing_dir(NAME).exists()
        assert _document(workspace, "hike-away").get("brief") != "Too late."

    def test_a_create_and_a_rename_to_the_same_name_do_not_both_win(
        self, workspace: Workspace, listing_lock: LockGate
    ) -> None:
        document = _document(workspace)

        rename, create = contend(
            listing_lock,
            lambda: _rename(workspace, "fresh"),
            lambda: create_listing(workspace, "fresh", document),
        )

        assert rename is None
        assert isinstance(create, ListingNameTakenError)
        assert not workspace.listing_dir(NAME).exists()
        assert workspace.listing_file("fresh").is_file()
