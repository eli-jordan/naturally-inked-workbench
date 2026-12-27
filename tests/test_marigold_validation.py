"""The native validation driver creates independent diagnostic artwork."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from tests.support.scripts import load_script

SCRIPTS = Path(__file__).parents[1] / "docs/features/marigold-20261001/scripts"


def test_diagnostic_artwork_covers_opaque_and_transparent_print(tmp_path: Path) -> None:
    design = tmp_path / "real.png"
    Image.new("RGBA", (7, 9), (20, 30, 40, 100)).save(design)
    cases = load_script(SCRIPTS / "validate_marigold.py").artwork_cases(design)
    assert set(cases) == {"white", "saturated", "fine", "transparent", "real"}
    assert np.all(cases["white"] == 255)
    assert tuple(cases["saturated"][200, 200]) == (255, 0, 255, 255)
    assert cases["fine"][..., 3].min() == 0
    assert cases["fine"][..., 3].max() == 255
    assert tuple(cases["transparent"][256, 256]) == (0, 255, 255, 220)
    assert tuple(cases["real"][0, 0]) == (20, 30, 40, 100)
    assert cases["real"].shape == (9, 7, 4)


def test_validation_refuses_output_inside_read_only_input(tmp_path: Path) -> None:
    source = tmp_path / "read-only-source"
    source.mkdir()
    output = source / "measurements"
    with pytest.raises(ValueError, match="source"):
        load_script(SCRIPTS / "validate_marigold.py").run(source, output)
    assert not output.exists()


@pytest.mark.parametrize(
    ("rows", "pid"),
    [
        (
            [
                *("Node,CommandLine,ProcessId", "", "HOST,{own},42", "", "HOST,{other},43"),
                *("HOST", "HOST,,99", ""),
            ],
            42,
        ),
        (
            ["Node,CommandLine,ParentProcessId,ProcessId", "HOST,{own},11,42", "HOST,{own},42,44"],
            44,
        ),
    ],
    ids=["despite blank wmic rows", "the backend child of its venv launcher"],
)
def test_watchdog_identifies_only_its_native_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[str], pid: int
) -> None:
    watchdog = load_script(SCRIPTS / "validate_marigold_watchdog.py")
    cache = tmp_path / "unique-cache"
    worker = "python -m marigold_worker --cache-root"
    commands = {"own": f'{worker} "{cache.resolve()}"', "other": f"{worker} other"}
    listing = "\n".join(rows).format(**commands)
    monkeypatch.setattr(watchdog.subprocess, "check_output", lambda *a, **kw: listing)
    assert watchdog.owned_pid(cache) == pid
