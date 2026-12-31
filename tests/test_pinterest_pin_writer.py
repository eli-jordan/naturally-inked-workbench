"""Only ``lifecycle.py`` changes a pin's place in its lifecycle (pinterest-architecture technical
design, *PR 4: the pin lifecycle*). ``status``, ``error`` and ``url`` are keys of other records
too, so nothing here looks for those."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

import etsy_listings

CORE = Path(etsy_listings.__file__).parent / "core"
WRITER = CORE / "pinterest" / "lifecycle.py"
ITS_FIELDS = {
    "pinterest_id",
    "id_verified",
    "checks",
    "checked_again_at",
    "posted_early",
    "published_at",
    "dispatch",
    "look_again",
}
NOT_THE_LIVE_PIN = {("model.py", "_seller_s_own")}
"""Where a dict with those keys is no change to a pin: a shadow copy's own record of what the
seller approved."""


def _writes(source: str) -> Iterator[str]:
    """The function, or ``<module>``, of each write of a lifecycle field and each import of the
    status diagram."""
    tree = ast.parse(source)
    inside = {
        id(node): function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
    }
    for node in ast.walk(tree):
        if _names_a_field(node) or _imports_the_diagram(node):
            yield inside.get(id(node), "<module>")


def _names_a_field(node: ast.AST) -> bool:
    if not isinstance(node, ast.Dict):
        return False
    keys = {key.value for key in node.keys if isinstance(key, ast.Constant)}
    return bool(keys & ITS_FIELDS)


def _imports_the_diagram(node: ast.AST) -> bool:
    if isinstance(node, ast.ImportFrom):
        return any(alias.name == "_MOVES" for alias in node.names)
    return isinstance(node, ast.Attribute) and node.attr == "_MOVES"


def test_no_other_module_writes_a_pin_s_lifecycle() -> None:
    files = [
        file
        for folder in (CORE / "pinterest", CORE / "application" / "pinterest")
        for file in folder.rglob("*.py")
        if file != WRITER
    ]

    writes = {
        (file.name, function)
        for file in files
        for function in _writes(file.read_text(encoding="utf-8"))
    }

    assert writes == NOT_THE_LIVE_PIN


@pytest.mark.parametrize(
    "planted",
    [
        *(f'pin.model_copy(update={{"{field}": None}})' for field in sorted(ITS_FIELDS)),
        "from etsy_listings.core.pinterest.lifecycle import _MOVES",
        "lifecycle._MOVES",
    ],
)
def test_a_planted_write_is_found(planted: str) -> None:
    assert list(_writes(f"def sneaky():\n    {planted}\n")) == ["sneaky"]
