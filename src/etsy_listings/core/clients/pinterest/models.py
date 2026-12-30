"""What Pinterest's API answers and takes, and how it refuses."""

from __future__ import annotations

from datetime import date as date_
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_serializer

from etsy_listings.core.errors import UserFacingError


class PinterestError(UserFacingError, RuntimeError):
    """A call to Pinterest that didn't work; the next run may, without the seller doing
    anything. ``status`` and ``code`` are Pinterest's, when it answered."""

    def __init__(self, message: str, *, status: int | None = None, code: int | None = None) -> None:
        self.status = status
        self.code = code
        super().__init__(message)


class PinterestRateLimitedError(PinterestError):
    """Still refused with a 429 after every try."""


class PinterestBudgetSpentError(PinterestError):
    """Today's calls are used up to the part kept for upload checks and posting."""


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
    created_at: datetime | None = None
    """Without a zone when Pinterest sends none; it means UTC."""


class PinDay(BaseModel, frozen=True):
    """One pin's numbers for one day."""

    date: date_
    data_status: str
    impressions: int = 0
    saves: int = 0
    pin_clicks: int = 0
    outbound_clicks: int = 0

    @property
    def is_final(self) -> bool:
        """False for about the last three days, whose numbers still change."""
        return self.data_status == "READY"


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


class PinAnalytics(BaseModel):
    all: _AllMetrics

    @property
    def days(self) -> list[PinDay]:
        return [
            PinDay(date=day.date, data_status=day.data_status, **day.metrics.model_dump())
            for day in self.all.daily_metrics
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
