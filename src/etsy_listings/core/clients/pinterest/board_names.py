"""The names that keep the sandbox's boards apart from the account's own (ADR-0082). Production
lists both, and a bulk CSV names its boards, so no two may ever have the same name."""

from __future__ import annotations

import hashlib
from typing import Final

from etsy_listings.core.clients.pinterest.oauth import Environment

SANDBOX_PREFIX: Final = "Sandbox · "
"""Kept for the sandbox: no board of the seller's own may start with it."""
NAME_MAX: Final = 50
"""Pinterest's limit as published guides give it. Its OpenAPI description gives none."""
_DIGEST: Final = 6


def sandbox_board_name(name: str) -> str:
    """The sandbox board that copies of pins on ``name`` go on. One too long is cut and ends in a
    code made from the whole name, so that two boards never share one."""
    words = " ".join(name.split())
    room = NAME_MAX - len(SANDBOX_PREFIX)
    if len(words) > room:
        code = hashlib.sha256(words.casefold().encode()).hexdigest()[:_DIGEST]
        words = f"{words[: room - _DIGEST - 2].rstrip()} #{code}"
    return SANDBOX_PREFIX + words


def is_sandbox_name(name: str) -> bool:
    """Whether the name is kept for the sandbox, whatever its case and spacing."""
    return _joined(name).startswith(_joined(SANDBOX_PREFIX))


def _joined(text: str) -> str:
    return "".join(text.casefold().split())


def check_board_name(environment: Environment, name: str) -> None:
    """Called before any board is made: a sandbox board has the prefix and no other board does."""
    if environment is Environment.SANDBOX and not name.startswith(SANDBOX_PREFIX):
        raise ValueError(f"a sandbox board's name starts with {SANDBOX_PREFIX!r}, not {name!r}")
    if environment is not Environment.SANDBOX and is_sandbox_name(name):
        raise ValueError(f"{name!r} is a name for the sandbox's boards only")
