"""The backup status, history, Back up now, set-up, repair, restore and
missing-repository endpoints."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from etsy_listings.core.application import backup_setup
from etsy_listings.core.application.backup_coordinator import BackupCoordinator
from etsy_listings.core.application.backup_overview import BackupOverview
from etsy_listings.core.application.backup_provisioning import DestinationHoldsRepositoryError
from etsy_listings.core.application.backup_restore import default_target
from etsy_listings.core.application.refusals import InvalidDocumentEditError
from etsy_listings.core.errors import ConflictError, RefusedError, StaleError
from etsy_listings.core.workspace.userpath import to_native_path
from etsy_listings.server.api.app_state import App, Shop
from etsy_listings.server.api.refusal_status import BackupRefusal, refusal_status
from etsy_listings.server.api.schemas import (
    BackupConnected,
    BackupConnectRequest,
    BackupHistoryResponse,
    BackupNewRepositoryRequest,
    BackupRepairRequest,
    BackupRepairResponse,
    BackupRestoreRequest,
    BackupSetUpRequest,
    BackupSetUpResponse,
    BackupSnapshot,
    BackupSnapshotsResponse,
    from_object,
)

router = APIRouter(prefix="/api/backup", tags=["backup"])


@router.get("")
def backup_status(services: App) -> BackupOverview:
    return services.backups.overview()


@router.get("/history")
def backup_history(services: App) -> BackupHistoryResponse:
    return BackupHistoryResponse(runs=services.backups.history())


@router.get("/snapshots")
def backup_snapshots(workspace: Shop, services: App) -> BackupSnapshotsResponse:
    """restic's snapshots, for the restore dialog: a run's history entry
    may be gone, and a snapshot made by hand has none."""
    backups = services.backups
    root = workspace.root
    return BackupSnapshotsResponse(
        workspace=str(root),
        snapshots=[
            from_object(BackupSnapshot, s, restore_target=str(default_target(root, s)))
            for s in reversed(backups.snapshots())
        ],
    )


@router.post("/restore", status_code=202)
def start_restore(services: App, body: BackupRestoreRequest) -> BackupOverview:
    """Restore a snapshot into a new folder."""
    backups = services.backups
    backups.start_restore(body.snapshot, to_native_path(body.target))
    return backups.overview()


@router.post("/restore/stop")
def stop_restore(services: App) -> BackupOverview:
    """Stop the restore, answering once it has."""
    backups = services.backups
    backups.stop_restore()
    return backups.overview()


@router.post("/run", status_code=202)
def back_up_now(services: App) -> BackupOverview:
    """Start a backup."""
    backups = services.backups
    backups.run_now()
    return backups.overview()


_STALE = "settings.yaml changed since the page read it"


@router.post("/setup", status_code=202, response_model=BackupSetUpResponse)
def set_up(services: App, body: BackupSetUpRequest) -> BackupSetUpResponse | JSONResponse:
    """Write the ``backup:`` block and the password, create the repository
    and the destination folders, then start the first backup. A refusal
    writes nothing.

    When a destination already holds a backup, connects it instead, as
    ``/connect`` does, answering once it is copied: ``connected`` names the
    destination."""
    backups = services.backups
    answers = backup_setup.BackupSetUp(
        repository=to_native_path(body.repository),
        destinations=tuple(to_native_path(path) for path in body.destinations),
        interval_hours=body.interval_hours,
        retention=body.retention,
        password=body.password,
        expected_revision=body.revision,
    )
    connected: list[BackupConnected] = []

    def run() -> None:
        found = backups.set_up(answers)
        if found is not None:
            connected.append(
                BackupConnected(
                    destination=str(found.source),
                    snapshots=len(found.snapshots),
                    notice=found.notice,
                )
            )

    answer = _answer(backups, run)
    if isinstance(answer, JSONResponse):
        return answer
    found = connected[0] if connected else None
    return BackupSetUpResponse.model_validate(answer.model_dump() | {"connected": found})


@router.post("/repository", status_code=202, response_model=BackupOverview)
def create_repository(
    services: App, body: BackupNewRepositoryRequest
) -> BackupOverview | JSONResponse:
    """Create a new repository while the configured one is missing, save
    its folder, and start the first backup."""
    backups = services.backups
    answers = backup_setup.Replacement(
        to_native_path(body.repository), body.password, body.revision
    )
    return _answer(backups, lambda: backups.create_repository(answers))


@router.post("/connect", response_model=BackupOverview)
def connect_repository(services: App, body: BackupConnectRequest) -> BackupOverview | JSONResponse:
    """Copy an existing repository to local disk, check the password opens
    it, then use it; answers once it is connected and saves nothing on a
    refusal."""
    backups = services.backups
    answers = backup_setup.Replacement(
        to_native_path(body.repository), body.password, body.revision
    )
    return _answer(backups, lambda: backups.connect(to_native_path(body.source), answers))


def _answer(
    backups: BackupCoordinator, action: Callable[[], None]
) -> BackupOverview | JSONResponse:
    try:
        action()
    except (StaleError, ConflictError, RefusedError) as exc:
        return _refusal(exc)
    return backups.overview()


@router.post("/repair")
def repair(services: App, body: BackupRepairRequest) -> BackupRepairResponse:
    """Set aside a destination's changed and unexpected files and copy it
    again (spec, *Changed and unexpected files*). Answers when it ends."""
    result = services.backups.repair(to_native_path(body.destination))
    return BackupRepairResponse(
        set_aside=None if result.set_aside is None else str(result.set_aside),
        moved=list(result.moved),
        outcome=result.copy.outcome,
        message=result.copy.message,
    )


def _refusal(exc: StaleError | ConflictError | RefusedError) -> JSONResponse:
    refusal = BackupRefusal(
        detail=str(exc),
        field_errors=exc.field_errors if isinstance(exc, InvalidDocumentEditError) else {},
        connect_from=(
            str(exc.destination) if isinstance(exc, DestinationHoldsRepositoryError) else None
        ),
    )
    return JSONResponse(status_code=refusal_status(exc), content=refusal.model_dump())
