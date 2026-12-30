"""The lock the server and the CLI beside it share."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from etsy_listings.core.workspace.process_lock import LockBusyError, process_lock

HOLDER = """
import sys
from pathlib import Path
from etsy_listings.core.workspace.process_lock import process_lock
with process_lock(Path(sys.argv[1]), wait=5):
    print("held", flush=True)
    sys.stdin.readline()
"""


def test_another_process_is_kept_out_until_the_holder_ends(tmp_path: Path) -> None:
    path = tmp_path / ".auth" / "pinterest.lock"
    with subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as holder:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(LockBusyError), process_lock(path, wait=0.1):
            pass
        assert path.read_bytes() == b""  # a backup can still copy it
        holder.kill()

    with process_lock(path, wait=5):
        pass


def test_its_holder_may_take_it_again(tmp_path: Path) -> None:
    path = tmp_path / "one.lock"

    with process_lock(path, wait=0), process_lock(path, wait=0):
        pass
    with process_lock(path, wait=0):
        pass
