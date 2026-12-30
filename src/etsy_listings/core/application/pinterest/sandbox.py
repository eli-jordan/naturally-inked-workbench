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

from etsy_listings.core.application.pinterest import connection as pinterest_connection
from etsy_listings.core.application.pinterest.checks import ProductionOnly, settle_new_boards
from etsy_listings.core.application.pinterest.config import read_shadow, shop_listings
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.weeks import WEEK_LOCK, existing_pin
from etsy_listings.core.clients.pinterest import (
    Environment,
    NewBoard,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
)
from etsy_listings.core.errors import MissingError, RefusedError
from etsy_listings.core.pinterest.model import (
    Board,
    Pin,
    PinStatus,
    SandboxKind,
    SandboxTest,
    moved,
    same_words,
)
from etsy_listings.core.pinterest.pin_payload import new_pin
from etsy_listings.core.pinterest.slots import eastern_day
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

SHADOW_FOR: Final = timedelta(hours=1)
"""How long after its slot a pin is still made: the server may have been off at the time."""
NO_VIDEO: Final = "Videos can't go in the sandbox"
NO_VIDEO_POST_NOW: Final = "Videos can't be tested in the sandbox."
NO_VIDEO_LIVE: Final = "Videos aren't posted through the API yet."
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


def post_now(
    workspace: Workspace, connection: PinterestConnection, pin_id: str, *, now: datetime
) -> Pin:
    """Posts an approved pin now: into the sandbox during Trial (leaving the pin approved),
    or to production once Standard access is switched on (D6, ADR-0082)."""
    store = PinterestStore(workspace)
    pin = existing_pin(store, pin_id)
    live = pinterest_connection.STANDARD_ACCESS
    _check_post_now(pin, connection, live=live)
    env = Environment.PRODUCTION if live else Environment.SANDBOX
    client = connection.client(env)
    try:
        if live:
            return _post_live(workspace, store, client, pin, now)
        make_pin(workspace, client, pin, "post_now", now=now)
        return existing_pin(store, pin_id)
    except PinterestAuthError as exc:
        raise RefusedError(pinterest_connection.SIGN_IN_TEXT) from exc


def _check_post_now(pin: Pin, connection: PinterestConnection, *, live: bool) -> None:
    if pin.status != "approved":
        raise RefusedError(f"pin {pin.id} isn't approved")
    if pin.pattern == "video":
        raise RefusedError(NO_VIDEO_LIVE if live else NO_VIDEO_POST_NOW)
    env = Environment.PRODUCTION if live else Environment.SANDBOX
    if not connection.can_read(env):
        raise RefusedError(pinterest_connection.SIGN_IN_TEXT)


def _post_live(
    workspace: Workspace,
    store: PinterestStore,
    client: PinterestClient,
    pin: Pin,
    now: datetime,
) -> Pin:
    with _MAKING:
        pin = existing_pin(store, pin.id)
        if pin.status != "approved":
            raise RefusedError(f"pin {pin.id} isn't approved")
        try:
            jpeg, title = _picture(workspace, pin), _etsy_title(workspace, pin)
            board_id = _live_board_id(store, client, pin.board, now)
            body = new_pin(pin, board_id=board_id, etsy_title=title, jpeg=jpeg)
            made = client.create_pin(body)
        except (PinterestError, MissingError) as exc:
            raise RefusedError(str(exc)) from exc
    with WEEK_LOCK:
        posted = moved(existing_pin(store, pin.id), "posted").model_copy(
            update={
                "posted_early": True,
                "pinterest_id": made.id,
                "url": f"https://www.pinterest.com/pin/{made.id}/",
                "new_board": False,
                "error": None,
                "checked_again_at": None,
            }
        )
        store.put_pin(posted)
        settle_new_boards(store)
        _use_variant(store, posted, now)
    return posted


def _live_board_id(store: PinterestStore, client: PinterestClient, name: str, now: datetime) -> str:
    known = next(
        (b.id for b in store.boards() if same_words(b.name, name) and b.id is not None),
        None,
    )
    if known is not None:
        return known
    listed = ProductionOnly.of(store).boards(client.boards())
    found = next((b for b in listed if same_words(b.name, name)), None)
    board = found if found is not None else client.create_board(NewBoard(name=name))
    store.put_board(Board(name=board.name, id=board.id, seen_at=now))
    return board.id


def _use_variant(store: PinterestStore, pin: Pin, now: datetime) -> None:
    variants = store.seo(pin.listing_name)
    if not any(v.id == pin.variant_id and v.used_at is None for v in variants):
        return
    marked = tuple(
        v.model_copy(update={"used_at": now}) if v.id == pin.variant_id else v for v in variants
    )
    store.put_seo(pin.listing_name, marked)


def shown_test(tests: Iterable[SandboxTest], *, shadowing: bool) -> SandboxTest | None:
    """What Pin details show of a pin's copies: the latest, while shadow posting runs or once the
    seller has made one."""
    made = list(tests)
    if not made or not (shadowing or any(test.kind == "post_now" for test in made)):
        return None
    return made[-1]
