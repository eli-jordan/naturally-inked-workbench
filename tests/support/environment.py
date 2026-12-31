"""The app's environment variables in a test, under both the names each answers to."""

from __future__ import annotations

import pytest

from etsy_listings.core.environment import env_names


def clear_env(monkeypatch: pytest.MonkeyPatch, *variables: str) -> None:
    """Nothing the shell or CI exports reaches the test, whichever name it uses."""
    for variable in variables:
        for name in env_names(variable):
            monkeypatch.delenv(name, raising=False)
