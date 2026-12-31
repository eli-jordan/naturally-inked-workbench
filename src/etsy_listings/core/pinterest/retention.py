"""What the pin weeks keep on disk only for a time: old weeks' folders, deleted by the daily
``retention`` job (technical design, *Media and rendering*), whose records stay in ``state.db``
for This Year and Pin stats; and Pinterest's numbers, which may not outlive a day (ADR-0082)."""

from __future__ import annotations

import shutil
from datetime import date, timedelta
from typing import Final

from etsy_listings.core.workspace.workspace import Workspace

KEEP_FOR: Final = timedelta(weeks=8)


def clear_old_pin_weeks(workspace: Workspace, *, today: date) -> None:
    """Deletes each ``.state/pinterest/<Monday>/`` more than 8 weeks before ``today``; a folder
    not named by a date isn't a pin week's and stays."""
    root = workspace.pinterest_dir()
    if not root.is_dir():
        return
    for folder in root.iterdir():
        try:
            monday = date.fromisoformat(folder.name)
        except ValueError:
            continue
        if folder.is_dir() and monday < today - KEEP_FOR:
            shutil.rmtree(folder)


def clear_read_back_files(workspace: Workspace) -> None:
    """Deletes what the agent once read in Chrome each Monday, which has every pin's numbers in
    it; backups would keep it."""
    for found in workspace.pinterest_dir().glob("*/run/readback-*.json"):
        found.unlink(missing_ok=True)


def delete_stats(workspace: Workspace) -> None:
    """The one-day cache, with what a write that never finished left beside it."""
    path = workspace.pinterest_stats_file()
    for found in (path, *path.parent.glob(f".{path.name}.*.tmp")):
        found.unlink(missing_ok=True)
