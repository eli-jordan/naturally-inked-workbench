"""Pins made in Pinterest's sandbox (D5, ADR-0082; technical design, *Sandbox posting*), whose
records are apart from the real pins: nothing here changes one.

The account's own list has the sandbox's pins and boards too, so each is on record as soon as
Pinterest answers: ``checks`` drops only the ones it can look up."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Any, Final

from etsy_listings.core.application.pinterest.config import read_shadow, shop_listings
from etsy_listings.core.application.pinterest.connection import (
    SHADOW_FAILURES,
    PinterestConnection,
    ShadowFailures,
)
from etsy_listings.core.clients.pinterest import (
    Environment,
    NewBoard,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
    PinterestRateLimitedError,
    PinterestUnreachableError,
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
    """Makes a copy of each uploaded pin whose slot has come, once. A pin waits for a later tick
    of its hour while the sandbox needs a sign-in or its failure may pass; one still failing when
    the hour is over has failed."""
    shadow = read_shadow(workspace)
    if shadow.start is None:
        return
    store = PinterestStore(workspace)
    failing = SHADOW_FAILURES.read(workspace, ShadowFailures()).failing
    left = _without_ended(store, failing, now)
    due = [
        pin
        for pin in store.pins_with(_UPLOADED)
        if pin.slot_at is not None
        and pin.slot_at <= now < pin.slot_at + SHADOW_FOR
        and shadow.covers(eastern_day(pin.slot_at))
        and "shadow" not in store.sandbox_kinds(pin.id)
    ]
    if due and connection.can_read(Environment.SANDBOX):
        left = _try_each(workspace, connection.client(Environment.SANDBOX), due, left, now)
    if left != failing:
        SHADOW_FAILURES.write(workspace, ShadowFailures(failing=left), updated_at=now)


def _without_ended(store: PinterestStore, failing: dict[str, str], now: datetime) -> dict[str, str]:
    """``failing`` without the pins whose hour is over, each now on record as failed."""
    left: dict[str, str] = {}
    for pin_id, error in failing.items():
        pin = store.pin(pin_id)
        if pin is None or pin.slot_at is None:
            continue
        if now < pin.slot_at + SHADOW_FOR:
            left[pin_id] = error
        else:
            _record(store, pin, "shadow", now, {"status": "failed", "error": error})
    return left


def _try_each(
    workspace: Workspace,
    client: PinterestClient,
    due: list[Pin],
    failing: dict[str, str],
    now: datetime,
) -> dict[str, str]:
    """Why each pin still to be tried again has failed so far."""
    left = dict(failing)
    for pin in due:
        try:
            make_pin(workspace, client, pin, "shadow", now=now)
        except PinterestAuthError as exc:
            _log.warning("shadow posting waits for a sign-in: %s", exc)
            break
        except PinterestError as exc:
            _log.warning("pin %s is tried in the sandbox again: %s", pin.id, exc)
            left[pin.id] = str(exc)
        else:
            left.pop(pin.id, None)
    return left


def make_pin(
    workspace: Workspace, client: PinterestClient, pin: Pin, kind: SandboxKind, *, now: datetime
) -> SandboxTest:
    """Makes ``pin``, its board first when the sandbox hasn't one of that name, and records how
    it went. A refused sign-in is raised, with nothing recorded, and so is a shadow copy's
    failure that may pass."""
    if client.environment is not Environment.SANDBOX:
        raise ValueError("test copies are made in the sandbox only")
    store = PinterestStore(workspace)
    with _MAKING:
        try:
            result = _made(workspace, store, client, pin, now)
        except (PinterestError, MissingError) as exc:
            if kind == "shadow" and _may_pass(exc):
                raise
            result = {"status": "failed", "error": str(exc)}
        return _record(store, pin, kind, now, result)


def _may_pass(exc: Exception) -> bool:
    """Pinterest was busy, down or out of reach. Not an answer that couldn't be read: Pinterest
    may have made the pin."""
    if isinstance(exc, PinterestRateLimitedError | PinterestUnreachableError):
        return True
    status = exc.status if isinstance(exc, PinterestError) else None
    return status is not None and status >= HTTPStatus.INTERNAL_SERVER_ERROR


def _record(
    store: PinterestStore, pin: Pin, kind: SandboxKind, now: datetime, result: dict[str, Any]
) -> SandboxTest:
    test = SandboxTest(
        id=f"{pin.id}-{len(store.sandbox_kinds(pin.id)) + 1}",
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
    jpeg, title = _picture(workspace, pin), _etsy_title(workspace, pin)
    board_id = _board_id(store, client, pin.board, now)
    body = new_pin(pin, board_id=board_id, etsy_title=title, jpeg=jpeg)
    made = client.create_pin(body)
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
