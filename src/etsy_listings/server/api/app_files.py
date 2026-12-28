"""The app's own files as a device keeps them (ADR-0081)."""

from __future__ import annotations

from fastapi import APIRouter, Response

router = APIRouter(tags=["app files"])

APP_FILES = "app-files.json"
"""The build's list, which the service worker reads (``src/ui/appFiles.ts``)."""


@router.post("/api/app-files/clear", status_code=204)
def clear_kept_files(response: Response) -> None:
    """Empties the browser's cache of this app, pictures included. The header leaves the service
    worker, its versions and its push subscription alone."""
    response.headers["Clear-Site-Data"] = '"cache"'
