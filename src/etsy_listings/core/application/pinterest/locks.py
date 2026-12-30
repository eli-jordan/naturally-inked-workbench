"""A pin on its way to Pinterest stays as it was sent (technical design, *Posting*): what goes up is
what the seller approved, and what the publish check then looks for."""

from __future__ import annotations

from typing import Final

from etsy_listings.core.clients.pinterest import Environment
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.workspace.workspace import Workspace

UPLOADING: Final = "It's being uploaded to Pinterest"
UNANSWERED: Final = "It may be on Pinterest already"


def lock_reason(workspace: Workspace, pin_id: str) -> str | None:
    """Why nothing on the pin may change for now, or ``None``."""
    claim = PostingLedger(workspace).claim_on(Environment.PRODUCTION, pin_id)
    if claim is None:
        return None
    return UPLOADING if claim.unanswered is None else UNANSWERED
