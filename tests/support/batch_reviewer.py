"""The review page of a batch from :mod:`tests.support.batch_review`, over the API."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from etsy_listings.core.batches import Batch


class Reviewer:
    """What the page reads, and what it writes on one listing."""

    def __init__(self, client: TestClient, batch: Batch) -> None:
        self.client = client
        self.url = f"/api/batches/{batch.id}"
        self._rows = {row.name: row.id for row in batch.rows}

    def read(self) -> dict[str, Any]:
        response = self.client.get(f"{self.url}/review")
        assert response.status_code == 200, response.text
        answer: dict[str, Any] = response.json()
        return answer

    def listing(self, name: str) -> dict[str, Any]:
        """As a new read of the whole batch has it."""
        listings = self.read()["listings"]
        found: dict[str, Any] = next(x for x in listings if x["row"] == self._rows[name])
        return found

    def setup(self, name: str, part: str) -> dict[str, Any]:
        found: dict[str, Any] = next(x for x in self.listing(name)["setup"] if x["part"] == part)
        return found

    def on_batch_page(self, name: str) -> dict[str, Any]:
        rows = self.client.get(self.url).json()["rows"]
        found: dict[str, Any] = next(row for row in rows if row["id"] == self._rows[name])
        return found

    def put(self, name: str, what: str, body: dict[str, Any]) -> Any:
        return self.client.put(f"{self.url}/rows/{self._rows[name]}/{what}", json=body)

    def write(self, name: str, what: str, body: dict[str, Any]) -> dict[str, Any]:
        response = self.put(name, what, body)
        assert response.status_code == 200, response.text
        answer: dict[str, Any] = response.json()
        return answer

    def flag(self, name: str, image: str, *, flagged: bool = True) -> dict[str, Any]:
        return self.write(name, "flags", {"image": image, "flagged": flagged})

    def edit(self, name: str, patch: dict[str, Any]) -> None:
        """In the editor."""
        response = self.client.patch(f"/api/listings/{name}", json=patch)
        assert response.status_code == 200, response.text
        assert not response.json()["field_errors"]
