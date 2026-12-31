"""What Pinterest's API answers and takes, and how it refuses."""

from __future__ import annotations

from datetime import UTC, datetime
from datetime import date as date_
from typing import Annotated, Literal, override

from httpx import codes
from pydantic import AfterValidator, BaseModel, Field, ValidationError, field_serializer

from etsy_listings.core.errors import UserFacingError


class PinterestError(UserFacingError, RuntimeError):
    """A call to Pinterest that didn't work; the next run may, without the seller doing
    anything. ``status`` and ``code`` are Pinterest's, when it answered; ``sent`` is false when
    the request never left."""

    def __init__(
        self, message: str, *, status: int | None = None, code: int | None = None, sent: bool = True
    ) -> None:
        self.status = status
        self.code = code
        self.sent = sent
        super().__init__(message)

    @property
    def may_have_worked(self) -> bool:
        """Pinterest may have done what was asked: no answer came, or none the app could read, or
        a 5xx, which can follow the change it was asked for."""
        return self.sent and (self.status is None or not codes.is_client_error(self.status))


class PinterestRateLimitedError(PinterestError):
    """A 429. ``retry_at`` is when Pinterest takes calls again, if it said."""

    def __init__(
        self, message: str, *, status: int | None = None, retry_at: datetime | None = None
    ) -> None:
        self.retry_at = retry_at
        super().__init__(message, status=status)

    @property
    @override
    def may_have_worked(self) -> bool:
        return False


class PinterestUnreachableError(PinterestError):
    """No answer: no connection, or none in time."""


class PinterestBudgetSpentError(PinterestError):
    """Today's calls of this kind are used up."""

    def __init__(self, message: str) -> None:
        super().__init__(message, sent=False)


class PinterestPausedError(PinterestError):
    """Not sent: Pinterest limited the app's calls or couldn't answer, and the app is waiting."""

    def __init__(self, message: str) -> None:
        super().__init__(message, sent=False)


class PinterestSignedOutError(PinterestError):
    """The sign-in a call was made with was replaced or given up, so its answer doesn't count."""

    def __init__(self, *, sent: bool = True) -> None:
        super().__init__("Pinterest was disconnected or signed in again meanwhile", sent=sent)


_SHOWN_FAULTS = 3


def unreadable(exc: ValidationError) -> str:
    """Which fields were wrong and how, without what Pinterest sent in them."""
    faults = [
        f"{'.'.join(str(part) for part in fault['loc']) or 'answer'}: {fault['type']}"
        for fault in exc.errors(include_url=False, include_input=False, include_context=False)
    ]
    return f"Pinterest sent an answer the app couldn't read ({', '.join(faults[:_SHOWN_FAULTS])})"


def _utc(at: datetime) -> datetime:
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


class ApiAccount(BaseModel, frozen=True):
    username: str
    account_type: str = ""


class ApiBoard(BaseModel, frozen=True):
    id: str
    name: str


class ApiPin(BaseModel, frozen=True):
    id: str
    board_id: str | None = None
    title: str | None = None
    link: str | None = None
    created_at: Annotated[datetime, AfterValidator(_utc)] | None = None
    """Pinterest leaves out its zone, UTC."""

    def created_before(self, at: datetime) -> bool:
        return self.created_at is not None and self.created_at < at


class PinDay(BaseModel, frozen=True):
    """One pin's numbers for one day, UTC."""

    date: date_
    data_status: str
    impressions: int = 0
    saves: int = 0
    pin_clicks: int = 0
    outbound_clicks: int = 0

    @property
    def is_pending(self) -> bool:
        """Pinterest is still counting it: about the last three days."""
        return self.data_status == "PROCESSING"

    @property
    def is_estimate(self) -> bool:
        return self.data_status == "ESTIMATE"


class _DayMetrics(BaseModel):
    """A day Pinterest has nothing for may leave its metrics out."""

    impressions: int = Field(default=0, alias="IMPRESSION")
    saves: int = Field(default=0, alias="SAVE")
    pin_clicks: int = Field(default=0, alias="PIN_CLICK")
    outbound_clicks: int = Field(default=0, alias="OUTBOUND_CLICK")


class _DailyMetrics(BaseModel):
    date: date_
    data_status: str
    metrics: _DayMetrics = _DayMetrics()


class _AllMetrics(BaseModel):
    daily_metrics: list[_DailyMetrics]


_COUNTED = frozenset({"READY", "PROCESSING", "ESTIMATE"})
"""Every other ``data_status`` says why there are no numbers: the pin or the account is younger
than the day, or Pinterest no longer has it."""


class PinAnalytics(BaseModel):
    all: _AllMetrics

    @property
    def days(self) -> list[PinDay]:
        """The days Pinterest has numbers for."""
        return [
            PinDay(date=day.date, data_status=day.data_status, **day.metrics.model_dump())
            for day in self.all.daily_metrics
            if day.data_status in _COUNTED
        ]


class Page[T](BaseModel):
    items: list[T]
    bookmark: str | None = None


class NewBoard(BaseModel, frozen=True):
    name: str
    description: str = ""
    privacy: Literal["PUBLIC", "PROTECTED", "SECRET"] = "PUBLIC"


class ImageBase64(BaseModel, frozen=True):
    source_type: Literal["image_base64"] = "image_base64"
    content_type: Literal["image/jpeg", "image/png"] = "image/jpeg"
    data: str = Field(repr=False)


AiDisclosure = Literal["AI_MODIFIED", "SYNTHETIC_PERFORMER"]


class NewPin(BaseModel, frozen=True):
    board_id: str
    title: str = Field(max_length=100)
    description: str = Field(max_length=800)
    link: str = Field(max_length=2048)
    alt_text: str = Field(max_length=500)
    media_source: ImageBase64
    ai_disclosures: tuple[AiDisclosure, ...]

    @field_serializer("ai_disclosures")
    def _as_pinterest_nests_them(self, values: tuple[AiDisclosure, ...]) -> dict[str, list[str]]:
        return {"values": list(values)}
