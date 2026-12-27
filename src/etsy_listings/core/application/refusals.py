"""The typed refusals operations answer with: raised when the operation ends with
nothing written, returned for a malformed document the caller still describes
alongside the unchanged listing."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import ValidationError

from etsy_listings.core.batches import ConfirmRefusedError, SetupPart
from etsy_listings.core.errors import (
    ConflictError,
    RefusedError,
    StaleError,
    UserFacingError,
)
from etsy_listings.core.workspace.listing_documents import (
    ListingMissingError as ListingMissingError,
)
from etsy_listings.core.workspace.listing_documents import (
    ListingNameTakenError as ListingNameTakenError,
)
from etsy_listings.core.workspace.workspace import InvalidNameError


@dataclass(frozen=True)
class InvalidListing:
    field_errors: dict[str, str]

    @classmethod
    def of(cls, exc: ValidationError) -> InvalidListing:
        return cls(field_errors_of(exc))


def field_errors_of(exc: ValidationError) -> dict[str, str]:
    result: dict[str, str] = {}
    for error in exc.errors():
        loc = ".".join(str(part) for part in error["loc"]) or "__root__"
        result[loc] = error["msg"]
    return result


class ReservedListingTemplateNameError(UserFacingError, InvalidNameError):
    def __init__(self, name: str) -> None:
        super().__init__(name, f"{name!r} is reserved; pick another name")


class BatchRowNotReviewableError(ConflictError, ValueError):
    def __init__(self, name: str) -> None:
        super().__init__(f"{name} has no listing to review yet")


class BatchSetupNotOfferedError(ConflictError, ValueError):
    def __init__(self, part: SetupPart) -> None:
        super().__init__(
            "The garment is changed in the full editor"
            if part == "garment"
            else "The batch's prices are for another garment than this listing's"
        )


class AiDraftingBlockedError(ConfirmRefusedError):
    def __init__(self, reason: str) -> None:
        super().__init__(f"AI drafting can't run yet. {reason}")


class AiRunRefusedError(ConflictError, ValueError):
    """The message is shown as AI Mode's hint."""


class ListingDeployingError(AiRunRefusedError):
    def __init__(self) -> None:
        super().__init__("This listing is deploying. AI Mode is back once the deploy finishes.")


class ListingDraftingInBatchError(AiRunRefusedError):
    def __init__(self) -> None:
        super().__init__("This listing is drafting in a batch. AI Mode is back once that is done.")


class AiNotReadyError(AiRunRefusedError):
    pass


class ProposalReplacedError(StaleError, ValueError):
    def __init__(self) -> None:
        super().__init__("this proposal was replaced by a newer one")


class ReviewedPlanRefusedError(ConflictError, ValueError):
    pass


class DocumentRevisionConflictError(StaleError, RuntimeError):
    def __init__(self, file_name: str) -> None:
        super().__init__(
            f"{file_name} changed on disk since this page loaded it. Reload to continue."
        )


class InvalidDocumentEditError(RefusedError):
    """``field_errors``: each refused dotted key to its reason, ``__root__`` for the file."""

    def __init__(self, field_errors: dict[str, str]) -> None:
        super().__init__("; ".join(f"{key}: {message}" for key, message in field_errors.items()))
        self.field_errors = field_errors
