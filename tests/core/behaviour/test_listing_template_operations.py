"""Saving, reading, renaming and deleting listing templates, called directly
-- no ``TestClient`` (ADR-0047, template completeness).

Each write takes the template's write lock and re-checks it is still there
once held, so a create and a rename to one name cannot both win and an edit
queued behind a rename cannot recreate the old name. A refused save writes
nothing. What each outcome becomes on the wire (404, 409, 422, a 200 with
``saved: false``) is the listing-templates API tests' business; the
conversion rules themselves are ``listing_templates``' and unit-tested there.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from etsy_listings.core.application.listing_template_library import (
    DraftOrigin,
    TemplateSave,
    create_listing_template,
    delete_listing_template,
    draft_listing_template,
    edit_listing_template,
    list_listing_templates,
    read_listing_template,
    rename_listing_template,
)
from etsy_listings.core.application.refusals import (
    ListingMissingError,
    ReservedListingTemplateNameError,
)
from etsy_listings.core.batches import Batch, BatchRecords, BatchStore, StagingStore, stage_pngs
from etsy_listings.core.errors import MissingError, RefusedError
from etsy_listings.core.listing_templates import ListingTemplateExistsError
from etsy_listings.core.workspace import locks
from etsy_listings.core.workspace.locks import LockDomain
from etsy_listings.core.workspace.workspace import InvalidNameError, Workspace

from tests.support.batches import png, small_print_area, uploads
from tests.support.builders import FIXTURE_LISTING, edit_listing, garment_profile_file
from tests.support.gates import LockGate, contend
from tests.support.source_files import crlf, identity

NAME = "heavyweight-tee"
BLACK = {"template": "flat-lay-01", "colour": "black"}
HAND_EDITED_TEMPLATE = """# Heavyweight tee, black only for now.
garment_profile: comfort-colors-1717
colors: [black]  # more soon
prices:
  S: 349 NOK    # same as the shop
  M: "349 NOK"
etsy:
  renewal: 'manual'
media:
  - {template: flat-lay-01, colour: black}
"""


NO_COLOURS = {"colors": [], "media": ["common-media/size-guide.png"]}


@pytest.fixture
def records(workspace: Workspace) -> BatchRecords:
    return BatchRecords(StagingStore(workspace), BatchStore(workspace))


@pytest.fixture
def saved(workspace: Workspace) -> Path:
    """The fixture listing saved as the listing template :data:`NAME`; its ``template.yaml``."""
    assert _create(workspace).saved
    return workspace.listing_template_file(NAME)


FROM_LISTING = DraftOrigin(listing=FIXTURE_LISTING)


def _create(
    workspace: Workspace,
    name: str = NAME,
    origin: DraftOrigin = FROM_LISTING,
    document: dict[str, Any] | None = None,
) -> TemplateSave:
    return create_listing_template(workspace, name, origin, document=document)


def _local_picture(workspace: Workspace) -> None:
    path = workspace.listing_dir(FIXTURE_LISTING) / "shots" / "back.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (400, 300), (200, 180, 150)).save(path)
    edit_listing(workspace.root, media=[BLACK, "./shots/back.png"])


def _document(workspace: Workspace, name: str = NAME) -> dict[str, Any]:
    return workspace.load_listing_template(name).model_dump(mode="json")


class TestCreate:
    def test_saving_a_listing_writes_the_template_and_answers_it(
        self, workspace: Workspace
    ) -> None:
        outcome = _create(workspace)

        assert outcome.saved
        assert outcome.template is not None
        assert outcome.template.name == NAME
        assert outcome.template.template.colors == ["black", "blue-jean", "ivory", "moss"]
        assert outcome.template.modified_at is not None
        assert workspace.listing_template_names() == [NAME]

    def test_a_taken_name_is_refused_never_suffixed_and_nothing_is_written(
        self, workspace: Workspace, saved: Path
    ) -> None:
        before = saved.read_bytes()
        edit_listing(workspace.root, colors=["black"], media=[BLACK])

        with pytest.raises(ListingTemplateExistsError, match=NAME):
            _create(workspace)
        assert saved.read_bytes() == before
        assert workspace.listing_template_names() == [NAME]

    def test_an_incomplete_listing_answers_its_issues_and_writes_nothing(
        self, workspace: Workspace
    ) -> None:
        edit_listing(workspace.root, **NO_COLOURS)

        outcome = _create(workspace)

        assert (outcome.saved, outcome.template) == (False, None)
        assert (outcome.issues[0].severity, outcome.issues[0].where) == (
            "block",
            "Variants › Colours",
        )
        assert not workspace.listing_template_dir(NAME).exists()

    def test_an_unreadable_local_file_refuses_naming_the_ref(self, workspace: Workspace) -> None:
        edit_listing(workspace.root, media=[BLACK, "./shots/gone.png"])

        with pytest.raises(RefusedError, match=r"\./shots/gone\.png"):
            _create(workspace)
        assert not workspace.listing_templates_dir().exists()

    # An unusable or reserved name is refused before its source, here a missing one, is read.
    @pytest.mark.parametrize(
        ("name", "origin", "refusal", "message"),
        [
            (NAME, DraftOrigin(listing="none-such"), ListingMissingError, "none-such"),
            (NAME, DraftOrigin(template="none"), MissingError, "no listing template 'none'"),
            (
                NAME,
                DraftOrigin(listing=FIXTURE_LISTING, template=NAME),
                RefusedError,
                "exactly one",
            ),
            (NAME, DraftOrigin(), RefusedError, "exactly one"),
            ("../escape", DraftOrigin(listing="none-such"), InvalidNameError, "escape"),
            (
                "draft",
                DraftOrigin(listing="none-such"),
                ReservedListingTemplateNameError,
                "'draft' is reserved",
            ),
        ],
    )
    def test_a_bad_name_or_source_is_refused_with_nothing_written(
        self,
        workspace: Workspace,
        name: str,
        origin: DraftOrigin,
        refusal: type[Exception],
        message: str,
    ) -> None:
        with pytest.raises(refusal, match=message):
            _create(workspace, name, origin)
        assert not workspace.listing_templates_dir().exists()

    def test_edits_made_before_naming_are_what_is_written(self, workspace: Workspace) -> None:
        """A file the edit dropped is not copied."""
        _local_picture(workspace)
        draft = draft_listing_template(workspace, FROM_LISTING)
        document = {**draft.template.model_dump(mode="json"), "colors": ["black"], "media": [BLACK]}

        assert _create(workspace, document=document).saved
        assert workspace.load_listing_template(NAME).colors == ["black"]
        assert not workspace.listing_template_assets_dir(NAME).exists()

    def test_an_edited_document_is_checked_like_an_edit(self, workspace: Workspace) -> None:
        document = draft_listing_template(workspace, FROM_LISTING).template.model_dump(mode="json")

        incomplete = _create(workspace, document={**document, **NO_COLOURS})
        malformed = _create(workspace, document={**document, "brief": "no"})
        with pytest.raises(RefusedError, match=r"\./assets/elsewhere\.png"):
            _create(workspace, document={**document, "media": [BLACK, "./assets/elsewhere.png"]})

        assert not incomplete.saved
        assert not malformed.saved
        assert "brief" in malformed.field_errors
        assert not workspace.listing_templates_dir().exists()


class TestDraftAndRead:
    def test_the_draft_is_the_template_as_it_would_be_saved_and_writes_nothing(
        self, workspace: Workspace
    ) -> None:
        _local_picture(workspace)
        edit_listing(
            workspace.root,
            etsy={"title": "Take A Hike", "description": {"lead": "Retro.", "text": "Cotton."}},
        )

        draft = draft_listing_template(workspace, FROM_LISTING)

        assert (draft.name, draft.modified_at) == ("", None)
        assert draft.source is not None
        assert (draft.source.kind, draft.source.name) == ("listing", FIXTURE_LISTING)
        assert draft.template.media[1] == "./assets/shots/back.png"
        assert [(a.ref, a.source_ref) for a in draft.assets] == [
            ("./assets/shots/back.png", "./shots/back.png")
        ]
        assert draft.garment == "Comfort Colors 1717"
        assert draft.description_composed == "Cotton."
        assert not workspace.listing_templates_dir().exists()

    @pytest.mark.usefixtures("saved")
    def test_a_clone_names_its_source_and_is_created_from_it(self, workspace: Workspace) -> None:
        origin = DraftOrigin(template=NAME)
        clone = draft_listing_template(workspace, origin)
        assert clone.source is not None
        assert (clone.source.kind, clone.source.name) == ("listing-template", NAME)

        assert _create(workspace, "everyday-tee", origin).saved
        assert workspace.listing_template_names() == ["everyday-tee", NAME]

    def test_a_template_reads_back_with_what_the_listing_editor_s_tabs_show(
        self, workspace: Workspace
    ) -> None:
        edit_listing(workspace.root, etsy={"description": {"lead": "", "text": "Cotton."}})
        _create(workspace)

        view = read_listing_template(workspace, NAME)

        assert [(p.size, str(p.amount)) for p in view.resolved_prices[:2]] == [
            ("S", "349 NOK"),
            ("M", "349 NOK"),
        ]
        assert view.garment_profile is not None
        assert view.garment_profile.materials == ["cotton"]
        assert view.description_composed == "Cotton."
        assert view.pricing_plan_name is None

        garment_profile_file(workspace.root, "comfort-colors-1717").unlink()
        broken = read_listing_template(workspace, NAME)
        assert any(issue.severity == "block" for issue in broken.issues)

    @pytest.mark.usefixtures("saved")
    def test_the_index_has_what_a_card_shows_and_leaves_out_files_it_cannot_read(
        self, workspace: Workspace, records: BatchRecords
    ) -> None:
        records.batches.save(_batch(NAME))
        for name, text in (("invalid", "colors: 7\n"), ("not-yaml", "colors: [black\n")):
            workspace.listing_template_dir(name).mkdir()
            workspace.listing_template_file(name).write_text(text, encoding="utf-8")

        [card] = list_listing_templates(workspace, batches=records.batches)

        assert (card.name, card.garment, card.batch_count) == (NAME, "Comfort Colors 1717", 1)
        assert len(card.template.colors) == 4
        assert card.design_minimum is not None


class TestEdit:
    def test_an_incomplete_or_malformed_document_is_not_saved_and_the_file_is_untouched(
        self, workspace: Workspace, saved: Path
    ) -> None:
        before = saved.read_bytes()

        incomplete = edit_listing_template(workspace, NAME, {**_document(workspace), **NO_COLOURS})
        malformed = edit_listing_template(workspace, NAME, {**_document(workspace), "brief": "no"})

        assert (incomplete.saved, malformed.saved) == (False, False)
        assert incomplete.issues[0].where == "Variants › Colours"
        assert "brief" in malformed.field_errors
        assert saved.read_bytes() == before

    @pytest.mark.usefixtures("saved")
    def test_a_complete_document_is_written_and_answered(self, workspace: Workspace) -> None:
        outcome = edit_listing_template(
            workspace, NAME, {**_document(workspace), "colors": ["black"], "media": [BLACK]}
        )
        assert outcome.saved
        assert outcome.template is not None
        assert outcome.template.template.colors == ["black"]
        assert workspace.load_listing_template(NAME).colors == ["black"]

    def test_an_edit_changes_only_the_edited_value_in_the_seller_s_text(
        self, workspace: Workspace, saved: Path
    ) -> None:
        """ADR-0055: the document posted carries every default, but the file
        gains only what the seller changed."""
        saved.write_bytes(crlf(HAND_EDITED_TEMPLATE).encode("utf-8"))
        before = identity(saved)

        assert edit_listing_template(workspace, NAME, _document(workspace)).saved
        assert identity(saved) == before

        edited = {**_document(workspace), "colors": ["black", "moss"]}
        assert edit_listing_template(workspace, NAME, edited).saved
        expected = HAND_EDITED_TEMPLATE.replace("[black]  # more", "[black, moss]  # more")
        assert saved.read_bytes() == crlf(expected).encode("utf-8")


class TestRenameAndDelete:
    def test_rename_moves_the_template_and_its_own_files(self, workspace: Workspace) -> None:
        _local_picture(workspace)
        _create(workspace)

        _rename(workspace, NAME, "everyday-tee")

        assert workspace.listing_template_names() == ["everyday-tee"]
        picture = workspace.listing_template_media_file("everyday-tee", "assets/shots/back.png")
        assert picture.is_file()

    @pytest.mark.usefixtures("saved")
    def test_batches_and_staging_made_from_it_follow_by_name_and_keep_their_frozen_copy(
        self, workspace: Workspace, records: BatchRecords
    ) -> None:
        records.batches.save(_batch(NAME))
        small_print_area(workspace.root)
        session = stage_pngs(records.staging, NAME, uploads(("night-hike.png", png(1))))

        _rename(workspace, NAME, "everyday-tee")

        renamed = {"listing_template": "everyday-tee"}
        assert records.batches.load("b1") == _batch(NAME).model_copy(update=renamed)
        assert records.staging.load(session.id) == session.model_copy(update=renamed)

    @pytest.mark.parametrize(
        ("old", "new", "refusal"),
        [
            (NAME, "everyday-tee", ListingTemplateExistsError),
            (NAME, "../escape", InvalidNameError),
            (NAME, "draft", ReservedListingTemplateNameError),
            ("gone", "x", MissingError),
        ],
        ids=["taken", "not-a-name", "reserved", "missing"],
    )
    @pytest.mark.usefixtures("saved")
    def test_a_refused_rename_moves_nothing(
        self, workspace: Workspace, old: str, new: str, refusal: type[Exception]
    ) -> None:
        _create(workspace, "everyday-tee")

        with pytest.raises(refusal):
            _rename(workspace, old, new)
        assert workspace.listing_template_names() == ["everyday-tee", NAME]

    @pytest.mark.usefixtures("saved")
    def test_the_same_name_changes_nothing(self, workspace: Workspace) -> None:
        _rename(workspace, NAME, NAME)
        assert workspace.listing_template_names() == [NAME]

    @pytest.mark.usefixtures("saved")
    def test_delete_removes_the_template_whatever_was_made_from_it(
        self, workspace: Workspace, records: BatchRecords
    ) -> None:
        records.batches.save(_batch(NAME))

        delete_listing_template(workspace, NAME)

        assert not workspace.listing_template_dir(NAME).exists()
        assert records.batches.load("b1") == _batch(NAME)

    @pytest.mark.parametrize(
        "call",
        [
            lambda workspace: read_listing_template(workspace, "gone"),
            lambda workspace: edit_listing_template(workspace, "gone", {}),
            lambda workspace: delete_listing_template(workspace, "gone"),
            lambda workspace: _rename(workspace, "gone", "x"),
        ],
        ids=["read", "edit", "delete", "rename"],
    )
    def test_a_missing_template_is_refused(
        self, workspace: Workspace, call: Callable[[Workspace], object]
    ) -> None:
        with pytest.raises(MissingError, match="no listing template"):
            call(workspace)
        assert not workspace.listing_templates_dir().exists()


# ------------------------------------------------------- competing writes


class _TemplateGate(LockGate):
    """The process's listing-template locks, with the first one taken once
    :attr:`armed` held at a gate. Setup before that, and every other domain's
    locks, pass straight through."""

    armed = False


@pytest.fixture
def template_lock(monkeypatch: pytest.MonkeyPatch) -> _TemplateGate:
    gate = _TemplateGate("the template")
    real = locks.hold

    def gated(
        workspace: Workspace, domain: LockDomain, name: str, *more: str
    ) -> AbstractContextManager[None]:
        if domain != "listing-template" or not gate.armed:
            return real(workspace, domain, name, *more)
        return gate.around(lambda: real(workspace, domain, name, *more))

    monkeypatch.setattr(locks, "hold", gated)
    return gate


class TestCompetingWrites:
    def test_an_edit_queued_behind_a_rename_finds_the_template_gone(
        self, workspace: Workspace, template_lock: _TemplateGate
    ) -> None:
        """It must not write a fresh ``template.yaml`` under the old name."""
        _create(workspace)
        document = {**_document(workspace), "colors": ["black"], "media": [BLACK]}
        template_lock.armed = True

        rename, edit = contend(
            template_lock,
            lambda: _rename(workspace, NAME, "everyday-tee"),
            lambda: edit_listing_template(workspace, NAME, document),
        )

        assert rename is None
        assert isinstance(edit, MissingError)
        assert workspace.listing_template_names() == ["everyday-tee"]
        assert len(workspace.load_listing_template("everyday-tee").colors) == 4

    def test_a_create_and_a_rename_to_the_same_name_do_not_both_win(
        self, workspace: Workspace, template_lock: _TemplateGate
    ) -> None:
        _create(workspace)
        template_lock.armed = True

        rename, create = contend(
            template_lock,
            lambda: _rename(workspace, NAME, "everyday-tee"),
            lambda: _create(workspace, "everyday-tee", DraftOrigin(template=NAME)),
        )

        assert rename is None
        assert isinstance(create, MissingError | ListingTemplateExistsError)
        assert workspace.listing_template_names() == ["everyday-tee"]

    def test_two_creates_of_one_name_write_it_once(
        self, workspace: Workspace, template_lock: _TemplateGate
    ) -> None:
        template_lock.armed = True

        first, second = contend(
            template_lock,
            lambda: _create(workspace),
            lambda: _create(workspace),
        )

        assert isinstance(first, TemplateSave)
        assert first.saved
        assert isinstance(second, ListingTemplateExistsError)
        assert workspace.listing_template_names() == [NAME]


def _rename(workspace: Workspace, old: str, new: str) -> None:
    rename_listing_template(
        workspace,
        old,
        new,
        records=BatchRecords(StagingStore(workspace), BatchStore(workspace)),
    )


def _batch(template: str) -> Batch:
    now = datetime(2026, 9, 27, 11, 42, tzinfo=UTC)
    return Batch(
        id="b1",
        listing_template=template,
        template={"frozen": True},
        template_saved_at=now,
        label=f"{template} · 27 Sep 11:42",
        created_at=now,
        rows=[],
    )
