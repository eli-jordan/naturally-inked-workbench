"""Pin stats for tests (ADR-0082): one pin's days, a production sign-in, and numbers held as a
finished read leaves them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta

from etsy_listings.core import connections
from etsy_listings.core.application.pinterest.live_stats import LiveStats, StatsRead
from etsy_listings.core.clients.pinterest import Environment, PinDay, PinterestTokenStore
from etsy_listings.core.pinterest import auth_state, inventory_state
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.pinterest_api import Clock, Grant, pair


def day(on: date, clicks: int = 0, *, pending: bool = False, **counts: int) -> PinDay:
    status = "PROCESSING" if pending else "READY"
    return PinDay(date=on, data_status=status, outbound_clicks=clicks, **counts)


def sign_in(
    workspace: Workspace,
    environment: Environment = Environment.PRODUCTION,
    *,
    at: datetime | None = None,
) -> None:
    path = connections.pinterest_tokens_file(workspace.root, environment)
    clock = Clock(at or datetime.now(UTC))
    PinterestTokenStore(path, Grant(environment), now=clock).record(pair())
    auth_state.signed_in(workspace, environment)


def linked(workspace: Workspace) -> None:
    """The pins' links have been looked for since the sign-in."""
    signed_in = auth_state.read(workspace, Environment.PRODUCTION)
    inventory_state.set_linked(workspace, signed_in.generation)


def hold(
    workspace: Workspace,
    live: LiveStats,
    pins: Mapping[str, Sequence[PinDay]],
    *,
    read_at: datetime | None = None,
) -> None:
    """``live`` starts with ``pins``' numbers in a fresh cache file, signed in, with every pin's
    link looked for."""
    sign_in(workspace)
    linked(workspace)
    at = read_at or datetime.now(UTC)
    held = StatsRead(
        sign_in=auth_state.read(workspace, Environment.PRODUCTION).generation,
        read_at=at,
        start=at.date() - timedelta(days=89),
        end=at.date(),
        pins={pin: tuple(days) for pin, days in pins.items()},
    )
    path = workspace.pinterest_stats_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(held.model_dump_json().encode("utf-8"))
    live.start()
