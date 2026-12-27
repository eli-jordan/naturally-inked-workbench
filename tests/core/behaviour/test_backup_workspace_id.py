"""The workspace ID: every snapshot is tagged with it, and the retention keeps this
workspace's snapshots by it (workspace-backup spec, *Backup run* step 5; ADR-0061).
Against the in-memory repository.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from etsy_listings.core.application import workspace_settings
from etsy_listings.core.application.backup_repository import (
    SEVERAL_WORKSPACES,
    WorkspaceId,
    backup_settings,
    ensure_workspace_id,
)
from etsy_listings.core.application.yaml_documents import DocumentView
from etsy_listings.core.config.settings import RetentionSettings, Settings
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.backups import NOW, OTHER_ID, WORKSPACE_ID, Backups

pytestmark = pytest.mark.usefixtures("no_ambient_backup")


@pytest.mark.parametrize(
    ("saved", "snapshots", "chosen", "notice"),
    [
        (None, [], None, None),
        (None, [None, WORKSPACE_ID], WORKSPACE_ID, None),
        (None, [WORKSPACE_ID, OTHER_ID], None, SEVERAL_WORKSPACES),
        (WORKSPACE_ID, [OTHER_ID], WORKSPACE_ID, None),
    ],
    ids=["a new one", "the one its snapshots carry", "a new one beside several", "the saved one"],
)
def test_a_run_settles_the_workspace_id_and_keeps_its_snapshots_by_it(
    workspace: Workspace,
    saved: str | None,
    snapshots: list[str | None],
    chosen: str | None,
    notice: str | None,
) -> None:
    """A ``chosen`` of None is a new ID. Untagged snapshots, from before workspace IDs, are
    not counted."""
    backups = Backups(workspace)
    retention = RetentionSettings(keep_within_days=8, weekly=1, monthly=2)
    backups.configure(workspace_id=saved, retention=retention)
    for tag in snapshots:
        backups.restic.add_snapshot(NOW - timedelta(days=1), tag)

    first = backups.runner.run()
    settings = workspace.settings_file().read_bytes()
    second = backups.runner.run()

    assert workspace.settings_file().read_bytes() == settings
    settled = backup_settings(workspace).workspace_id
    assert settled is not None
    assert str(uuid.UUID(settled)) == settled
    assert settled == chosen or (chosen is None and settled not in snapshots)
    assert (first.outcome, second.outcome) == ("succeeded", "succeeded")
    assert (first.notice, second.notice) == (notice, None)
    assert [made.workspace_id for made in backups.restic.snapshots[-2:]] == [settled, settled]
    assert backups.restic.forgotten == [(retention, settled)] * 2


def test_an_id_another_writer_saves_first_is_the_one_both_end_with(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    Backups(workspace).configure(workspace_id=None)
    real_read = workspace_settings.read_settings
    reads: list[DocumentView[Settings]] = []

    def read_then_lose_the_race(target: Workspace) -> DocumentView[Settings]:
        reads.append(real_read(target))
        if len(reads) == 1:
            workspace_settings.edit_settings(
                target,
                expected_revision=reads[0].revision,
                changes={workspace_settings.BACKUP_WORKSPACE_ID: OTHER_ID},
                editable=(workspace_settings.BACKUP_WORKSPACE_ID,),
            )
        return reads[-1]

    monkeypatch.setattr(workspace_settings, "read_settings", read_then_lose_the_race)

    assert ensure_workspace_id(workspace) == WorkspaceId(OTHER_ID)
    assert backup_settings(workspace).workspace_id == OTHER_ID
