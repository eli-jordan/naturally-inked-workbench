"""The extension's build: stamped, swapped into the folder Chrome loaded, and never into a
home folder from CI (extension-updates.md; plan PR 15)."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_extension  # noqa: E402 -- scripts/ is not a package; the path is set above
import frontend_gate  # noqa: E402 -- as above

PUBLIC_MANIFEST = ROOT / "src" / "browser-extension" / "chrome" / "public" / "manifest.json"


@pytest.fixture
def out(tmp_path: Path) -> Path:
    """The install folder, holding the build Chrome has loaded."""
    folder = tmp_path / "chrome"
    folder.mkdir()
    (folder / "old.js").touch()
    return folder


def fake_vite(staging: Path) -> None:
    staging.mkdir()
    (staging / "service-worker.js").touch()
    (staging / "manifest.json").write_bytes(PUBLIC_MANIFEST.read_bytes())


def failing_vite(staging: Path) -> None:
    raise subprocess.CalledProcessError(2, ["npm", "run", "build"])


def test_a_build_is_stamped_and_replaces_the_loaded_one(out: Path) -> None:
    version = build_extension.build(out, vite=fake_vite)

    assert re.fullmatch(r"[0-9a-f]{7,}(-dirty)?-\d{14}", version)
    manifest = json.loads(PUBLIC_MANIFEST.read_bytes()) | {"version_name": version}
    assert json.loads((out / "manifest.json").read_bytes()) == manifest
    assert json.loads((out / "build.json").read_bytes()) == {"version": version}
    assert (out / "service-worker.js").exists()
    assert not (out / "old.js").exists()
    assert list(out.parent.iterdir()) == [out]


def test_a_failed_build_keeps_the_loaded_one_even_after_a_half_done_swap(out: Path) -> None:
    assert build_extension.install(out, env={}, vite=failing_vite) == 2
    assert (out / "old.js").exists()

    out.rename(out.with_name("chrome.old"))
    assert build_extension.install(out, env={}, vite=failing_vite) == 2
    assert (out / "old.js").exists()


def test_a_swap_that_fails_puts_the_loaded_extension_back(
    out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses a rename while something holds the folder open."""
    rename = Path.rename

    def refuse_staging(self: Path, target: Path) -> Path:
        if self.name.endswith(".building"):
            raise PermissionError("in use")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", refuse_staging)

    assert build_extension.install(out, env={}, vite=fake_vite) == 1
    assert (out / "old.js").exists()


def test_ci_never_installs_into_the_home_folder(tmp_path: Path) -> None:
    assert build_extension.install_target(None, {}) == build_extension.DEFAULT_OUT
    assert build_extension.install_target(tmp_path, {"CI": "true"}) == tmp_path
    assert build_extension.install(None, env={"CI": "true"}, vite=failing_vite) == 0


def test_only_the_spas_build_goes_on_to_build_the_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[object] = []
    monkeypatch.setattr(frontend_gate, "npm_command", lambda: ["npm"])
    monkeypatch.setattr(frontend_gate, "install_packages", lambda npm, cwd: 0)
    monkeypatch.setattr(frontend_gate, "run_scripts", lambda npm, *run: ran.append(run) or 0)
    monkeypatch.setattr(build_extension, "install", lambda: ran.append("extension") or 0)

    for argv in (["build"], ["lint"], ["--package", "extension", "lint", "test"]):
        assert frontend_gate.main(argv) == 0

    assert ran == [
        (frontend_gate.UI, ["build"]),
        "extension",
        (frontend_gate.UI, ["lint"]),
        (frontend_gate.EXTENSION, ["lint", "test"]),
    ]
