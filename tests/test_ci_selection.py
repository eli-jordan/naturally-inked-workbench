"""The ordinary CI gate must never select real-service tests."""

import shlex
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from etsy_listings.core.backup.binary import RESTIC_VERSION
from etsy_listings.core.layers.runtime import NODE_VERSION

ROOT = Path(__file__).resolve().parents[1]
JOBS: dict[str, dict[str, Any]] = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())[
    "jobs"
]
POE = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["poe"]["tasks"]


def _runs(job: str) -> list[str]:
    """The command of each of a job's steps, empty where it uses an action."""
    return [step.get("run", "") for step in JOBS[job]["steps"]]


def _poe_command(task: str) -> str:
    """The command line a poe task in pyproject.toml runs (S09)."""
    definition = POE[task]
    return definition if isinstance(definition, str) else definition["cmd"]


def _ci_poe_command(job: str, prefix: str) -> str:
    """The command behind the poe task a CI job runs, where its name starts with prefix.

    CI calls poe tasks rather than listing commands (S10), so a selection is
    read from the task the workflow names.
    """
    task = next(run.split()[3] for run in _runs(job) if run.startswith(f"uv run poe {prefix}"))
    return _poe_command(task)


def _collected(tmp_path: Path, *selection: str) -> set[str]:
    """The tests pytest selects, as their ids."""
    cache = f"cache_dir={tmp_path / 'cache'}"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", *selection, "-o", cache],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return {line.replace("\\", "/") for line in result.stdout.splitlines() if "::" in line}


def test_python_ci_collects_only_hermetic_layers(tmp_path: Path) -> None:
    args = shlex.split(_ci_poe_command("python", "test"))
    selected = _collected(tmp_path, "-m", args[args.index("-m") + 1])
    folders = {"/".join(test.split("/")[:3]) for test in selected}
    assert {f"tests/{owner}/behaviour" for owner in ("core", "server", "cli")} <= folders
    assert not [found for found in folders if found.startswith(("tests/e2e/", "tests/browser/"))]


def test_both_python_legs_select_the_same_tests_and_only_ubuntu_measures_coverage() -> None:
    # Windows runs `test-ci` without coverage, for speed; it must not also
    # drift onto a different selection.
    legs = {
        step["if"]: shlex.split(_poe_command(step["run"].split()[3]))
        for step in JOBS["python"]["steps"]
        if step.get("run", "").startswith("uv run poe test")
    }
    linux, windows = legs["runner.os == 'Linux'"], legs["runner.os == 'Windows'"]
    assert "--cov" in linux
    assert [arg for arg in linux if not arg.startswith("--cov")] == windows


def test_the_windows_shards_together_run_the_whole_selection() -> None:
    # `--shard i/N` runs one Nth; a matrix missing a shard, or a count that
    # disagrees with it, would silently skip tests.
    job = JOBS["python"]
    run = next(
        step["run"]
        for step in job["steps"]
        if step.get("if") == "runner.os == 'Windows'" and "poe test" in step.get("run", "")
    )
    count = int(run.split("--shard ")[1].split("/")[1])
    shards = sorted(
        leg["shard"]
        for leg in job["strategy"]["matrix"]["include"]
        if leg["os"] == "windows-latest"
    )
    assert shards == list(range(1, count + 1))
    # The ruleset's required check keeps its name through the gate job.
    assert JOBS["windows"]["name"] == "python (windows-latest)"
    assert JOBS["windows"]["needs"] == ["python"]


def _npm_scripts(command: str) -> list[str]:
    words = shlex.split(command.replace("&&", " && ").replace("(", " ").replace(")", " "))
    return [
        words[i + 2] for i, word in enumerate(words[:-2]) if word == "npm" and words[i + 1] == "run"
    ]


def test_frontend_gate_runs_the_same_npm_scripts_in_ci_and_poe_check() -> None:
    # The frontend CI job runs npm directly (it has no Python), so its scripts
    # are compared with those `poe check` runs, where `format` writes and CI's
    # `format:check` only reports.
    ci = [script for run in _runs("frontend") for script in _npm_scripts(run)]
    gate = shlex.split(_poe_command("frontend"))
    check = gate[gate.index("scripts/frontend_gate.py") + 1 :]
    assert ci == ["format:check" if script == "format" else script for script in check]
    assert {"check:api", "test:coverage", "test:design"} <= set(ci)


def test_the_chrome_extension_gate_runs_the_same_scripts_in_ci_and_poe_check() -> None:
    # G5 (customizable-designs plan): the extension's typecheck, lint and tests.
    job = JOBS["extension"]
    ci = [script for run in _runs("extension") for script in _npm_scripts(run)]
    gate = shlex.split(_poe_command("extension"))
    assert gate[gate.index("--package") + 1] == "extension"
    assert ci == gate[gate.index("--package") + 2 :] == ["typecheck", "lint", "test"]
    assert job["defaults"]["run"]["working-directory"] == "src/browser-extension/chrome"
    assert "extension" in POE["check"]


# The style snapshot records computed styles and asserts nothing; it runs when
# asked for by marker.
STYLE_SNAPSHOT = "test_capture_style_snapshot_every_screen"


def _names(ids: set[str]) -> set[str]:
    return {node.rsplit("::", 1)[-1] for node in ids}


def test_required_browser_selection_excludes_only_the_opt_in_tests(tmp_path: Path) -> None:
    args = shlex.split(_ci_poe_command("browser", "test"))
    required = _collected(tmp_path, *args[args.index("-m") :], "tests/browser")
    # `poe check` runs the default selection, which must agree.
    check = shlex.split(_poe_command("test"))
    assert "-m" not in check
    default = _collected(tmp_path, "tests/browser")
    everything = _collected(tmp_path, "-m", "browser or capture or speed", "tests/browser")
    captured = _collected(tmp_path, "-m", "capture", "tests/browser")
    timed = _collected(tmp_path, "-m", "speed", "tests/browser")
    assert required == default
    assert "test_the_page_wears_the_design_system" in _names(required)
    assert _names(captured) == {STYLE_SNAPSHOT}
    assert timed
    assert {node.split("::")[0] for node in timed} == {"tests/browser/test_speed.py"}
    assert everything - required == captured | timed


def test_lint_runs_once_in_the_quality_job_and_the_test_matrix_only_tests() -> None:
    # S02/S04/S05/S10: complexity and whole-program checks run once alongside lint on ubuntu,
    # through the same poe task a developer can run; the two-OS matrix exists
    # for the render goldens and runs tests alone.
    quality = _runs("quality")
    assert "uv run poe lint" in quality
    lint = [_poe_command(name) for name in POE["lint"]]
    assert lint == [
        "ruff format --check .",
        "ruff check .",
        "mypy src",
        "lint-imports",
        "complexipy --failed --plain",
        "vulture src/etsy_listings --min-confidence 90",
        "node src/ui/node_modules/jscpd/bin/jscpd "
        "src/etsy_listings src/ui/src --config .jscpd.json",
    ]
    assert "lint" in POE["check"]
    assert "npm ci" in quality
    node = next(
        step
        for step in JOBS["quality"]["steps"]
        if step.get("uses", "").startswith("actions/setup-node@")
    )
    assert node["with"]["cache-dependency-path"] == "src/ui/package-lock.json"
    assert not [
        run for run in _runs("python") if any(tool in run for tool in ("ruff", "mypy", "lint"))
    ]


def _cache(job: str, named: str) -> dict[str, str]:
    """The ``with`` of the job's cache step whose name mentions ``named``."""
    return next(
        step["with"]
        for step in JOBS[job]["steps"]
        if named in step.get("name", "") and step.get("uses", "").startswith("actions/cache")
    )


@pytest.mark.parametrize("job", ["python", "browser"])
@pytest.mark.parametrize(
    ("script", "variable"),
    [
        ("scripts/install_restic.py", "ETSY_LISTINGS_RESTIC_BINARY="),
        ("scripts/install_layer_renderer.py", "ETSY_LISTINGS_LAYER_RENDERER_HOME="),
    ],
)
def test_every_python_leg_installs_the_pinned_tools_before_its_tests(
    job: str, script: str, variable: str
) -> None:
    """Tests marked ``restic`` need the binary (workspace-backup plan, P3), the browser layer's
    Backup set-up among them. Those marked ``layers_node`` (the goldens, and the parity test in
    the browser layer) need the pinned Node and the renderer packages (P6). The app's own
    installers fetch them, so the digests stay in one place."""
    runs = _runs(job)
    install = next(i for i, run in enumerate(runs) if script in run)
    assert "if" not in JOBS[job]["steps"][install]
    assert variable in runs[install]
    assert "$GITHUB_ENV" in runs[install]
    tests = [i for i, run in enumerate(runs) if run.startswith("uv run poe test")]
    assert all(install < i for i in tests)


@pytest.mark.parametrize("job", ["python", "browser"])
def test_the_tools_caches_follow_their_pinned_versions(job: str) -> None:
    assert f"restic-{RESTIC_VERSION}-" in _cache(job, "restic")["key"]
    key = _cache(job, "layer renderer")["key"]
    assert f"node{NODE_VERSION}" in key
    assert "hashFiles('src/ui/renderer/package-lock.json')" in key
    assert "src/ui/dist-renderer" in _cache(job, "built calibrator frontend")["path"]


def test_a_missing_restic_fails_the_python_legs_rather_than_skipping() -> None:
    """``ETSY_LISTINGS_REQUIRE_EVERY_LAYER`` turns the ``restic_binary``
    fixture's skip into a failure, so a leg cannot pass without running them."""
    for step in JOBS["python"]["steps"]:
        if step.get("run", "").startswith("uv run poe test"):
            assert step.get("env", {}).get("ETSY_LISTINGS_REQUIRE_EVERY_LAYER") == "1"
