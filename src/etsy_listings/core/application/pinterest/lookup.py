"""One look at Pinterest per run: each environment is listed at most once for every step of it
(pinterest-architecture technical design, *PR 5: one lookup*; ADR-0082)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import datetime, timedelta
from typing import Final

from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.inventory import read_sandbox
from etsy_listings.core.clients.pinterest import (
    ApiBoard,
    ApiPin,
    Environment,
    PinterestAuthError,
    PinterestClient,
    PinterestError,
)
from etsy_listings.core.pinterest import inventory_state
from etsy_listings.core.pinterest.identity import AccountBoards, AccountIdentity
from etsy_listings.core.pinterest.matching import Listing, Match, Sought, is_alike
from etsy_listings.core.pinterest.model import Pin
from etsy_listings.core.pinterest.store import PinterestStore
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

type Clock = Callable[[], datetime]

LIST_BACK: Final = timedelta(days=1)
"""How long before the oldest pin looked for the account's list begins."""


class Snapshot:
    """What Pinterest listed for one environment at one moment, and nothing of what is on record:
    that is read when it is used, as it may have changed since."""

    def __init__(
        self, workspace: Workspace, client: PinterestClient, pins: Sequence[ApiPin], at: datetime
    ) -> None:
        self.environment = client.environment
        self.looked_at = at
        """Before the first page was asked for."""
        self.unplaced: Mapping[str, str] = {}
        """The account's boards that may be the sandbox's: names by id."""
        self._workspace = workspace
        self._client = client
        self._pins = list(pins)

    def committing(self) -> AbstractContextManager[None]:
        """Held while what it says is saved: refused once the sign-in it was read under has
        ended."""
        return self._client.committing()

    def add(self, made: ApiPin) -> None:
        """A create of this run that Pinterest answered."""
        self._pins.append(made)

    def pins(self) -> list[ApiPin]:
        """The account's without those known to be the sandbox's by now."""
        if self.environment is Environment.SANDBOX:
            return list(self._pins)
        return AccountIdentity(self._workspace).own_pins(self._pins)

    def like(self, pin: Pin) -> list[str]:
        """Pinterest's ids of the pins with ``pin``'s title and link."""
        return [found.id for found in self.pins() if is_alike(pin, found)]

    def match_locked(self, sought: Sequence[Sought]) -> Mapping[str, Match]:
        """Each pin's answer, by the pin's id. No listed pin is two pins' answer."""
        store = PinterestStore(self._workspace)
        if self.environment is Environment.SANDBOX:
            return Listing(self.pins(), store.sandbox_copy_ids()).match(sought)
        boards = AccountIdentity(self._workspace).own_board_names()
        listing = Listing(self.pins(), store.pinterest_ids(), boards, self.unplaced)
        return listing.match(sought)


class Lookup:
    """What Pinterest has, read at most once for each environment in one run. It is made for one
    run or request and never shared between two."""

    def __init__(
        self,
        workspace: Workspace,
        connection: PinterestConnection,
        *,
        clock: Clock,
        back_to: datetime | None = None,
    ) -> None:
        """``back_to``: the earliest day any step of this run needs."""
        self.workspace = workspace
        self.connection = connection
        self.clock = clock
        self._back_to = back_to
        self._clients: dict[Environment, PinterestClient] = {}
        self._account: tuple[datetime, Snapshot] | None = None
        self._sandbox: Snapshot | None = None
        self._writes = 0
        """The creates sent to the sandbox that ``_sandbox`` accounts for."""
        self._boards: Sequence[ApiBoard] | None = None
        self._sandbox_came_after = False
        """The sandbox was listed after the account's boards were."""

    def client(self, environment: Environment) -> PinterestClient:
        """The run's only one, so all of it is under one sign-in."""
        if environment not in self._clients:
            self._clients[environment] = self.connection.client(environment)
        return self._clients[environment]

    def production(self, *, since: datetime) -> Snapshot:
        """The account's pins made after ``since``."""
        since = since if self._back_to is None else min(since, self._back_to)
        if self._account is None or since < self._account[0]:
            client, at = self.client(Environment.PRODUCTION), self.clock()
            read = Snapshot(self.workspace, client, client.pins(since=since), at)
            self._account = since, read
        return self._account[1]

    def look_for(self, pins: Sequence[Pin]) -> Snapshot:
        """:meth:`production` from a day before the oldest of ``pins``. The account's boards are
        read only when one that may be of ``pins`` is on a board the app doesn't know."""
        read = self.production(since=starts_at(pins))
        names = AccountIdentity(self.workspace).own_board_names()
        listed = [found for found in read.pins() if found.board_id not in names]
        unknown = any(
            is_alike(pin, found) or found.id == pin.pinterest_id for pin in pins for found in listed
        )
        if unknown or self._boards is not None:
            read.unplaced = {board.id: board.name for board in self.boards().unplaced}
        return read

    def boards(self) -> AccountBoards:
        """The account's, sorted by what is known now of whose each is. The sandbox is listed after
        them: only then does it have every board that the account's list got from it."""
        client = self.client(Environment.PRODUCTION)
        if self._boards is None:
            self._boards = client.boards()
        if AccountIdentity(self.workspace).needs_sandbox(self._boards):
            self._place()
        with client.committing():
            return AccountIdentity(self.workspace).saw_account(
                self._boards, sandbox_listed_after=self._sandbox_came_after, now=self.clock()
            )

    def _place(self) -> None:
        if self._sandbox_came_after or not self._may_list_sandbox():
            return
        self._sandbox = None  # one from before the boards can't tell
        try:
            self.sandbox()
        except (PinterestError, PinterestAuthError) as exc:
            _log.warning("couldn't tell the sandbox's boards from the account's: %s", exc)

    def _may_list_sandbox(self) -> bool:
        return self.connection.may_check(Environment.SANDBOX, now=self.clock())

    def sandbox(self) -> Snapshot:
        """Every pin there. It is listed again when something was sent there that this run doesn't
        know the outcome of, by another thread or by a create without an answer."""
        writes = inventory_state.read(self.workspace).writes
        if self._sandbox is None or self._writes != writes:
            client, at = self.client(Environment.SANDBOX), self.clock()
            pins = read_sandbox(self.workspace, client, now=at)
            self._sandbox = Snapshot(self.workspace, client, pins, at)
            self._writes = writes
            self._sandbox_came_after = self._boards is not None
        return self._sandbox

    def made_in_sandbox(self, pin: ApiPin | None = None) -> None:
        """A create of this run that Pinterest answered: a board's, or ``pin``'s. The next run lists
        the sandbox again all the same (ADR-0082)."""
        if self._sandbox is None:
            return
        self._writes += 1
        if pin is not None:
            self._sandbox.add(pin)

    def fresh_sandbox(self) -> None:
        """Reads the sandbox when something was sent since the last time, or a day has passed.
        Without a working sign-in nothing is made there either, so the ids on record stand."""
        stale = inventory_state.read(self.workspace).is_stale(self.clock())
        if stale and self.connection.can_read(Environment.SANDBOX):
            self.sandbox()


def starts_at(pins: Sequence[Pin]) -> datetime:
    """How far back to list for ``pins``."""
    return min(pin.went_up_at for pin in pins if pin.went_up_at is not None) - LIST_BACK
