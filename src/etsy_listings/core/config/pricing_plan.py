from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ValidationInfo, model_validator

from etsy_listings.core.config.errors import load_model
from etsy_listings.core.config.money import Money, require_currency


class PricingPlan(BaseModel, extra="forbid"):
    garment_profile: str
    prices: dict[str, Money]
    price_overrides: dict[str, dict[str, Money]] = {}
    """Same shape as ``Listing.price_overrides`` -- a whole tier can carry a
    colour markup, not just one listing."""

    @model_validator(mode="after")
    def _validate(self, info: ValidationInfo) -> PricingPlan:
        context = info.context or {}
        expected_currency = context.get("currency")
        if expected_currency:
            for size, price in self.prices.items():
                require_currency(price, expected_currency, f"prices.{size}")
            for color, overrides in self.price_overrides.items():
                for size, price in overrides.items():
                    require_currency(price, expected_currency, f"price_overrides.{color}.{size}")
        return self

    @classmethod
    def load(cls, path: Path, *, currency: str) -> PricingPlan:
        context = {"currency": currency}
        return load_model(cls, path, context=context, missing="pricing plan file not found")

    def resolved_price(self, color: str, size: str) -> Money | None:
        override = self.price_overrides.get(color, {}).get(size)
        if override is not None:
            return override
        return self.prices.get(size)
