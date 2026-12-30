"""Which module may name each of Pinterest's tables (pinterest-architecture technical design, *Who
may name a table*). An Import Linter contract can't say this: many modules import
``AccountIdentity``, and none of them may touch its tables."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import etsy_listings

SOURCE = Path(etsy_listings.__file__).parent
MIGRATIONS = "core/workspace/sqlite.py"
IDENTITY = "core/pinterest/identity.py"
LEDGER = "core/pinterest/ledger.py"
CSV_UPLOAD = "core/pinterest/csv_upload.py"
SHADOW_COPIES = "core/pinterest/shadow_copies.py"
OWNERS = {
    "pinterest_boards": IDENTITY,
    "pinterest_own_boards": IDENTITY,
    "pinterest_excluded": IDENTITY,
    "pinterest_sandbox_boards": IDENTITY,
    "pinterest_unresolved_boards": IDENTITY,
    "pinterest_claims": LEDGER,
    "pinterest_uploads": CSV_UPLOAD,
    "pinterest_shadow": SHADOW_COPIES,
}
SAME_WORD = {"pinterest_shadow": {"core/application/pinterest/jobs.py"}}
"""Modules that name something else the same: the timed job is called what its table is."""


def _naming(table: str) -> set[str]:
    """The source files with the table's name in them, docstrings too."""
    word = re.compile(rf"\b{table}\b")
    files = SOURCE.rglob("*.py")
    return {
        file.relative_to(SOURCE).as_posix()
        for file in files
        if word.search(file.read_text(encoding="utf-8"))
    }


@pytest.mark.parametrize(("table", "owner"), OWNERS.items())
def test_only_its_owner_and_the_migrations_name_a_table(table: str, owner: str) -> None:
    assert _naming(table) - SAME_WORD.get(table, set()) == {owner, MIGRATIONS}
