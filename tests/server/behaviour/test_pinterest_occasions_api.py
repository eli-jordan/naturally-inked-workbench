"""This Year's occasions over HTTP (technical design, *Occasions and matching* and *Review*'s
occasion routes; spec, *This Year*): the list with each occasion's next window and match
count, adding, editing and deleting an occasion, and its matching listings."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from httpx import Response

from etsy_listings.core.config.pinterest import SEEDED_OCCASIONS

from tests.support.builders import copy_listing
from tests.support.pinterest import MOCKUP, photo

OCCASIONS = "/api/pinterest/occasions"
SHOP: dict[str, dict[str, Any]] = {
    "party-tee": {"title": "Happy New Year Party Shirt", "tags": [], "section": "New Years Eve"},
    "cheers-2027": {"title": "Cheers to 2027 Shirt", "tags": ["nye party"], "section": "Party"},
    "canyon-sunset": {"title": "Grand Canyon Sunset Tee", "tags": ["hiking"]},
}
"""Beside the fixture's listing: one in a New Years Eve section, one tagged NYE, and one whose
title holds "nye" only inside "canyon"."""


@pytest.fixture
def shop(workspace_root: Path) -> None:
    for name, etsy in SHOP.items():
        copy_listing(
            workspace_root, name, etsy={"description": {"lead": ""}, "renewal": "manual", **etsy}
        )


def _change(client: TestClient, method: str, occasion_id: str, body: Any = None) -> Response:
    """A PUT or DELETE against the file as it stands."""
    revision = str(client.get(OCCASIONS).json()["revision"])
    headers = {"If-Match": revision}
    return client.request(method, f"{OCCASIONS}/{occasion_id}", json=body, headers=headers)


def _put(client: TestClient, occasion_id: str, day: date, lead: int, **fields: Any) -> Response:
    rule = {"kind": "fixed", "month": day.month, "day": day.day}
    body = {"name": "Pi Day", "rule": rule, "lead_days": lead, **fields}
    answer = _change(client, "PUT", occasion_id, body)
    assert answer.status_code == 200, answer.text
    return answer


def _rows(answer: Response) -> dict[str, dict[str, Any]]:
    return {row["occasion"]["id"]: row for row in answer.json()["occasions"]}


@pytest.mark.usefixtures("shop")
def test_with_no_file_the_seeded_occasions_are_listed_in_date_order(client: TestClient) -> None:
    answer = client.get(OCCASIONS)

    assert answer.status_code == 200, answer.text
    days = [row["day"] for row in answer.json()["occasions"]]
    assert len(days) == len(SEEDED_OCCASIONS)
    assert days == sorted(days)
    assert answer.json()["sections"] == ["New Years Eve", "Party"]
    nye = _rows(answer)["new-years-eve"]
    assert nye["day"].endswith("-12-31")
    assert nye["matches"] == 2  # party-tee by section, cheers-2027 by its tag
    assert nye["occasion"]["name"] == "New Year's Eve"
    assert nye["occasion"]["rule"] == {"kind": "fixed", "month": 12, "day": 31}
    assert client.get(f"{OCCASIONS}/new-years-eve").json() == nye


@pytest.mark.usefixtures("shop")
def test_an_added_occasion_is_active_within_its_lead_and_counts_its_matches(
    client: TestClient, workspace_root: Path
) -> None:
    today = datetime.now(UTC).astimezone().date()  # the PC's date, as the server reads it
    soon = today + timedelta(days=3)

    _put(client, "soon", soon, 10, keywords=["hiking"])
    rows = _rows(_put(client, "later", today + timedelta(days=40), 10))

    assert len(rows) == len(SEEDED_OCCASIONS) + 2
    assert (rows["soon"]["active"], rows["later"]["active"]) == (True, False)
    assert rows["soon"]["day"] == soon.isoformat()
    assert rows["soon"]["start"] == (soon - timedelta(days=10)).isoformat()
    assert rows["soon"]["matches"] == 1
    written = yaml.safe_load((workspace_root / "pinterest.yaml").read_bytes())
    assert [o["id"] for o in written["occasions"]][-2:] == ["soon", "later"]


def test_an_edited_occasion_keeps_its_place_and_the_files_comments(
    client: TestClient, workspace_root: Path
) -> None:
    (workspace_root / "pinterest.yaml").write_bytes(
        b"occasions:\n"
        b"  # Pi Day sells the geek shirts.\n"
        b"  - id: pi-day\n"
        b"    name: Pi Day\n"
        b"    rule: {kind: fixed, month: 3, day: 14}\n"
        b"    lead_days: 21  # three weeks\n"
        b"  - id: halloween\n"
        b"    name: Halloween\n"
        b"    rule: {kind: fixed, month: 10, day: 31}\n"
        b"    lead_days: 60\n"
    )

    _put(client, "halloween", date(2027, 10, 31), 45, name="Halloween")

    text = (workspace_root / "pinterest.yaml").read_text(encoding="utf-8")
    assert "# Pi Day sells the geek shirts." in text
    assert "lead_days: 21  # three weeks" in text
    written = [(o["id"], o["lead_days"]) for o in yaml.safe_load(text)["occasions"]]
    assert written == [("pi-day", 21), ("halloween", 45)]


def test_an_occasion_with_a_date_its_month_doesnt_have_is_refused(
    client: TestClient, workspace_root: Path
) -> None:
    rule = {"kind": "fixed", "month": 2, "day": 30}
    body = {"name": "Leap", "rule": rule, "lead_days": 7}

    answer = _change(client, "PUT", "leap", body)

    assert answer.status_code == 422, answer.text
    assert not (workspace_root / "pinterest.yaml").exists()


def test_deleting_a_seeded_occasion_leaves_the_others(client: TestClient) -> None:
    answer = _change(client, "DELETE", "pride")

    assert answer.status_code == 200, answer.text
    assert len(answer.json()["occasions"]) == len(SEEDED_OCCASIONS) - 1
    assert "pride" not in _rows(client.get(OCCASIONS))


def test_an_occasion_there_isnt_is_not_found(client: TestClient) -> None:
    answers = [
        client.get(f"{OCCASIONS}/pi-day"),
        client.get(f"{OCCASIONS}/pi-day/listings"),
        _change(client, "DELETE", "pi-day"),
    ]

    assert [answer.status_code for answer in answers] == [404, 404, 404]


@pytest.mark.usefixtures("shop")
def test_an_occasions_listings_are_its_matches_with_the_nevered_apart(
    client: TestClient, workspace_root: Path
) -> None:
    """Each with its first gallery image as a thumbnail; a listing with none on disk answers
    not found, so the dialog shows no picture (interactions, *This Year*)."""
    photo(workspace_root / MOCKUP)
    _put(
        client,
        "new-years-eve",
        date(2027, 12, 31),
        30,
        sections=["New Years Eve"],
        keywords=["nye"],
        always=["take-a-hike"],
        never=["party-tee"],
    )

    answer = client.get(f"{OCCASIONS}/new-years-eve/listings")

    assert answer.status_code == 200, answer.text
    listed = answer.json()
    thumbnails = {
        listing["name"]: client.get(listing.pop("thumbnail_url"))
        for listing in (*listed["matches"], *listed["never"])
    }
    assert listed["matches"] == [
        {"name": "cheers-2027", "title": "Cheers to 2027 Shirt", "reason": "Keyword nye"},
        {"name": "take-a-hike", "title": "", "reason": "Always"},
    ]
    assert listed["never"] == [{"name": "party-tee", "title": "Happy New Year Party Shirt"}]
    assert thumbnails["take-a-hike"].status_code == 200
    assert thumbnails["take-a-hike"].headers["content-type"].startswith("image/")
    assert thumbnails["party-tee"].status_code == 404
