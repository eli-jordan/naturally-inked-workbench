"""The weekly Pinterest pins' timed jobs (technical design, *Timed jobs*; ADR-0067).

``pinterest_signals`` runs with the server's jobs. The rest push to the seller or hold numbers
the routes answer with, so ``create_app`` makes them with its own services."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final

from etsy_listings.core.application.dependencies import ClientFactories
from etsy_listings.core.application.pinterest.auto_adjust import adjust_if_due
from etsy_listings.core.application.pinterest.checks import (
    check_published,
    keep_to_own,
    listed_back_to,
    read_back,
)
from etsy_listings.core.application.pinterest.connection import PinterestConnection
from etsy_listings.core.application.pinterest.live_stats import LiveStats
from etsy_listings.core.application.pinterest.lookup import Lookup
from etsy_listings.core.application.pinterest.post_now import settle_posts_if_due, unsettled_since
from etsy_listings.core.application.pinterest.posting import run_turns
from etsy_listings.core.application.pinterest.remakes import end_overdue_remakes
from etsy_listings.core.application.pinterest.shadow import run_shadow
from etsy_listings.core.application.pinterest.weeks import (
    PinterestPushes,
    build_week,
    end_timed_out_builds,
)
from etsy_listings.core.application.scheduler import TimedJob
from etsy_listings.core.clients.t3 import T3Client
from etsy_listings.core.clock import utc_now
from etsy_listings.core.pinterest.signals import refresh_signals
from etsy_listings.core.workspace.workspace import Workspace

SIGNALS_JOB: Final = "pinterest_signals"
BUILD_JOB: Final = "pinterest_build"
TURNS_JOB: Final = "pinterest_turns"
SHADOW_JOB: Final = "pinterest_shadow"
STATS_JOB: Final = "pinterest_stats"
SIGN_IN_JOB: Final = "pinterest_sign_in"

__all__ = [
    "BUILD_JOB",
    "SHADOW_JOB",
    "SIGNALS_JOB",
    "SIGN_IN_JOB",
    "STATS_JOB",
    "TURNS_JOB",
    "PinterestPushes",
    "pin_week_jobs",
]

_log = logging.getLogger(__name__)


def pinterest_jobs(workspace: Workspace, clients: ClientFactories) -> tuple[TimedJob, ...]:
    def signals() -> None:
        _refresh_signals(workspace, clients)

    return (
        TimedJob(SIGNALS_JOB, timedelta(days=1), signals, label="Reading Etsy views for Pinterest"),
    )


def pin_week_jobs(  # noqa: PLR0913 -- the app's services, then two test seams with a default
    workspace: Workspace,
    clients: ClientFactories,
    pushes: PinterestPushes,
    connection: PinterestConnection,
    live: LiveStats,
    *,
    clock: Callable[[], datetime] = utc_now,
    t3: T3Client | None = None,
) -> tuple[TimedJob, ...]:
    """``t3`` defaults to T3 Code through the clients' command host; the simulator passes one
    that records turns instead (plan, P5)."""
    agent = T3Client(clients.cli_host) if t3 is None else t3

    def build() -> None:
        build_week(
            workspace,
            agent,
            now=clock(),
            refresh=lambda: _refresh_signals(workspace, clients),
            live=live,
        )

    def turns() -> None:
        """The build and remake timeouts, posting, what is on Pinterest by now, then what follows
        from the stats."""
        now = clock()
        days = (unsettled_since(workspace, now=now), listed_back_to(workspace, connection, now=now))
        back_to = min((day for day in days if day is not None), default=None)
        lookup = Lookup(workspace, connection, clock=clock, back_to=back_to)
        _run_each(
            lambda: end_timed_out_builds(workspace, pushes, now=now),
            lambda: end_overdue_remakes(workspace, pushes, now=now),
            lambda: keep_to_own(lookup),
            lambda: settle_posts_if_due(lookup),
            lambda: run_turns(workspace, connection, agent, pushes, now=now),
            lambda: check_published(lookup, pushes),
            lambda: read_back(lookup),
            live.expire,
            lambda: adjust_if_due(workspace, live),
        )

    def shadow() -> None:
        run_shadow(Lookup(workspace, connection, clock=clock))

    return (
        TimedJob(BUILD_JOB, timedelta(minutes=5), build, label="Building next week's pins"),
        TimedJob(TURNS_JOB, timedelta(minutes=1), turns, label="Checking Pinterest turns"),
        # Apart from the turns, whose reads could make a copy late.
        TimedJob(SHADOW_JOB, timedelta(minutes=1), shadow, label="Making Pinterest test copies"),
        # Reads once a day; a minute's wait at most after a restart, a sign-in or a retry's time.
        TimedJob(
            STATS_JOB, timedelta(minutes=1), live.read_if_due, label="Reading Pinterest stats"
        ),
        TimedJob(
            SIGN_IN_JOB,
            timedelta(days=1),
            connection.keep_signed_in,
            label="Renewing the Pinterest sign-ins",
        ),
    )


def _run_each(*steps: Callable[[], None]) -> None:
    """Every step, whichever of them fails: one that fails each minute would otherwise keep the
    ones after it from ever running. The scheduler logs what is raised."""
    failures: list[Exception] = []
    for step in steps:
        try:
            step()
        except Exception as exc:  # noqa: BLE001 -- raised below, once every step has run
            failures.append(exc)
    if failures:
        raise ExceptionGroup("some of the Pinterest steps failed", failures)


def _refresh_signals(workspace: Workspace, clients: ClientFactories) -> None:
    """The shop's active listings' creation dates, views and favourites, for the shortlist;
    nothing until the shop has an Etsy shop id and an app key."""
    shop_id = workspace.defaults.etsy.shop_id
    client = clients.etsy_market(workspace)
    if shop_id is None or client is None:
        _log.info("Pinterest signals wait for an Etsy shop id and app key")
        return
    refresh_signals(workspace, client, shop_id, now=datetime.now(UTC))
