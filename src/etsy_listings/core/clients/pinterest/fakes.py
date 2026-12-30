"""In-memory Pinterest for tests and the simulator; make one per environment."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from itertools import count
from typing import override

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
        self._environment = environment
        self._account = ApiAccount(username=username, account_type="BUSINESS")
        self._boards = {board.id: board for board in boards}
        self._pins = {pin.id: pin for pin in pins}
        self._days = {pin_id: list(of_pin) for pin_id, of_pin in (days or {}).items()}
        self._failures: deque[Exception] = deque()
        self._ids = count(FIRST_MADE_ID)
        self._guard = threading.Lock()
        self.calls: list[str] = []
        self.sent: dict[str, NewPin] = {}

    @property
    @override
    def environment(self) -> Environment:
        return self._environment

    def fail(self, error: Exception, *, times: int = 1) -> None:
        """The next ``times`` calls raise ``error``, after any failures already waiting."""
        self._failures.extend([error] * times)

    def put_pin(self, pin: ApiPin, days: Sequence[PinDay] = ()) -> None:
        self._pins[pin.id] = pin
        self._days[pin.id] = list(days)

    def put_board(self, board: ApiBoard) -> None:
        self._boards[board.id] = board

    def rate_limit(self, *, times: int = 1) -> None:
        self.fail(
            PinterestRateLimitedError("Pinterest is limiting the app's calls", status=429),
            times=times,
        )

    @override
    def user_account(self) -> ApiAccount:
        self._called("user_account")
        return self._account

    @override
    def boards(self) -> list[ApiBoard]:
        self._called("boards")
        return list(self._boards.values())

    @override
    def pins(self, *, since: datetime | None = None) -> list[ApiPin]:
        self._called("pins")
        pins = self._pins.values()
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
        self._called("create_board")
        made = ApiBoard(id=str(next(self._ids)), name=board.name)
        self._boards[made.id] = made
        return made

    @override
    def create_pin(self, pin: NewPin) -> ApiPin:
        self._called("create_pin")
        if pin.board_id not in self._boards:
            raise PinterestError("Board not found.", status=404)
        made = ApiPin(
            id=str(next(self._ids)),
            board_id=pin.board_id,
            title=pin.title,
            link=pin.link,
            created_at=datetime.now(UTC),
        )
        self._pins[made.id] = made
        self.sent[made.id] = pin
        return made

    def _called(self, name: str) -> None:
        with self._guard:
            self.calls.append(name)
            failure = self._failures.popleft() if self._failures else None
        if failure is not None:
            raise failure
