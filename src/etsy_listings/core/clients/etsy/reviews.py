"""A shop's reviews: which orders the buyer has already reviewed, so a follow-up never asks
twice. ``getReviewsByShop`` needs only the app key."""

from __future__ import annotations

from pydantic import BaseModel

from etsy_listings.core.clients.etsy.transport import Transport

REVIEWS_PAGE_SIZE = 100
"""Etsy's ceiling on ``limit``."""


class ShopReview(BaseModel, extra="ignore", frozen=True):
    transaction_id: int
    listing_id: int | None = None
    rating: int
    review: str | None = None
    created_timestamp: int | None = None


class EtsyReviewClient:
    def __init__(self, transport: Transport, *, page_size: int = REVIEWS_PAGE_SIZE) -> None:
        self._transport = transport
        self._page_size = page_size

    def reviews_since(self, shop_id: int, since: int) -> list[ShopReview]:
        """Every review created at or after ``since`` (epoch seconds)."""
        path = f"/v3/application/shops/{shop_id}/reviews"
        rows = self._transport.rows(path, page_size=self._page_size, min_created=since)
        return [ShopReview.model_validate(row) for row in rows]
