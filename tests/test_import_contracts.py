"""The Import Linter contracts reject what they exist to reject (ADR-0052).

``uv run lint-imports`` passing on the real tree only shows the tree is clean; it cannot show the
contracts would notice a violation. So this lints a copy of the tree with violations added.

Which test files may import a protected module is a separate check over ``tests/``
(``test_protected_test_imports.py``): these contracts see only ``etsy_listings``.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tomllib
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LEAKS = [
    "etsy_listings.core.to_server -> etsy_listings.server.api",
    "etsy_listings.core.to_framework -> etsy_listings.via_framework -> fastapi",
    "etsy_listings.core.to_cli -> etsy_listings.via_cli -> etsy_listings.cli.terminal",
    "etsy_listings.core.to_prompts -> etsy_listings.via_prompts -> etsy_listings.cli.prompts",
    "etsy_listings.server.to_cli -> etsy_listings.cli.terminal",
    "etsy_listings.server.to_wizard -> etsy_listings.via_wizard -> etsy_listings.cli.setup",
    "etsy_listings.cli.to_startup -> etsy_listings.server.hosting",
    "etsy_listings.cli.ui -> etsy_listings.server.api",
    "etsy_listings.cli.to_api -> etsy_listings.via_api -> etsy_listings.server.api",
    "etsy_listings.server.api.leak -> etsy_listings.core.application.ai.runner",
    "etsy_listings.cli.to_runner -> etsy_listings.core.application.ai.runner",
    "etsy_listings.core.application.batch_workflow -> etsy_listings.core.application.ai.runner",
    "etsy_listings.core.application.ai -> etsy_listings.core.application.ai.runner",
    "etsy_listings.core.clients.pinterest.budget -> etsy_listings.core.application.job_gate",
]
"""Chains of imports to add. The modules exist, or are written to hold the import. ``server.api``
and ``cli.terminal`` import nothing themselves, so no other contract line can catch those leaks."""


def _add_import(tree: Path, importer: str, imported: str) -> None:
    path = tree.joinpath(*importer.split("."))
    module = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
    with module.open("a", encoding="utf-8") as source:
        source.write(f"\nimport {imported}\n")


def test_the_only_ignored_import_is_the_ui_launcher_s_startup_edge() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = config["tool"]["importlinter"]["contracts"]
    ignored = [edge for contract in contracts for edge in contract.get("ignore_imports", [])]
    assert ignored == ["etsy_listings.cli.ui -> etsy_listings.server.hosting"]


def test_exactly_the_forbidden_imports_break_a_contract(tmp_path: Path) -> None:
    shutil.copyfile(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    shutil.copytree(ROOT / "src" / "etsy_listings", tmp_path / "etsy_listings")
    for leak in LEAKS:
        for importer, imported in pairwise(leak.split(" -> ")):
            _add_import(tmp_path, importer, imported)

    result = subprocess.run(
        [shutil.which("lint-imports", path=str(Path(sys.executable).parent)), "--no-cache"],
        cwd=tmp_path,
        # Wide enough that no reported import is wrapped.
        env={**os.environ, "PYTHONPATH": str(tmp_path), "COLUMNS": "300"},
        capture_output=True,
        # lint-imports writes UTF-8; Windows would decode it with the ANSI codepage.
        encoding="utf-8",
        check=False,
    )

    reported = re.findall(r"^- +(\S+ -> \S+) \(", result.stdout, re.MULTILINE)
    first_imports = {" -> ".join(leak.split(" -> ")[:2]) for leak in LEAKS}
    assert set(reported) == first_imports, result.stdout + result.stderr
