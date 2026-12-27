from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from etsy_listings.core.application import workspace_settings
from etsy_listings.core.application.backup_provisioning import (
    BackupsSetUpError,
    Connected,
    ConnectPasswordError,
    NewBlock,
    PasswordSource,
    Provisioning,
    Source,
    provision,
    source_for,
)
from etsy_listings.core.application.backup_repository import (
    BackupEnvironment,
    backup_settings,
    has_repository,
)
from etsy_listings.core.application.refusals import InvalidDocumentEditError
from etsy_listings.core.config.settings import RetentionSettings
from etsy_listings.core.errors import ConflictError, RefusedError
from etsy_listings.core.workspace.workspace import Workspace

PASSWORD_FIELD = "password"
"""The set-up form's password, as a refusal's field."""


@dataclass(frozen=True)
class BackupSetUp:
    repository: Path
    destinations: tuple[Path, ...]
    interval_hours: int
    retention: RetentionSettings
    password: str
    expected_revision: str


class ExistingBackupPasswordError(InvalidDocumentEditError):
    def __init__(self, source: Path) -> None:
        message = (
            f"{source} already holds a backup, and this password does not open it. Enter "
            "that backup's password to connect it. Nothing was saved."
        )
        RefusedError.__init__(self, message)
        self.field_errors = {PASSWORD_FIELD: message}


def set_up_source(workspace: Workspace, answers: BackupSetUp) -> Source:
    if workspace_settings.read_settings(workspace).model.backup is not None:
        raise BackupsSetUpError
    return source_for(answers.destinations)


def set_up_backup(
    workspace: Workspace,
    answers: BackupSetUp,
    source: Source,
    env: BackupEnvironment,
    *,
    trying: Callable[[Path], None] | None = None,
) -> Connected | None:
    asked = Provisioning(
        storage=answers.repository,
        source=source,
        password=PasswordSource.typed(answers.password),
        expected_revision=answers.expected_revision,
        new_block=NewBlock(answers.destinations, answers.interval_hours, answers.retention),
    )
    told = None if trying is None else _copies_only(trying)
    try:
        done = provision(workspace, asked, env, trying=told)
    except ConnectPasswordError as exc:
        raise ExistingBackupPasswordError(exc.source) from None
    return done.brought if isinstance(done.brought, Connected) else None


def _copies_only(trying: Callable[[Path], None]) -> Callable[[Path | None], None]:
    def told(source: Path | None) -> None:
        if source is not None:
            trying(source)

    return told


@dataclass(frozen=True)
class Replacement:
    repository: Path
    password: str | None
    """Used only when none is stored."""
    expected_revision: str


def replace_missing_repository(
    workspace: Workspace, source: Source, answers: Replacement, env: BackupEnvironment
) -> None:
    settings = backup_settings(workspace)
    if has_repository(settings.repository):
        raise ConflictError(
            f"{settings.repository} already holds the backup repository; there is nothing to "
            "replace."
        )
    asked = Provisioning(
        storage=answers.repository,
        source=source,
        password=PasswordSource.stored_or(lambda _source: answers.password),
        expected_revision=answers.expected_revision,
    )
    provision(workspace, asked, env)
