"""In-memory Pinterest for tests and the simulator; make one per environment."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from itertools import count
from typing import override

from etsy_listings.core.clients.pinterest.board_names import check_board_name
from etsy_listings.core.clients.pinterest.client import PinterestClient
from etsy_listings.core.clients.pinterest.models import (
    ApiAccount,
    ApiBoard,
    ApiPin,
    NewBoard,
    NewPin,
    PinDay,
    PinterestError,
    PinterestRateLimitedError,
)
from etsy_listings.core.clients.pinterest.oauth import Environment

FIRST_MADE_ID = 900_000_000_000_000_001


@dataclass(frozen=True, eq=False)
class _Failure:
    error: Exception
    on: str | None
    after: bool


class FakePinterest(PinterestClient):
    """``calls`` names every call in order, refused ones included; ``sent`` is each pin made
    here as it was sent."""

    def __init__(
        self,
        environment: Environment = Environment.PRODUCTION,
        *,
        username: str = "fake-studio",
        boards: Iterable[ApiBoard] = (),
        pins: Iterable[ApiPin] = (),
        days: Mapping[str, Sequence[PinDay]] | None = None,
    ) -> None:
        self._sandbox: FakePinterest | None = None
        self._environment = environment
        self._account = ApiAccount(username=username, account_type="BUSINESS")
        self._boards = {board.id: board for board in boards}
        self._pins = {pin.id: pin for pin in pins}
        self._days = {pin_id: list(of_pin) for pin_id, of_pin in (days or {}).items()}
        self._failures: list[_Failure] = []
        self._ids = count(FIRST_MADE_ID)
        self._guard = threading.Lock()
        self.clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        """What a pin made here is stamped with."""
        self.calls: list[str] = []
        self.sent: dict[str, NewPin] = {}

    @property
    @override
    def environment(self) -> Environment:
        return self._environment

    def fail(
        self, error: Exception, *, times: int = 1, on: str | None = None, after: bool = False
    ) -> None:
        """The next ``times`` calls, or those named ``on``, raise ``error``, after any failures
        already waiting; with ``after``, once Pinterest has done what was asked."""
        self._failures.extend([_Failure(error, on, after)] * times)

    @property
    def creates(self) -> list[str]:
        """The creates among ``calls``."""
        return [name for name in self.calls if name.startswith("create_")]

    def share_account(self, sandbox: FakePinterest) -> None:
        """This one lists ``sandbox``'s boards and pins too, as Pinterest's production does
        (ADR-0082)."""
        self._sandbox = sandbox

    def own_boards(self) -> list[ApiBoard]:
        return list(self._boards.values())

    def own_pins(self) -> list[ApiPin]:
        return list(self._pins.values())

    def put_pin(self, pin: ApiPin, days: Sequence[PinDay] = ()) -> None:
        self._pins[pin.id] = pin
        self._days[pin.id] = list(days)

    def put_board(self, board: ApiBoard) -> None:
        self._boards[board.id] = board

    def rate_limit(self, *, times: int = 1, retry_at: datetime | None = None) -> None:
        limited = PinterestRateLimitedError(
            "Pinterest is limiting the app's calls", status=429, retry_at=retry_at
        )
        self.fail(limited, times=times)

    @override
    def keep_signed_in(self) -> None:
        self._called("keep_signed_in")

    @override
    def user_account(self) -> ApiAccount:
        self._called("user_account")
        return self._account

    @override
    def boards(self) -> list[ApiBoard]:
        self._called("boards")
        shared = [] if self._sandbox is None else self._sandbox.own_boards()
        return [*self.own_boards(), *shared]

    @override
    def pins(self, *, since: datetime | None = None) -> list[ApiPin]:
        self._called("pins")
        shared = [] if self._sandbox is None else self._sandbox.own_pins()
        pins = [*self.own_pins(), *shared]
        return [pin for pin in pins if since is None or not pin.created_before(since)]

    @override
    def pin_analytics(self, pin_id: str, start: date, end: date) -> list[PinDay]:
        if self._environment is Environment.SANDBOX:
            raise PinterestError("Pinterest's sandbox has no pin analytics")
        self._called("pin_analytics")
        if pin_id not in self._days and pin_id not in self._pins:
            raise PinterestError("Pin not found.", status=404)
        return [day for day in self._days.get(pin_id, []) if start <= day.date <= end]

    @override
    def create_board(self, board: NewBoard) -> ApiBoard:
        check_board_name(self.environment, board.name)
        lost = self._called("create_board")
        made = ApiBoard(id=self._new_id(), name=board.name)
        self._boards[made.id] = made
        if lost is not None:
            raise lost
        return made

    @override
    def create_pin(self, pin: NewPin) -> ApiPin:
        lost = self._called("create_pin")
        if pin.board_id not in self._boards:
            raise PinterestError("Board not found.", status=404)
        made = ApiPin(
            id=self._new_id(),
            board_id=pin.board_id,
            title=pin.title,
            link=pin.link,
            created_at=self.clock(),
        )
        self._pins[made.id] = made
        self.sent[made.id] = pin
        if lost is not None:
            raise lost
        return made

    def _new_id(self) -> str:
        """One that neither this nor the sandbox it lists has."""
        there = [self] if self._sandbox is None else [self, self._sandbox]
        used = {board.id for api in there for board in api.own_boards()}
        used |= {pin.id for api in there for pin in api.own_pins()}
        return next(new for number in self._ids if (new := str(number)) not in used)

    def _called(self, name: str) -> Exception | None:
        """Raises the failure waiting for this call, or returns the one to raise once it's
        done."""
        with self._guard:
            self.calls.append(name)
            failure = next((f for f in self._failures if f.on in (None, name)), None)
            if failure is None:
                return None
            self._failures.remove(failure)
        if failure.after:
            return failure.error
        raise failure.error
