"""Fixtures for the command line's tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from etsy_listings.core.config.secrets import PRINTIFY_TOKEN_VAR

from tests.support.setup_wizard import SetupWizard


@pytest.fixture
def wizard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SetupWizard:
    """`setup` for an empty directory. A developer machine has PRINTIFY_API_TOKEN set; these
    tests decide for themselves whether a token is already available."""
    monkeypatch.delenv(PRINTIFY_TOKEN_VAR, raising=False)
    return SetupWizard(tmp_path / "workspace", monkeypatch)
