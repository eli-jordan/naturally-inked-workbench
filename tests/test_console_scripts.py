"""The commands the package installs: the full name, its short alias, and nothing else."""

from __future__ import annotations

import tomllib
from pathlib import Path


def test_the_command_and_its_alias_are_one_app() -> None:
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text("utf-8"))

    assert project["project"]["scripts"] == {
        "naturally-inked-workbench": "etsy_listings.cli.app:main",
        "workbench": "etsy_listings.cli.app:main",
    }
