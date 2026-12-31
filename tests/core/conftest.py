"""Fixtures the core tests share."""

from __future__ import annotations

from pathlib import Path

import pytest

from etsy_listings.core.backup.binary import RESTIC_BINARY_ENV_VAR
from etsy_listings.core.config.secrets import BACKUP_PASSWORD_VAR
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.batches import Batching, Staging
from tests.support.builders import edit_listing
from tests.support.environment import clear_env

PROOF_MODEL = "nano-banana-2.1"


@pytest.fixture
def workspace(workspace_root: Path, request: pytest.FixtureRequest) -> Workspace:
    """The fixture workspace's copy, discovered; under the ``custom_listing`` mark its listing
    is a custom listing proofed with one model. A test module that needs more in it overrides
    this fixture."""
    if request.node.get_closest_marker("custom_listing"):
        edit_listing(workspace_root, kind="custom", custom={"proofs": [{"model": PROOF_MODEL}]})
    return Workspace.discover(root_override=workspace_root)


@pytest.fixture
def ws(workspace_root: Path) -> Workspace:
    """The fixture workspace's copy, discovered."""
    return Workspace.discover(root_override=workspace_root)


@pytest.fixture
def staging(workspace_root: Path) -> Staging:
    """The fixture workspace with a listing template saved, ready to stage into."""
    return Staging.ready(workspace_root)


@pytest.fixture
def batching(workspace_root: Path) -> Batching:
    return Batching.ready(workspace_root)


@pytest.fixture
def no_ambient_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    """No backup password or restic binary leaks in from the shell running the tests."""
    clear_env(monkeypatch, BACKUP_PASSWORD_VAR)
    clear_env(monkeypatch, RESTIC_BINARY_ENV_VAR)
