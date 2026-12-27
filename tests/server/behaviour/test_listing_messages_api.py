"""A custom listing's Buyer messages tab over HTTP: the read, the preview, and the common-copy
edits (customizable designs design.md, *Buyer messages*)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from etsy_listings.core.application.buyer_messages import BUYER_MESSAGES
from etsy_listings.core.application.message_files import write_missing_defaults

from tests.support.builders import FIXTURE_LISTING, copy_listing, edit_listing
from tests.support.custom_order import Api

FILES = f"/api/message-files/buyer-messages?listing={FIXTURE_LISTING}"
PROOF = "common-copy/buyer_messages/default-proof.md"
REMINDER = "common-copy/buyer_messages/default-reminder.md"
QUESTIONS = [
    {"id": "photo", "type": "photo", "label": "Photo of your pet", "fills": "subject"},
    {"id": "name", "type": "text", "label": "Name on the shirt", "fills": "name"},
]


def _custom(root: Path, **proof: str) -> None:
    messages = {"questions": QUESTIONS, "messages": {"proof": proof}}
    edit_listing(root, kind="custom", custom=messages)


@pytest.fixture
def api(workspace_root: Path, client: TestClient) -> Api:
    _custom(workspace_root, text="Hi {name}")
    write_missing_defaults(BUYER_MESSAGES, workspace_root)
    return Api(client, f"/api/listings/{FIXTURE_LISTING}/buyer-messages")


def _by(key: str, items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item[key]: item for item in items}


def test_reads_the_messages_their_sources_files_and_placeholders(api: Api) -> None:
    body = api.get()

    assert [k["kind"] for k in body["kinds"]][:2] == ["photo-request", "proof"]
    messages = _by("kind", body["messages"])
    assert messages["proof"] == {
        "kind": "proof",
        "source": "listing",
        "ref": None,
        "text": "Hi {name}",
        "problem": None,
    }
    assert (messages["reminder"]["source"], messages["reminder"]["ref"]) == ("default", REMINDER)
    assert body["placeholders"]["questions"] == [{"key": "name", "label": "Name on the shirt"}]
    assert {"key": "shop_name", "label": "Shop name"} in body["placeholders"]["order"]
    proof = _by("ref", body["files"])[PROOF]
    assert (proof["edited"], proof["used_by_others"]) == (False, 0)
    assert body["samples"] == []


def test_a_missing_file_is_a_problem_not_a_failure(api: Api, workspace_root: Path) -> None:
    _custom(workspace_root, ref="common-copy/gone.md")

    proof = _by("kind", api.get()["messages"])["proof"]

    assert proof["text"] is None
    assert "gone.md" in proof["problem"]


def test_previews_with_placeholder_names_without_samples(api: Api) -> None:
    shown = api.post("/preview", {"kind": "proof", "text": "Hi {name}\nFrom {shop_name}"})

    assert shown["lines"][0] == [
        {"text": "Hi ", "placeholder": None},
        {"text": "[Name on the shirt]", "placeholder": "name"},
    ]


def test_saves_a_file_and_refuses_a_stale_revision(api: Api) -> None:
    created = api.post(FILES, {"kind": "proof", "body": "Hi"})
    revision = {"If-Match": created["revision"]}

    def save(body: str, status: int) -> dict[str, Any]:
        change = {"ref": created["ref"], "body": body}
        return api.ask("PATCH", FILES, status, json=change, headers=revision)

    assert save("Hi {name}", 200)["body"] == "Hi {name}"
    assert "nothing overwritten" in save("Again", 412)["detail"]


def test_creates_a_file_and_counts_the_other_listings_that_use_each(
    api: Api, workspace_root: Path
) -> None:
    copy_listing(workspace_root, "second")

    created = api.post(FILES, {"kind": "reminder", "body": "Nudge {name}"})

    assert created["ref"] == "common-copy/buyer_messages/reminder-2.md"
    assert created["targets"] == ["buyer-message", "reminder"]
    assert created["kinds"] == ["reminder"]
    # The copy writes its own proof and uses the shop-default reminder, not the new file.
    files = _by("ref", api.get()["files"])
    used = [created["used_by_others"], *(files[ref]["used_by_others"] for ref in (REMINDER, PROOF))]
    assert used == [0, 1, 0]


def test_an_unknown_listing_is_404(api: Api) -> None:
    unknown = "/api/message-files/buyer-messages?listing=nope"
    api.post(unknown, {"kind": "proof", "body": "Hi"}, status=404)
