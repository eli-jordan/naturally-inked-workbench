"""One custom order as the core and server tests drive it: the shop it is bought in, what has
happened to it so far, and the app's API to it."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi.testclient import TestClient

from etsy_listings.core.application.orders.buyer_replies import Captured, CapturedMessage
from etsy_listings.core.application.receipts.reports import (
    Sent,
    SentReport,
    record_captured,
    record_sent,
)
from etsy_listings.core.application.receipts.sendable import PanelKind
from etsy_listings.core.conversations import Conversation, ConversationStore
from etsy_listings.core.follow_ups import FollowUp
from etsy_listings.core.orders import CustomPart, EventKind, OrderStore, Variant, transitions
from etsy_listings.core.orders.model import ReplyTurn
from etsy_listings.core.orders.runs import RunRecord, order_runs
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING, edit_listing
from tests.support.follow_ups import FollowUps

RECEIPT = 4270811257
MODEL = "nano-banana-2.1"
Sender = Literal["buyer", "seller"]
PHOTO = {"id": "photo", "type": "photo", "label": "Photo of your pet", "fills": "subject"}


def message(
    message_id: str, text: str, at: datetime | None = None, sender: Sender = "buyer", **more: Any
) -> CapturedMessage:
    """A message as the extension reads it, with the time Etsy shows, if it shows one."""
    said = {"id": message_id, "sender": sender, "text": text, "at": at, **more}
    return CapturedMessage.model_validate(said)


def custom_shop(root: Path, **custom: Any) -> Workspace:
    """The fixture listing as a custom listing that asks for one photo and proofs with one
    model; ``custom`` replaces keys of its block."""
    block = {
        "brief": "A woodcut of the {subject}.",
        "questions": [PHOTO],
        "proofs": [{"model": MODEL}],
        **custom,
    }
    edit_listing(root, kind="custom", custom=block)
    return Workspace.discover(root_override=root)


def custom_designs(root: Path, **settings: Any) -> None:
    """Merges ``settings`` into the ``custom_designs`` block of ``settings.yaml``."""
    path = root / "settings.yaml"
    document = (yaml.safe_load(path.read_bytes()) if path.exists() else None) or {}
    block = document.setdefault("custom_designs", {})
    for key, value in settings.items():
        block[key] = {**block.get(key, {}), **value} if isinstance(value, dict) else value
    path.write_bytes(yaml.safe_dump(document).encode())


@dataclass(frozen=True)
class BoughtOrder:
    """An order as it is stored now, custom or regular; every property reads it afresh."""

    workspace: Workspace
    receipt: int = RECEIPT

    @property
    def store(self) -> OrderStore:
        return OrderStore(self.workspace)

    @property
    def folder(self) -> Path:
        return self.workspace.order_dir(self.receipt)

    @property
    def part(self) -> CustomPart:
        return self.store.require_custom(self.receipt)

    @property
    def status(self) -> str:
        return self.part.status

    @property
    def runs(self) -> list[RunRecord]:
        return order_runs(self.workspace, self.receipt)

    @property
    def conversation(self) -> Conversation:
        return ConversationStore(self.workspace).load(self.receipt)

    def payloads(self, kind: EventKind) -> list[dict[str, Any]]:
        """What its events of ``kind`` say, in order."""
        return [e.payload for e in self.store.events(self.receipt) if e.kind == kind]

    def bought(self, at: datetime, **part: Any) -> None:
        """Taken in on the fixture listing: a Black L, unless ``part`` says otherwise."""
        values = {"listing": FIXTURE_LISTING, "variant": Variant(colour="Black", size="L")}
        order = CustomPart.model_validate({"receipt": self.receipt, **values, **part})
        transitions.intake(self.store, order, at=at)

    @property
    def follow_up(self) -> FollowUp:
        return FollowUps(self.workspace).require(self.receipt)

    def capture(self, *messages: CapturedMessage, at: datetime, **how: Any) -> Captured:
        """The extension reads ``messages`` in the order's conversation at ``at``."""
        captured = record_captured(self.workspace, self.receipt, list(messages), at=at, **how)
        assert captured is not None
        return captured

    def said(self, message_id: str, text: str, at: datetime, *, sender: Sender = "buyer") -> None:
        """A message shown at ``at`` and read by the extension then."""
        self.capture(message(message_id, text, at, sender), at=at)

    def reported(
        self,
        message_id: str,
        text: str,
        at: datetime,
        *,
        kind: PanelKind | None = None,
        now: datetime | None = None,
    ) -> Sent | None:
        """The extension saw the seller send a message at ``at``, with the panel's ``kind``
        inserted, and says so ``now``."""
        sent = {"receipt": self.receipt, "message_id": message_id, "text": text, "at": at}
        report = SentReport.model_validate({**sent, "kind": kind})
        return record_sent(self.workspace, report, now=now or at)

    def turn(self, message_id: str) -> ReplyTurn:
        """The turn that reads the message, as the order keeps it."""
        return next(
            t for t in self.store.require(self.receipt).replies if t.message_id == message_id
        )

    def change(self, *, shared: dict[str, Any] | None = None, **part: Any) -> None:
        """Rewrites fields of the custom ``part``, and the order's ``shared`` ones."""
        self.store.update_custom(self.receipt, lambda p: p.model_copy(update=part), shared=shared)


@dataclass(frozen=True)
class Api:
    """The app's API from ``root``: every call checks the status and answers the JSON. A path
    that starts with ``/api`` is taken as it is."""

    client: TestClient
    root: str = f"/api/orders/{RECEIPT}"

    def of(self, receipt: int) -> Api:
        """The same app's API to another order."""
        return replace(self, root=f"/api/orders/{receipt}")

    def ask(self, method: str, path: str = "", status: int = 200, **request: Any) -> Any:
        url = path if path.startswith("/api") else f"{self.root}{path}"
        answer = self.client.request(method, url, **request)
        assert answer.status_code == status, answer.text
        return answer.json() if answer.content else None

    def get(self, path: str = "", status: int = 200, **params: Any) -> Any:
        return self.ask("GET", path, status, params=params)

    def post(self, path: str, body: object = None, status: int = 200) -> Any:
        return self.ask("POST", path, status, json=body)

    def rows(self) -> dict[int, dict[str, Any]]:
        """The Orders page's rows by receipt."""
        return {row["receipt"]: row for row in self.get("/api/orders")["orders"]}
