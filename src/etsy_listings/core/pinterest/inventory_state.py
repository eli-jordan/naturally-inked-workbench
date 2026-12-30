"""When the sandbox was last listed and what must be read (``KV_PINTEREST_INVENTORY``)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Final, Literal

from pydantic import AwareDatetime, BaseModel

from etsy_listings.core.workspace.sqlite import KV_PINTEREST_INVENTORY
from etsy_listings.core.workspace.state_kv import KvStore
from etsy_listings.core.workspace.workspace import Workspace

EVERY: Final = timedelta(days=1)
"""The sandbox is listed this often without a reason to: pins can be made in it by other means."""


LinkReason = Literal["absent", "sandbox_unread", "board_unknown", "unlisted", "asked"]


class LinkLook(BaseModel, extra="forbid", frozen=True):
    """A look among the account's pins that didn't find a posted pin's id."""

    pin_id: str
    pinterest_id: str | None
    """The unverified id the pin had then."""
    reason: LinkReason
    """``absent``: it isn't on Pinterest any more. As for a pin that couldn't be told,
    ``sandbox_unread`` and ``board_unknown`` are one on a board that may be the sandbox's.
    ``unlisted``: the seller says it is there. ``asked``: the seller picks one of several."""
    looks: int
    retry_at: AwareDatetime | None
    sandbox_signed_in: bool


class InventoryState(BaseModel, extra="forbid", frozen=True):
    read_at: AwareDatetime | None = None
    writes: int = 0
    """Creates sent to the sandbox so far."""
    seen: int = 0
    """The ``writes`` before the last listing began, so one sent meanwhile isn't taken as seen."""
    linked: int | None = None
    """The production sign-in, by its ``generation``, under which every pin's id and link was
    looked for."""
    looks: tuple[LinkLook, ...] = ()
    """The last look, under it, for each pin still without."""
    boards_due: bool = False
    """The account's boards must be read again: a sandbox board was saved as one of them, one
    couldn't be told apart, or there is a new sign-in."""

    boards_read_at: AwareDatetime | None = None
    """When the account's boards were last read, since the latest sign-in."""

    def is_stale(self, now: datetime) -> bool:
        return self.read_at is None or self.writes != self.seen or now >= self.read_at + EVERY


_STATE = KvStore(KV_PINTEREST_INVENTORY, InventoryState, warn="listing Pinterest's sandbox again")


def read(workspace: Workspace) -> InventoryState:
    return _STATE.read(workspace, InventoryState())


def sandbox_written(workspace: Workspace) -> None:
    """Called before a create leaves for the sandbox."""
    _update(workspace, lambda state: {"writes": state.writes + 1})


def sandbox_read(workspace: Workspace, writes: int, *, now: datetime) -> None:
    _update(workspace, lambda _state: {"read_at": now, "seen": writes})


def set_boards_due(workspace: Workspace) -> None:
    _update(workspace, lambda _state: {"boards_due": True, "boards_read_at": None})


def boards_read(workspace: Workspace, *, due: bool, now: datetime) -> None:
    """``due``: some couldn't be told apart, so they must be read again."""
    _update(workspace, lambda _state: {"boards_due": due, "boards_read_at": now})


def set_linked(workspace: Workspace, generation: int, looks: Iterable[LinkLook] = ()) -> None:
    _update(workspace, lambda _state: {"linked": generation, "looks": tuple(looks)})


def forget_reading(workspace: Workspace) -> None:
    """A sign-in began or ended: the sandbox is listed again, and then the account's boards."""
    _update(workspace, lambda _state: {"read_at": None, "boards_due": True, "boards_read_at": None})


def _update(workspace: Workspace, change: Callable[[InventoryState], dict[str, object]]) -> None:
    _STATE.update(workspace, InventoryState, lambda s: s.model_copy(update=change(s)))
