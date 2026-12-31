"""Seller sessions: the run the design agent opens with ``naturally-inked-workbench design session``
when the seller asks for changes in the owner's thread and no run is open for them (technical
design, *Threads and turns*).

A session is an ``interactive`` run (job ``session`` on an order, ``samples`` on a listing)
the queue never sends. It takes writes under the shop's per-run spend cap, read from its own
ledger, and no version cap, until it closes: when the app sends its next job into the
thread, when the buyer approves, or an hour after its last write. Its order gets one
timeline entry when it closes, with its versions and total cost.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final

from pydantic import JsonValue

from etsy_listings.core.application.orders import samples, turns
from etsy_listings.core.application.orders.run_budgets import run_budget
from etsy_listings.core.clients.t3 import ThreadRun
from etsy_listings.core.errors import ConflictError
from etsy_listings.core.orders import transitions
from etsy_listings.core.orders.model import CustomPart
from etsy_listings.core.orders.runs import Owner, RunRecord, ledger_spend, samples_owners
from etsy_listings.core.orders.store import OrderStore
from etsy_listings.core.workspace.workspace import Workspace

IDLE_LIMIT: Final = timedelta(hours=1)
"""A session with no write for this long closes."""

CLOSED_BY_JOB: Final = "Closed: the app sent its next job into the thread."
CLOSED_BY_APPROVAL: Final = "Closed: the buyer approved the design."
CLOSED_IDLE: Final = "Closed after an hour with no changes."
CLOSED_SPENT: Final = "Closed: its budget was spent."


def open_session(workspace: Workspace, named: str, *, at: datetime) -> RunRecord:
    """``design session <receipt|listing>``: the owner's open session, or a new one."""
    receipt = int(named) if named.isdigit() else None
    owner = Owner(workspace, receipt, "" if named.isdigit() else named)
    with owner.lock():
        order = None if receipt is None else OrderStore(workspace).require_custom(receipt)
        if order is not None and _settled_for_session(order):
            raise ConflictError(
                f"order {receipt} is settled (approved or cancelled), so it takes no more design "
                "work"
            )
        if found := _open_one(owner, at, order):
            return found
        if order is None:
            return samples.new_run(owner, at=at, session=True)
        planned = run_budget(workspace, order)
        return turns.queue(owner, job="session", budget=planned, at=at, session=True)


def _open_one(owner: Owner, at: datetime, order: CustomPart | None) -> RunRecord | None:
    """The newest session that still takes writes. One whose budget is spent closes, so the
    seller's "carry on" gets a fresh session; others past their time are left to the tick."""
    workspace = owner.workspace
    sessions = [r for r in owner.runs() if r.state == "interactive"]
    opened = [r for r in sessions if closed_why(r, order, at) is None]
    for record in opened:
        if _spent(workspace, record) is not None:
            _close(owner, record, at=at, why=CLOSED_SPENT)
    kept = [r for r in opened if _spent(workspace, r) is None]
    return kept[-1] if kept else None


def closed_why(record: RunRecord, order: CustomPart | None, now: datetime) -> str | None:
    """Why the session takes no more writes, or ``None`` while it does. A session opened
    before 2026-12-04 (a job's own ``print-file`` session) keeps its old rule."""
    if order is not None and _settled(record, order):
        return CLOSED_BY_APPROVAL
    last = record.written_at or record.started_at or record.queued_at
    if record.job in ("session", "samples") and now - last >= IDLE_LIMIT:
        return CLOSED_IDLE
    return None


def _settled(record: RunRecord, order: CustomPart) -> bool:
    if record.job == "print-file":
        return transitions.blocked_on(order) != "print_file"
    return _settled_for_session(order)


def _settled_for_session(order: CustomPart) -> bool:
    """Settled, unless a failed print file waits on the seller: a session supplies one."""
    return transitions.design_settled(order) and transitions.blocked_on(order) != "print_file"


def require_budget(workspace: Workspace, record: RunRecord) -> None:
    """Refuse a write once the session's ledger is past its spend cap."""
    spent = _spent(workspace, record)
    if spent is not None:
        raise ConflictError(
            f"seller session {record.id} has spent ${spent:.2f} of its "
            f"${record.caps.max_spend:.2f} budget: tell the seller, and open a fresh session "
            "with `naturally-inked-workbench design session` if they say to carry on"
        )


def _spent(workspace: Workspace, record: RunRecord) -> float | None:
    """What the session spent once it is past its cap; ``None`` while within it."""
    if record.state != "interactive":
        return None
    spent = ledger_spend(workspace, record.id)
    return spent if spent > record.caps.max_spend else None


def close_open(owner: Owner, *, at: datetime) -> None:
    """The app sent the owner's thread its next job: the owner's open sessions close."""
    for record in owner.runs():
        if record.state == "interactive":
            _close(owner, record, at=at, why=CLOSED_BY_JOB)


def close_finished(workspace: Workspace, *, now: datetime) -> None:
    """The ``design_runs`` job: close the sessions whose buyer approved or that sat idle an
    hour."""
    orders = OrderStore(workspace).all_custom()
    owners: list[tuple[Owner, CustomPart | None]] = [
        *((Owner(workspace, order.receipt), order) for order in orders),
        *((owner, None) for owner in samples_owners(workspace)),
    ]
    for owner, order in owners:
        for record in owner.runs():
            why = closed_why(record, order, now) if record.state == "interactive" else None
            if why is not None:
                _close(owner, record, at=now, why=why)


def _close(owner: Owner, record: RunRecord, *, at: datetime, why: str) -> None:
    """End the session as ``finished`` with its ledger's spend."""
    said: dict[str, JsonValue] = {"summary": why, "spend": ledger_spend(owner.workspace, record.id)}
    result = ThreadRun("completed", output=said)
    turns.end(owner, record.id, result, at, ending=frozenset({"interactive"}))
