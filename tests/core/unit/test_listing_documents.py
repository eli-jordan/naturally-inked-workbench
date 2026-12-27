"""``listing.yaml``'s one reader and writer, and the listing's lock.

Every writer of a listing document takes this lock. Competing writers are
made to overlap with threads and a held lock, not left to timing.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from etsy_listings.core.workspace.listing_documents import (
    Document,
    ListingDocuments,
    ListingMissingError,
    ListingNameTakenError,
)
from etsy_listings.core.workspace.workspace import InvalidNameError, Workspace

from tests.support.builders import FIXTURE_LISTING as NAME
from tests.support.builders import edit_listing
from tests.support.refusals import refuse_reads
from tests.support.source_files import crlf, identity


@pytest.fixture
def documents(workspace: Workspace) -> ListingDocuments:
    return ListingDocuments(workspace)


def a_document(**over: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "garment_profile": "comfort-colors-1717",
        "design": {"default": "designs/take-a-hike.png"},
        "colors": ["black"],
        "brief": "",
        "prices": {"S": "349 NOK"},
        "media": [],
    }
    document.update(over)
    return document


def _on_disk(workspace: Workspace, name: str = NAME) -> Document:
    loaded: Document = yaml.safe_load(workspace.listing_file(name).read_text(encoding="utf-8"))
    return loaded


def test_a_name_is_taken_by_a_listing_or_by_what_one_left_behind(
    workspace: Workspace, documents: ListingDocuments
) -> None:
    """A new listing over a leftover directory would inherit the old one's remote ids."""
    leftover = workspace.listing_dir("half-deleted")
    leftover.mkdir(parents=True)
    (leftover / "state.lock.json").write_text("{}", encoding="utf-8")

    for name, exists, free in [
        (NAME, True, False),
        ("half-deleted", False, False),
        ("never-made", False, True),
    ]:
        assert (documents.exists(name), documents.is_free(name)) == (exists, free)


class TestRead:
    def test_reads_the_document_as_written(
        self, workspace: Workspace, documents: ListingDocuments
    ) -> None:
        assert documents.read(NAME) == _on_disk(workspace)

    def test_a_missing_listing_is_refused(self, documents: ListingDocuments) -> None:
        with pytest.raises(ListingMissingError):
            documents.read("never-made")

    def test_waits_out_a_replace_in_progress(
        self, documents: ListingDocuments, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Windows refuses to open a file mid-replace. A read lands on the
        editor's autosave often enough that it must retry, not fail."""
        sleeps = refuse_reads(monkeypatch, times=2)

        assert documents.read(NAME)["colors"]
        assert len(sleeps) == 2


class TestEdit:
    def test_writes_what_the_change_returns(
        self, workspace: Workspace, documents: ListingDocuments
    ) -> None:
        written = documents.edit(NAME, lambda raw: {**raw, "brief": "A sunset hike."})

        assert written is not None
        assert written["brief"] == "A sunset hike."
        assert _on_disk(workspace)["brief"] == "A sunset hike."

    def test_a_declined_or_raising_change_writes_nothing(
        self, workspace: Workspace, documents: ListingDocuments
    ) -> None:
        before = workspace.listing_file(NAME).read_bytes()

        def refuse(raw: Document) -> Document:
            raise ValueError("no")

        assert documents.edit(NAME, lambda raw: None) is None
        with pytest.raises(ValueError, match="no"):
            documents.edit(NAME, refuse)
        assert workspace.listing_file(NAME).read_bytes() == before

    def test_an_edit_applies_to_a_document_broken_by_hand(
        self, workspace: Workspace, documents: ListingDocuments
    ) -> None:
        documents.write(NAME, a_document())
        broken = workspace.listing_file(NAME)
        broken.write_text(broken.read_text(encoding="utf-8") + "colours: [teal]\n", "utf-8")

        documents.edit(NAME, lambda raw: {**raw, "brief": "A sunset hike."})

        assert _on_disk(workspace)["brief"] == "A sunset hike."
        assert _on_disk(workspace)["colours"] == ["teal"]

    def test_a_missing_listing_is_refused_and_not_recreated(
        self, workspace: Workspace, documents: ListingDocuments
    ) -> None:
        with pytest.raises(ListingMissingError):
            documents.edit("never-made", lambda raw: raw)
        assert not workspace.listing_dir("never-made").exists()

    def test_keeps_non_ascii_text_readable(
        self, workspace: Workspace, documents: ListingDocuments
    ) -> None:
        """A seller opens ``listing.yaml`` by hand; ``Ærø`` must not become
        an escape sequence there."""
        documents.edit(NAME, lambda raw: {**raw, "brief": "Hike on Ærø"})

        assert "Hike on Ærø" in workspace.listing_file(NAME).read_text(encoding="utf-8")

    def test_an_edit_waiting_for_the_lock_reads_what_the_holder_wrote(
        self, workspace: Workspace, documents: ListingDocuments
    ) -> None:
        """Two read-merge-writes interleaved would lose the first. The second
        must read inside the lock, after the first has written."""
        finished = threading.Event()

        def second() -> None:
            documents.edit(
                NAME, lambda raw: {**raw, "etsy": {**raw["etsy"], "title": "Take A Hike Tee"}}
            )
            finished.set()

        with documents.lock(NAME):
            waiting = threading.Thread(target=second)
            waiting.start()
            assert not finished.wait(0.2), "the edit did not wait for the lock"
            documents.edit(NAME, lambda raw: {**raw, "brief": "A sunset hike."})
        waiting.join(timeout=5)

        written = _on_disk(workspace)
        assert written["brief"] == "A sunset hike."
        assert written["etsy"]["title"] == "Take A Hike Tee"


class TestCreate:
    def test_writes_a_new_listing_and_answers_its_path(
        self, workspace: Workspace, documents: ListingDocuments
    ) -> None:
        path = documents.create("fresh", a_document())

        assert path == workspace.listing_file("fresh")
        assert _on_disk(workspace, "fresh") == a_document()

    @pytest.mark.parametrize(
        ("name", "error"),
        [
            # Refused for its name before the malformed price is looked at.
            (NAME, ListingNameTakenError),
            ("bad-money", ValidationError),
            ("../escape", InvalidNameError),
        ],
    )
    def test_a_refused_listing_writes_nothing(
        self, workspace: Workspace, documents: ListingDocuments, name: str, error: type[Exception]
    ) -> None:
        def files() -> dict[Path, bytes]:
            paths = (path for path in workspace.root.rglob("*") if path.is_file())
            return {path: path.read_bytes() for path in paths}

        before = files()
        with pytest.raises(error):
            documents.create(name, a_document(prices={"S": 349}))
        assert files() == before
        assert not workspace.listing_dir("bad-money").exists()


class TestWrite:
    def test_refuses_duplicate_entry_ids(self, documents: ListingDocuments) -> None:
        entry = {"id": "same", "template": "flat-lay-01", "colour": "black"}
        with pytest.raises(ValidationError, match="gallery positions 1 and 2"):
            documents.write(NAME, a_document(media=[entry, entry]))

    def test_assigns_stable_distinct_ids_to_mockups(self, documents: ListingDocuments) -> None:
        entry = {"template": "flat-lay-01", "colour": "black"}
        documents.write(
            NAME,
            a_document(media=[entry, entry, "common-media/care.png"]),
        )
        saved = documents.read(NAME)
        assert [entry["id"] for entry in saved["media"][:2]] == [
            "flat-lay-01-black",
            "flat-lay-01-black-2",
        ]
        documents.edit(NAME, lambda raw: raw)
        assert documents.read(NAME) == saved

    def test_replaces_a_document_already_there(
        self, workspace: Workspace, documents: ListingDocuments
    ) -> None:
        documents.write(NAME, a_document(brief="Rewritten."))

        assert _on_disk(workspace)["brief"] == "Rewritten."


LAYERS = "./layers/flat-lay-01-black.yaml"
BARE = {"id": "flat-lay-01-black", "template": "flat-lay-01", "colour": "black"}
LAYERED = {**BARE, "layers": LAYERS}


def _drop_the_key(raw: Document) -> Document:
    raw["media"][0].pop("layers")
    return raw


class TestLayerFileLifecycle:
    """Spec, *Lifecycle*: removing an image from the gallery deletes its layer file in the same
    save, whichever writer removes it."""

    @pytest.fixture
    def layer_file(self, workspace: Workspace, documents: ListingDocuments) -> Path:
        documents.write(NAME, a_document(media=[LAYERED]))
        documents.edit(NAME, lambda raw: raw, layers={LAYERED["id"]: LAYERS})
        path = workspace.layer_file(NAME, "flat-lay-01-black")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"layers: []\n")
        return path

    @pytest.mark.parametrize(
        ("save", "layers"),
        [
            (lambda d: d.write(NAME, a_document(media=[])), []),
            (lambda d: d.edit(NAME, lambda raw: {**raw, "media": []}), []),
            (lambda d: d.edit(NAME, lambda raw: raw, layers={LAYERED["id"]: None}), ["no key"]),
            (lambda d: d.write(NAME, a_document(media=[LAYERED], brief="Rewritten.")), [LAYERS]),
            # Only the layer-file routes set or clear ``layers:``: a gallery saved from a page
            # loaded before the first layer save does not know the key, and must not lose it.
            (lambda d: d.write(NAME, a_document(media=[BARE], brief="Rewritten.")), [LAYERS]),
            (lambda d: d.edit(NAME, _drop_the_key), [LAYERS]),
            (
                lambda d: d.write(
                    NAME,
                    a_document(
                        media=[
                            {**BARE, "layers": "./y.yaml"},
                            {**BARE, "id": "other", "layers": "./x.yaml"},
                        ]
                    ),
                ),
                [LAYERS, "no key"],
            ),
        ],
        ids=[
            "write-without-the-entry",
            "edit-dropping-the-entry",
            "clearing-its-layers",
            "write-keeping-the-entry",
            "write-omitting-the-key",
            "edit-dropping-the-key",
            "write-naming-other-files",
        ],
    )
    def test_the_layer_file_stays_exactly_while_its_entry_names_it(
        self,
        documents: ListingDocuments,
        layer_file: Path,
        save: Callable[[ListingDocuments], object],
        layers: list[str],
    ) -> None:
        save(documents)

        media = documents.read(NAME)["media"]
        assert [entry.get("layers", "no key") for entry in media] == layers
        assert layer_file.exists() == (LAYERS in layers)
        if layer_file.exists():
            assert layer_file.read_bytes() == b"layers: []\n"

    def test_a_refused_write_keeps_the_layer_file(
        self, documents: ListingDocuments, layer_file: Path
    ) -> None:
        with pytest.raises(ValidationError):
            documents.write(NAME, a_document(media=[], colors="not a list"))

        assert layer_file.exists()

    def test_a_layers_path_outside_the_listing_is_never_deleted(
        self, workspace: Workspace, documents: ListingDocuments
    ) -> None:
        """A hand-edited path is a validation issue, not something to delete."""
        outside = workspace.root / "designs" / "take-a-hike.png"
        edit_listing(workspace.root, NAME, media=[{**BARE, "layers": "designs/take-a-hike.png"}])

        documents.write(NAME, a_document(media=[]))

        assert documents.read(NAME)["media"] == []
        assert outside.exists()


class TestLock:
    """Scope, case and name checks are the keyed locks' own
    (``test_workspace_locks.py``)."""

    def test_a_holder_may_take_it_again(self, documents: ListingDocuments) -> None:
        """A rename holds the lock and moves the proposal, whose store takes
        it too."""
        with documents.lock(NAME), documents.lock(NAME, "hike-away"):
            documents.edit(NAME, lambda raw: {**raw, "brief": "Nested."})

        assert documents.read(NAME)["brief"] == "Nested."


HAND_EDITED = """\
# Hiking tee -- kept apart from the batch ones.
garment_profile: comfort-colors-1717
design: { default: designs/take-a-hike.png }   # flow style
colors: [black, ivory]
brief: >
  Retro 70s sunset mountain scene.
  Text reads "TAKE A HIKE".
prices:
  S: 349 NOK   # matches the shop
  M: 349 NOK
etsy:
  title: 'Take A Hike'
  tags: []
media:
  - { id: flat-lay-01-black, template: flat-lay-01, colour: black }
"""


class TestSourcePreservation:
    """ADR-0055: an edit changes the edited value and no other byte."""

    @pytest.fixture
    def hand_edited(self, workspace: Workspace) -> Path:
        path = workspace.listing_file(NAME)
        path.write_bytes(crlf(HAND_EDITED).encode("utf-8"))
        return path

    def test_an_edit_keeps_comments_quotes_flow_style_and_crlf(
        self, documents: ListingDocuments, hand_edited: Path
    ) -> None:
        documents.edit(NAME, lambda raw: {**raw, "etsy": {**raw["etsy"], "title": "Hike Tee"}})

        expected = HAND_EDITED.replace("'Take A Hike'", "'Hike Tee'")
        assert hand_edited.read_bytes() == crlf(expected).encode("utf-8")

    def test_an_edit_that_changes_nothing_leaves_the_file_alone(
        self, documents: ListingDocuments, hand_edited: Path
    ) -> None:
        before = identity(hand_edited)

        documents.edit(NAME, lambda raw: {**raw, "colors": ["black", "ivory"]})

        assert identity(hand_edited) == before
        assert hand_edited.read_bytes() == crlf(HAND_EDITED).encode("utf-8")

    def test_in_place_callback_changes_are_persisted(
        self, documents: ListingDocuments, hand_edited: Path
    ) -> None:
        def change(raw: Document) -> Document:
            raw["brief"] = "A sunset hike."
            raw["etsy"]["title"] = "Hike Tee"
            return raw

        returned = documents.edit(NAME, change)

        saved = documents.read(NAME)
        assert (saved["brief"], saved["etsy"]["title"]) == ("A sunset hike.", "Hike Tee")
        assert saved["design"] == {"default": "designs/take-a-hike.png"}
        assert returned == saved
        assert b"# Hiking tee" in hand_edited.read_bytes()

    def test_in_place_noop_does_not_replace_or_canonicalize(
        self, documents: ListingDocuments, hand_edited: Path
    ) -> None:
        before = identity(hand_edited)

        def change(raw: Document) -> Document:
            raw["etsy"]["tags"].append("temporary")
            raw["etsy"]["tags"].clear()
            return raw

        returned = documents.edit(NAME, change)

        assert returned == documents.read(NAME)
        assert identity(hand_edited) == before
        assert hand_edited.read_bytes() == crlf(HAND_EDITED).encode("utf-8")

    def test_writing_over_an_existing_document_edits_it_in_place(
        self, documents: ListingDocuments, hand_edited: Path
    ) -> None:
        document = yaml.safe_load(HAND_EDITED)
        document["media"].append({"template": "flat-lay-01", "colour": "ivory"})

        documents.write(NAME, document)

        expected = HAND_EDITED.replace(
            "  - { id: flat-lay-01-black, template: flat-lay-01, colour: black }\n",
            "  - { id: flat-lay-01-black, template: flat-lay-01, colour: black }\n"
            "  - id: flat-lay-01-ivory\n    template: flat-lay-01\n    colour: ivory\n",
        )
        assert hand_edited.read_bytes() == crlf(expected).encode("utf-8")
