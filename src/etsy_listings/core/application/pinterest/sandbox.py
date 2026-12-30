"""Pins made in Pinterest's sandbox (D5, ADR-0082; technical design, *Sandbox posting*), whose
records are apart from the real pins: nothing here changes one.

The account's own list has the sandbox's pins and boards too, so each is on record as soon as
Pinterest answers: ``checks`` drops only the ones it can look up."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, Final

from etsy_listings.core.application.pinterest.config import read_shadow, shop_listings
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.clients.pinterest import (
    Environment,
    NewBoard,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
)
from etsy_listings.core.errors import MissingError
from etsy_listings.core.pinterest.model import Pin, PinStatus, SandboxKind, SandboxTest
from etsy_listings.core.pinterest.pin_payload import new_pin
from etsy_listings.core.pinterest.slots import eastern_day
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

SHADOW_FOR: Final = timedelta(hours=1)
"""How long after its slot a pin is still made: the server may have been off at the time."""
NO_VIDEO: Final = "Videos can't go in the sandbox"
_UPLOADED: Final[tuple[PinStatus, ...]] = ("uploading", "scheduled", "posted")
_MAKING = threading.Lock()
"""One pin at a time, so two on the same new board don't both make it."""


def shadow_pins(workspace: Workspace, connection: PinterestConnection, *, now: datetime) -> None:
    """Makes a copy of each uploaded pin whose slot has come, once. While the sandbox needs a
    sign-in the pins wait; any other failure is the pin's one result."""
    shadow = read_shadow(workspace)
    if shadow.start is None:
        return
    store = PinterestStore(workspace)
    due = [
        pin
        for pin in store.pins_with(_UPLOADED)
        if pin.slot_at is not None
        and pin.slot_at <= now < pin.slot_at + SHADOW_FOR
        and shadow.covers(eastern_day(pin.slot_at))
        and not any(test.kind == "shadow" for test in store.sandbox_tests(pin.id))
    ]
    if not due or not connection.can_read(Environment.SANDBOX):
        return
    client = connection.client(Environment.SANDBOX)
    try:
        for pin in due:
            make_pin(workspace, client, pin, "shadow", now=now)
    except PinterestAuthError as exc:
        _log.warning("shadow posting waits for a sign-in: %s", exc)


def make_pin(
    workspace: Workspace, client: PinterestClient, pin: Pin, kind: SandboxKind, *, now: datetime
) -> SandboxTest:
    """Makes ``pin``, its board first when the sandbox hasn't one of that name, and records how
    it went. A refused sign-in is raised, with nothing recorded."""
    if client.environment is not Environment.SANDBOX:
        raise ValueError("test copies are made in the sandbox only")
    store = PinterestStore(workspace)
    with _MAKING:
        result = _made(workspace, store, client, pin, now)
        test = SandboxTest(
            id=f"{pin.id}-{len(store.sandbox_tests(pin.id)) + 1}",
            pin_id=pin.id,
            kind=kind,
            created_at=now,
            board=pin.board,
            **result,
        )
        store.put_sandbox_test(test)
    if test.status == "failed":
        _log.warning("pin %s wasn't made in the sandbox: %s", pin.id, test.error)
    return test


def _made(
    workspace: Workspace,
    store: PinterestStore,
    client: PinterestClient,
    pin: Pin,
    now: datetime,
) -> dict[str, Any]:
    if pin.pattern == "video":
        return {"status": "skipped", "error": NO_VIDEO}
    try:
        jpeg, title = _picture(workspace, pin), _etsy_title(workspace, pin)
        board_id = _board_id(store, client, pin.board, now)
        body = new_pin(pin, board_id=board_id, etsy_title=title, jpeg=jpeg)
        made = client.create_pin(body)
    except (PinterestError, MissingError) as exc:
        return {"status": "failed", "error": str(exc)}
    sent = body.model_dump(exclude={"media_source"})
    return {"status": "made", "sandbox_pin_id": made.id, "sent": sent}


def _board_id(store: PinterestStore, client: PinterestClient, name: str, now: datetime) -> str:
    known = store.sandbox_board(name)
    if known is not None:
        return known
    made = client.create_board(NewBoard(name=name))
    store.put_sandbox_board(name, made.id, now=now)
    return made.id


def _picture(workspace: Workspace, pin: Pin) -> bytes:
    try:
        return workspace.resolve(pin.media.file or "", workspace.root).read_bytes()
    except (OSError, ValueError) as exc:
        raise MissingError("the pin's picture isn't on this PC") from exc


def _etsy_title(workspace: Workspace, pin: Pin) -> str:
    titles = (each.title for each in shop_listings(workspace) if each.name == pin.listing_name)
    return next(titles, "") or pin.title


def shown_test(tests: Iterable[SandboxTest], *, shadowing: bool) -> SandboxTest | None:
    """What Pin details show of a pin's copies: the latest, while shadow posting runs or once the
    seller has made one."""
    made = list(tests)
    if not made or not (shadowing or any(test.kind == "post_now" for test in made)):
        return None
    return made[-1]
