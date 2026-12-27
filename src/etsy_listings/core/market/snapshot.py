"""Latest market research snapshot per listing, stored in `.cache/cache.db` (ADR-0078)."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from datetime import datetime

from pydantic import BaseModel

from etsy_listings.core.market.block import market_block
from etsy_listings.core.market.models import MarketResult, PhraseScore, ScoredListing
from etsy_listings.core.workspace.atomic import read_model
from etsy_listings.core.workspace.derived import Derived
from etsy_listings.core.workspace.workspace import Workspace

_log = logging.getLogger(__name__)

_ADOPTED_SUFFIX = "-imported"


class MarketSnapshot(BaseModel, frozen=True, use_attribute_docstrings=True):
    """One listing's latest market research, as the top listings panel reads it back."""

    queries: tuple[str, ...]
    found: int
    scored: int
    searched_at: datetime
    listings: tuple[ScoredListing, ...]
    phrases: tuple[PhraseScore, ...]
    relaxed: bool
    empty: bool
    block: str
    """The market block the proposal was given; ``""`` for an empty result."""

    @classmethod
    def of(cls, result: MarketResult, *, searched_at: datetime) -> MarketSnapshot:
        return cls(
            queries=result.queries,
            found=result.found,
            scored=result.scored,
            searched_at=searched_at,
            listings=result.listings,
            phrases=result.phrases,
            relaxed=result.relaxed,
            empty=result.empty,
            block=market_block(result),
        )


def save(workspace: Workspace, name: str, snapshot: MarketSnapshot) -> None:
    kept = _kept(workspace)
    kept.write(lambda conn: kept.insert(conn, [(name, "", snapshot.model_dump_json())]))


def _kept(workspace: Workspace) -> Derived:
    return Derived.of(workspace, "market")


def load(workspace: Workspace, name: str) -> MarketSnapshot | None:
    """``name``'s snapshot, or ``None`` when it has none or it is unreadable."""
    with contextlib.suppress(ValueError):
        raw = _kept(workspace).get(name)
        return None if raw is None else MarketSnapshot.model_validate_json(raw)
    return None


def move(workspace: Workspace, old: str, new: str) -> None:
    if old != new:
        _kept(workspace).move(old, new)


def remove(workspace: Workspace, name: str) -> None:
    _kept(workspace).remove(name)


def adopt_files(workspace: Workspace) -> int:
    """Store the snapshots an app from before ``cache.db`` kept as files, and set their folder
    aside as ``snapshots-imported``. Unlike the other caches, nothing fetches these again until
    the seller asks for research. A listing researched since keeps its newer one."""
    folder = workspace.market_snapshots_dir()
    rows: list[tuple[str, str]] = []
    for path in sorted(folder.glob("*.json")):
        saved = read_model(path, MarketSnapshot, None)
        if saved is not None:
            rows.append((path.stem, saved.model_dump_json()))

    def persist(conn: sqlite3.Connection) -> int:
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO derived (kind, key, stamp, value) VALUES ('market', ?, '', ?)",
            rows,
        )
        return conn.total_changes - before

    stored = _kept(workspace).write(persist) if rows else 0
    if folder.is_dir():
        try:
            folder.replace(folder.with_name(folder.name + _ADOPTED_SUFFIX))
        except OSError as exc:
            _log.warning("%s: can't set it aside yet: %s", folder, exc)
    return stored
