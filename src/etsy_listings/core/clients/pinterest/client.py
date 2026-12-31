"""The calls the app makes to Pinterest's API v5."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from etsy_listings.core.clients.pinterest.board_names import check_board_name
from etsy_listings.core.clients.pinterest.models import (
    ApiAccount,
    ApiBoard,
    ApiPin,
    NewBoard,
    NewPin,
    Page,
    PinAnalytics,
    PinDay,
    PinterestError,
    unreadable,
)
from etsy_listings.core.clients.pinterest.oauth import Environment
from etsy_listings.core.clients.pinterest.transport import PinterestTransport

BOARDS_PAGE = 250
PINS_PAGE = 100
METRICS = "IMPRESSION,SAVE,PIN_CLICK,OUTBOUND_CLICK"


class PinterestClient:
    def __init__(self, transport: PinterestTransport) -> None:
        self._transport = transport

    @property
    def environment(self) -> Environment:
        return self._transport.environment

    def committing(self) -> AbstractContextManager[None]:
        """Held while what this client answered is saved. A client that follows its sign-in
        refuses once that has ended."""
        return nullcontext()

    def keep_signed_in(self) -> None:
        """Renews a sign-in that nothing has used for so long that it would soon run out."""
        self._transport.keep_signed_in()

    def user_account(self) -> ApiAccount:
        return _decode(ApiAccount, self._transport.request("GET", "/user_account", kind="read"))

    def boards(self) -> list[ApiBoard]:
        return self._every_page(Page[ApiBoard], "/boards", BOARDS_PAGE)

    def pins(self, *, since: datetime | None = None) -> list[ApiPin]:
        """The account's published pins, newest first; with ``since``, no page after the first
        whose pins are all older. The production list has the sandbox's pins too (ADR-0082)."""

        def reached(page: Sequence[ApiPin]) -> bool:
            if since is None or not page:
                return False
            return all(pin.created_before(since) for pin in page)

        return self._every_page(Page[ApiPin], "/pins", PINS_PAGE, until=reached)

    def pin_analytics(self, pin_id: str, start: date, end: date) -> list[PinDay]:
        """One pin's days from ``start`` to ``end``. Refused at the day's analytics limit."""
        if self.environment is Environment.SANDBOX:
            raise PinterestError("Pinterest's sandbox has no pin analytics")
        params = {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "metric_types": METRICS,
        }
        answer = self._transport.request(
            "GET", f"/pins/{pin_id}/analytics", params=params, kind="analytics"
        )
        return _decode(PinAnalytics, answer).days

    def create_board(self, board: NewBoard) -> ApiBoard:
        check_board_name(self.environment, board.name)
        body = board.model_dump()
        answer = self._transport.request("POST", "/boards", json=body, kind="write")
        return _decode(ApiBoard, answer)

    def create_pin(self, pin: NewPin) -> ApiPin:
        answer = self._transport.request("POST", "/pins", json=pin.model_dump(), kind="write")
        return _decode(ApiPin, answer)

    def _every_page[T](
        self,
        page: type[Page[T]],
        path: str,
        size: int,
        *,
        until: Callable[[Sequence[T]], bool] = lambda _page: False,
    ) -> list[T]:
        items: list[T] = []
        params: dict[str, Any] = {"page_size": size}
        followed: set[str] = set()
        while True:
            sent = self._transport.request("GET", path, params=params, kind="read")
            answer = _decode(page, sent)
            items += answer.items
            if not answer.bookmark or until(answer.items):
                return items
            if answer.bookmark in followed:
                raise PinterestError(
                    "Pinterest's list led back to a page the app had read, so it stopped there"
                )
            followed.add(answer.bookmark)
            params["bookmark"] = answer.bookmark


def _decode[M: BaseModel](model: type[M], answer: Any) -> M:
    try:
        return model.model_validate(answer)
    except ValidationError as exc:
        raise PinterestError(unreadable(exc)) from None
