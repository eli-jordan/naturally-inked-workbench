"""``ai/process.py`` against real operating-system processes (T13).

These launch genuine `sys.executable` child *and grandchild* processes (never
`codex`/`claude` -- no provider CLI, no cost, no network) and assert they are
actually dead afterwards, by checking OS-visible liveness. Exited launchers
and reader shutdown have separate real-process regressions; the public I/O
contract also uses local Python children instead of provider binaries.
"""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from etsy_listings.core.ai import process
from etsy_listings.core.ai.models import AiLimits, Deadline, RunBudget
from etsy_listings.core.ai.process import ProcessResult

from tests.support.ai_runs import wait_for
from tests.support.gates import workers


@pytest.fixture(autouse=True)
def fast_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process, "POLL_INTERVAL", 0.02)


_GRANDCHILD_SCRIPT = (
    "import sys, time\n"
    "marker = sys.argv[1]\n"
    "while True:\n"
    "    with open(marker, 'a') as f:\n"
    "        f.write('x')\n"
    "    time.sleep(0.05)\n"
)

_CHILD_SCRIPT = (
    "import subprocess, sys, time\n"
    "grandchild_script, grandchild_marker, child_marker = sys.argv[1:4]\n"
    "subprocess.Popen([sys.executable, '-c', grandchild_script, grandchild_marker])\n"
    "while True:\n"
    "    with open(child_marker, 'a') as f:\n"
    "        f.write('x')\n"
    "    time.sleep(0.05)\n"
)
"""Two genuine (never-terminating, so a graceful exit can never race the
kill) `sys.executable` scripts -- never `codex`/`claude`, no provider CLI, no
cost. The child spawns the grandchild as an ordinary subprocess (no
`start_new_session` of its own), so it inherits whatever process group/tree
`run_managed` placed the child into -- exactly the shape a coding-agent CLI
spawning its own helper process takes, and exactly what a plain
`proc.kill()` (the direct child only) would leave running."""


@dataclass(frozen=True)
class _Tree:
    """The child and its grandchild, each heard from through the file it keeps writing."""

    folder: Path

    @property
    def markers(self) -> list[Path]:
        return [self.folder / "grandchild_alive.txt", self.folder / "child_alive.txt"]

    @property
    def up(self) -> bool:
        return all(m.is_file() and m.stat().st_size > 0 for m in self.markers)

    def run(self, deadline: Deadline, cancel_event: threading.Event | None = None) -> ProcessResult:
        return process.run_managed(
            [sys.executable, "-c", _CHILD_SCRIPT, _GRANDCHILD_SCRIPT, *map(str, self.markers)],
            cwd=self.folder,
            input_text="",
            deadline=deadline,
            cancel_event=cancel_event,
        )

    def assert_killed(self) -> None:
        """Both scripts write every 0.05s until killed, so a marker that exists proves its
        process was alive, and one that stopped growing that it no longer is."""
        assert self.up, "the process tree never started writing"
        before = [marker.stat().st_size for marker in self.markers]
        time.sleep(0.5)
        assert [marker.stat().st_size for marker in self.markers] == before, "still alive"


def test_a_spent_step_budget_kills_a_real_process_and_its_grandchild(tmp_path: Path) -> None:
    """ADR-0057: the step deadline a `RunBudget` hands a provider is what
    ``run_managed`` races. Its clock jumps a whole step once the tree is up:
    a fixed 1.5 s deadline raced the tree's own start under a loaded full-suite
    run, and killed it before the grandchild existed."""
    tree = _Tree(tmp_path)
    safety_at = time.monotonic() + 30.0

    def clock() -> float:
        return time.monotonic() + (60.0 if tree.up or time.monotonic() > safety_at else 0.0)

    budget = RunBudget.starting_now(AiLimits(step_minutes=1, run_minutes=5), clock=clock)

    result = tree.run(budget.step())

    assert result.timed_out is True
    assert not budget.deadline.expired  # the step ran out, not the run
    tree.assert_killed()


def test_a_cancel_kills_a_real_process_and_its_grandchild(tmp_path: Path) -> None:
    tree = _Tree(tmp_path)
    cancel_event = threading.Event()

    def cancel_once_up() -> None:
        try:
            wait_for(lambda: tree.up, timeout=30.0)
        finally:
            cancel_event.set()  # never leave run_managed waiting on its deadline

    with workers() as start:
        canceller = start("canceller", cancel_once_up)
        result = tree.run(Deadline.starting_now(seconds=60), cancel_event)
        canceller.result()  # the tree was up before the cancel

    assert result.cancelled is True
    tree.assert_killed()


def test_run_managed_speaks_utf8_to_a_real_process_whatever_the_locale(tmp_path: Path) -> None:
    # The proposal prompt carries Etsy listing titles verbatim (the market
    # block), and those hold characters a Windows ANSI code page cannot
    # encode. The CLIs read and write UTF-8; the locale's code page is
    # neither here nor there.
    text = "Retro tee ✓ 日本語 — café 🏔️"
    echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"

    result = process.run_managed(
        [sys.executable, "-c", echo],
        cwd=tmp_path,
        input_text=text,
        deadline=Deadline.starting_now(seconds=30),
    )

    assert result.returncode == 0
    assert result.stdout == text
