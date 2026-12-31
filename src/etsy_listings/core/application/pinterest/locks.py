"""The locks of the Pinterest code, and why a pin on its way there stays as it was sent (technical
design, *Posting*): what goes up is what the seller approved, and what the publish check then
looks for.

They are taken in this order, skipping any that aren't needed (ADR-0083): :data:`MAKING_LOCK`,
the sandbox listing's in ``inventory``, :data:`WEEK_LOCK`, the sign-in's through
``client.committing()``, a database transaction. The sandbox listing's and :data:`WEEK_LOCK` are
never held together. A call to Pinterest may take a token's lock, which ``disconnect_workspace()``
takes before the sign-in's, so none is made under :data:`WEEK_LOCK` or after it."""

from __future__ import annotations

import threading
from typing import Final

from etsy_listings.core.clients.pinterest import Environment
from etsy_listings.core.pinterest.ledger import PostingLedger
from etsy_listings.core.workspace.workspace import Workspace

MAKING_LOCK: Final = threading.Lock()
"""One pin made or settled at a time, so two on the same new board don't both make it."""
WEEK_LOCK: Final = threading.Lock()
"""One pin week change at a time in this process (the server is the only writer), so two
``pin add`` calls never fill one slot."""

UPLOADING: Final = "It's being uploaded to Pinterest"
UNANSWERED: Final = "It may be on Pinterest already"


def lock_reason(workspace: Workspace, pin_id: str) -> str | None:
    """Why nothing on the pin may change for now, or ``None``."""
    attempt = PostingLedger(workspace).on(Environment.PRODUCTION, pin_id)
    if attempt is None:
        return None
    return UPLOADING if attempt.unanswered is None else UNANSWERED
