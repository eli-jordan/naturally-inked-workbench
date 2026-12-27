"""A custom listing's buyer messages (customizable designs design.md, *Buyer messages*): each
order's drafts come from its listing's text, how many listings use each file, the preview from
the listing's samples, and the buyer family's own file policy (``message_files`` tests what both
families share)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from etsy_listings.core.application import listing_messages
from etsy_listings.core.application.buyer_messages import BUYER_MESSAGES, BuyerMessageError
from etsy_listings.core.application.listing_messages import PreviewRequest, listing_family
from etsy_listings.core.application.message_files import (
    MessageFamily,
    create_file,
    read_file,
    save_file,
    write_missing_defaults,
)
from etsy_listings.core.application.orders.messages import draft, message_values
from etsy_listings.core.config.custom_designs import BuyerMessageKind, CustomDesignsSettings
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.orders import CustomPart, Variant
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING, copy_listing, edit_listing

SETTINGS = CustomDesignsSettings()
PROOF = "common-copy/buyer_messages/default-proof.md"
QUESTIONS = [
    {"id": "photo", "type": "photo", "label": "Photo of your pet", "fills": "subject"},
    {"id": "name", "type": "text", "label": "Name on the shirt", "fills": "name"},
    {
        "id": "badge",
        "type": "choice",
        "label": "Badge colour",
        "options": ["gold", "copper"],
        "fills": "badge_colour",
    },
]
OWN_PROOF = "Hi {buyer_first_name}\nThe banner reads {name}.\nA {badge_colour} badge."


def _custom_listing(root: Path, name: str = FIXTURE_LISTING, **messages: object) -> None:
    custom = {"brief": "A woodcut of the {subject}.", "questions": QUESTIONS}
    if messages:
        custom["messages"] = messages
    if name != FIXTURE_LISTING:
        copy_listing(root, name)
    edit_listing(root, name, kind="custom", custom=custom)


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    """A workspace with the shop defaults, whose fixture listing is custom."""
    _custom_listing(workspace_root)
    write_missing_defaults(BUYER_MESSAGES, workspace_root)
    return Workspace.discover(root_override=workspace_root)


def _family(workspace: Workspace) -> MessageFamily[BuyerMessageKind]:
    return listing_family(workspace.load_listing(FIXTURE_LISTING).custom)


def _order(**answers: str) -> CustomPart:
    return CustomPart(
        receipt=1,
        listing=FIXTURE_LISTING,
        variant=Variant(colour="Black", size="L"),
        answers={"photo": "photo/1.jpg", **answers},
    )


def _sample(root: Path, **answers: str) -> None:
    folder = root / "listings" / FIXTURE_LISTING / "samples" / "s1"
    folder.mkdir(parents=True)
    sample = {"id": "s1", "label": "", "answers": answers, "saved_at": "2026-12-01T00:00:00Z"}
    (folder / "sample.json").write_bytes(json.dumps(sample).encode())


class TestDraftingFromTheOrdersListing:
    @pytest.mark.parametrize(
        ("kind", "answers", "drafted"),
        [
            (
                "proof",
                {"name": "BISCUIT", "badge": "gold"},
                "Hi Sam\nThe banner reads BISCUIT.\nA gold badge.",
            ),
            ("proof", {"badge": "copper"}, "Hi Sam\nA copper badge."),
            ("reminder", {}, None),
        ],
        ids=["the buyer's answers", "an unanswered question", "an unknown placeholder"],
    )
    def test_the_listings_own_text_is_filled(
        self,
        workspace: Workspace,
        kind: BuyerMessageKind,
        answers: dict[str, str],
        drafted: str | None,
    ) -> None:
        own = {"proof": {"text": OWN_PROOF}, "reminder": {"text": "Hi {pet_colour}"}}
        _custom_listing(workspace.root, **own)

        text = draft(workspace, _order(**answers), kind, SETTINGS, buyer_first_name="Sam")

        assert text == drafted

    @pytest.mark.parametrize(
        ("messages", "opens", "says"),
        [
            ({"proof": {"text": OWN_PROOF}}, "Hi Sam,", "checking in about the proof"),
            ({"reminder": {"ref": PROOF}}, "", "Here is the proof"),
        ],
        ids=["the shop default", "the file the listing names"],
    )
    def test_a_message_without_text_of_its_own_uses_a_file(
        self, workspace: Workspace, messages: dict[str, object], opens: str, says: str
    ) -> None:
        _custom_listing(workspace.root, **messages)

        text = draft(workspace, _order(name="Maple"), "reminder", SETTINGS, buyer_first_name="Sam")

        assert text is not None
        assert text.startswith(opens)
        assert says in text

    def test_the_photo_answer_is_no_placeholder_value(self, workspace: Workspace) -> None:
        order = _order(name="Maple")

        values = message_values(workspace, order, "proof", SETTINGS, buyer_first_name="Sam")

        assert (values["name"], values["subject_name"]) == ("Maple", "Maple")
        assert "subject" not in values


class TestUsage:
    def test_counts_the_other_custom_listings_that_use_a_file(self, workspace: Workspace) -> None:
        _custom_listing(workspace.root, proof={"text": OWN_PROOF})
        _custom_listing(workspace.root, "second", reminder={"ref": PROOF})
        _custom_listing(workspace.root, "third", proof={"text": "Hi"})

        usage = listing_messages.file_usage(workspace, excluding=FIXTURE_LISTING)

        assert usage[PROOF] == 1
        assert usage["common-copy/buyer_messages/default-reminder.md"] == 1
        assert usage["common-copy/buyer_messages/default-printing-notice.md"] == 2

    def test_a_stock_listing_uses_no_message(self, workspace_root: Path) -> None:
        stock = Workspace.discover(root_override=workspace_root)

        assert listing_messages.file_usage(stock) == {}


class TestEdits:
    def test_a_listings_question_placeholders_are_allowed_in_its_files(
        self, workspace: Workspace
    ) -> None:
        family = _family(workspace)
        file = create_file(family, workspace, "proof", body="Hi")
        body = "Hi {buyer_first_name}, {name} is ready."

        saved = save_file(family, workspace, file.ref, body=body, expected_revision=file.revision)

        assert saved.document.body == body
        with pytest.raises(RefusedError, match=r"unknown placeholder \{name\}; use one of"):
            create_file(BUYER_MESSAGES, workspace, "proof", body="{name}")

    def test_a_shop_default_is_never_saved(self, workspace: Workspace) -> None:
        before = (workspace.root / PROOF).read_bytes()
        default = read_file(BUYER_MESSAGES, workspace, PROOF)
        assert default is not None
        revision = default.revision

        with pytest.raises(RefusedError, match="shop default"):
            save_file(
                _family(workspace), workspace, PROOF, body="Hello", expected_revision=revision
            )

        assert (workspace.root / PROOF).read_bytes() == before

    def test_a_created_file_has_no_summary(self, workspace: Workspace) -> None:
        made = create_file(_family(workspace), workspace, "reminder", body="Nudge")

        assert made.ref == "common-copy/buyer_messages/reminder-2.md"
        assert made.document.summary is None


class TestPreview:
    @pytest.mark.parametrize(
        ("sample", "text", "dropped"),
        [
            (
                {"name": "BISCUIT", "badge": "gold"},
                "Hi Sarah\nThe banner reads BISCUIT.\nA gold badge.",
                0,
            ),
            ({"badge": "copper"}, "Hi Sarah\nA copper badge.", 1),
        ],
        ids=["every answer", "no name"],
    )
    def test_fills_from_a_sample_and_counts_the_lines_it_leaves_out(
        self, workspace: Workspace, sample: dict[str, str], text: str, dropped: int
    ) -> None:
        _sample(workspace.root, **sample)
        request = PreviewRequest("proof", OWN_PROOF, "s1")

        filled = listing_messages.preview(workspace, FIXTURE_LISTING, request, settings=SETTINGS)

        assert (filled.text, filled.dropped) == (text, dropped)

    def test_without_samples_names_each_placeholder(self, workspace: Workspace) -> None:
        request = PreviewRequest("proof", OWN_PROOF, None)

        filled = listing_messages.preview(workspace, FIXTURE_LISTING, request, settings=SETTINGS)

        assert filled.text.splitlines()[1] == "The banner reads [Name on the shirt]."

    def test_refuses_a_placeholder_this_listing_lacks(self, workspace: Workspace) -> None:
        request = PreviewRequest("proof", "{pet_colour}", None)

        with pytest.raises(BuyerMessageError, match="pet_colour"):
            listing_messages.preview(workspace, FIXTURE_LISTING, request, settings=SETTINGS)
