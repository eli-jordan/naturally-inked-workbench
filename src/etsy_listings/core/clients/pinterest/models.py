"""What Pinterest's API answers and takes, and how it refuses."""

from __future__ import annotations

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
