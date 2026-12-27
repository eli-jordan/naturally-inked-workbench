"""The follow-up messages filled for an order: the packaged defaults, the seller's own text,
the lines left out when a placeholder has nothing to fill it, and the follow-up family's own
file policy (``message_files`` tests what both families share)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from etsy_listings.core.application.follow_ups.messages import (
    REVIEW_URL,
    draft,
    preview,
    product_name,
    short_title,
)
from etsy_listings.core.application.follow_ups.templates import FOLLOW_UP_MESSAGES
from etsy_listings.core.application.message_files import (
    MessageFileStaleError,
    create_file,
    save_file,
)
from etsy_listings.core.config.follow_ups import FollowUpKind, FollowUpsSettings
from etsy_listings.core.errors import RefusedError
from etsy_listings.core.follow_ups import FollowUp, Item, Parcel
from etsy_listings.core.follow_ups.tracking import carrier_tracking_url
from etsy_listings.core.workspace.workspace import Workspace

ORDERED = datetime(2026, 11, 20, tzinfo=UTC)


def _order(**fields: object) -> FollowUp:
    return FollowUp(receipt=4270000001, ordered_at=ORDERED, **fields)


def _draft(workspace: Workspace, kind: FollowUpKind, **order: object) -> str:
    return draft(workspace, _order(**order), kind, FollowUpsSettings())


def _settings(workspace: Workspace, text: str) -> None:
    workspace.settings_file().write_bytes(f"follow_ups:\n  {text}\n".encode())


def test_the_shipped_message_carries_the_tracking(workspace: Workspace) -> None:
    url = "https://www.ups.com/track?tracknum=1Z999"
    order = _order(buyer_first_name="Sam", parcels=[Parcel(number="1Z999", carrier="UPS", url=url)])

    text = draft(workspace, order, "shipped", FollowUpsSettings(signature="Eli"))

    assert text.startswith("Hi Sam,\n\nThanks for your order!")
    assert f"Track it here: {url}" in text
    assert "Tracking number: 1Z999" in text
    assert text.endswith("Have a wonderful day,\nEli\nTakeAHikeTees")


def test_lines_with_nothing_to_fill_are_left_out(workspace: Workspace) -> None:
    """No name, no tracking and no signature: the message still reads."""
    text = _draft(workspace, "shipped")

    assert text.startswith("Thanks for your order!")
    for left_out in ("Track it here", "Tracking number", "{"):
        assert left_out not in text
    assert text.endswith("Have a wonderful day,\nTakeAHikeTees")


def test_a_workspace_without_the_files_drafts_from_the_packaged_defaults(
    workspace: Workspace,
) -> None:
    assert "How do you like it?" in _draft(workspace, "delivered")
    assert REVIEW_URL in _draft(workspace, "review-request")


def test_the_shop_default_file_is_the_text_and_a_save_writes_it_from_the_packaged_copy(
    workspace: Workspace,
) -> None:
    def save(body: str) -> None:
        ref = FOLLOW_UP_MESSAGES.default_refs["delivered"]
        save_file(FOLLOW_UP_MESSAGES, workspace, ref, body=body, expected_revision="absent")

    save("Hey {buyer_first_name}! How's the {product}?")

    file = workspace.root / "common-copy" / "follow_up_messages" / "delivered.md"
    assert file.read_text(encoding="utf-8").startswith("---\ntitle: Delivered check-in\n")
    duck = Item(transaction_id=1, title="Duck&#39;s Debugging Tee, Programmer Gift")
    text = _draft(workspace, "delivered", buyer_first_name="Ana", items=[duck])
    assert text == "Hey Ana! How's the Duck's Debugging Tee?"
    with pytest.raises(MessageFileStaleError):
        save("Hi")


def test_a_new_file_serves_its_message_once_settings_choose_it(workspace: Workspace) -> None:
    made = create_file(FOLLOW_UP_MESSAGES, workspace, "shipped", body="Your parcel is on its way!")
    _settings(workspace, f"shipped:\n    ref: {made.ref}")

    assert made.ref == "common-copy/follow_up_messages/shipped-2.md"
    assert made.document.summary == "The shop's own shipped message."
    parcel = Parcel(number="1Z9", carrier="UPS")
    text = _draft(workspace, "shipped", parcels=[parcel], shipped_at=ORDERED)
    assert text.startswith("Your parcel is on")


def test_a_chosen_file_that_cant_be_read_drafts_from_the_default(workspace: Workspace) -> None:
    _settings(workspace, "delivered:\n    ref: common-copy/follow_up_messages/gone.md")

    assert "How do you like it?" in _draft(workspace, "delivered")


def test_a_ref_outside_common_copy_is_refused() -> None:
    with pytest.raises(ValidationError, match="common-copy/"):
        FollowUpsSettings.model_validate({"shipped": {"ref": "../secrets.md"}})


def test_a_placeholder_no_follow_up_fills_is_refused(workspace: Workspace) -> None:
    with pytest.raises(RefusedError, match=r"no follow-up fills \{pet_name\}"):
        create_file(FOLLOW_UP_MESSAGES, workspace, "shipped", body="Hi {pet_name}")
    with pytest.raises(RefusedError, match=r"\{oops\}"):
        preview(workspace, "Hi {oops}")


def test_the_preview_fills_the_sample_order_signed_as_settings_say(workspace: Workspace) -> None:
    _settings(workspace, "signature: Eli")
    body = "Hi {buyer_first_name},\nNo {tracking_url}\n{signature}, {shop_name}"

    filled = preview(workspace, body)

    url = "https://www.ups.com/track?tracknum=1Z999AA10123456784"
    assert filled.text == f"Hi Sam,\nNo {url}\nEli, TakeAHikeTees"
    assert filled.lines[0][1].placeholder == "buyer_first_name"


@pytest.mark.parametrize(
    ("title", "short"),
    [
        ("Funny Developer Shirt, Programmer Gift, Coding Tee", "Funny Developer Shirt"),
        ("Hiking Tee | Mountain Shirt", "Hiking Tee"),
        ("Cat Mom Shirt - Gift for Her", "Cat Mom Shirt"),
        ("T-Shirt With No Keywords", "T-Shirt With No Keywords"),
    ],
)
def test_a_title_reads_as_its_lead_phrase(title: str, short: str) -> None:
    assert short_title(title) == short


def test_more_items_are_counted() -> None:
    titles = ("Duck Tee, Gift", "Cat Tee")
    items = [Item(transaction_id=n, title=title) for n, title in enumerate(titles)]

    assert product_name(_order(items=items)) == "Duck Tee and 1 more"
    assert product_name(_order()) is None


@pytest.mark.parametrize(
    ("carrier", "url"),
    [
        ("USPS", "https://tools.usps.com/go/TrackConfirmAction?tLabels=AB%2012"),
        ("dhl express", "https://www.dhl.com/global-en/home/tracking.html?tracking-id=AB%2012"),
        ("Royal Mail", "https://www.royalmail.com/track-your-item#/tracking-results/AB%2012"),
        ("other", None),
        ("UPSX", None),
    ],
)
def test_a_carriers_own_tracking_page(carrier: str, url: str | None) -> None:
    assert carrier_tracking_url(carrier, "AB 12") == url
