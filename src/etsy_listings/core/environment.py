"""The app's own environment variables, each read by its name or by its older ``ETSY_LISTINGS_``
one."""

from __future__ import annotations

import os
from typing import Final

PREFIX: Final = "NATURALLY_INKED_WORKBENCH_"
OLD_PREFIX: Final = "ETSY_LISTINGS_"


def env_names(variable: str) -> list[str]:
    """Every name ``variable`` answers to, the one that wins first; another program's
    variable has only its own."""
    for prefix in (PREFIX, OLD_PREFIX):
        if variable.startswith(prefix):
            suffix = variable.removeprefix(prefix)
            return [PREFIX + suffix, OLD_PREFIX + suffix]
    return [variable]


def env_name_set(variable: str) -> str | None:
    """The name :func:`read_env` takes the value from. Empty counts as unset, as in Typer."""
    return next((name for name in env_names(variable) if os.environ.get(name)), None)


def read_env(variable: str) -> str | None:
    name = env_name_set(variable)
    return os.environ[name] if name else None
