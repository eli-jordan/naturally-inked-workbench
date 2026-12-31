"""What a disconnect drops from ``state.db`` (D1, ADR-0082)."""

from __future__ import annotations

from etsy_listings.core.pinterest import identity, ledger, shadow_copies, store
from etsy_listings.core.workspace.sqlite import state_db
from etsy_listings.core.workspace.workspace import Workspace


def forget_pinterest(workspace: Workspace) -> None:
    """Everything a disconnect drops, in one transaction: one that stopped half way would leave
    ids behind. Each module forgets in its own tables."""
    with state_db(workspace).write() as conn:
        store.forget_in(conn)
        shadow_copies.forget_in(conn)
        identity.forget_in(conn)
        ledger.forget_in(conn)
