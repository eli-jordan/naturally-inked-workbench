"""A lock file that the server and the CLI beside it both honour, which ``locks`` can't do."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from etsy_listings.core.workspace.locks import keyed_lock

POLL_SECONDS = 0.05

_HELD: dict[str, int] = {}
"""How deep this process is in each lock; read and changed only under its ``keyed_lock``."""


class LockBusyError(TimeoutError):
    """Someone else had the lock for as long as the caller would wait."""


@contextmanager
def process_lock(path: Path, *, wait: float) -> Iterator[None]:
    """Holds ``path`` against every thread and process, re-entrant in its own thread. The
    system lets go of it when the process ends, however it ends."""
    key = os.path.normcase(str(path.resolve()))
    threads = keyed_lock(f"{key}|process")
    give_up = time.monotonic() + wait
    if not threads.acquire(timeout=wait):
        raise LockBusyError(path)
    try:
        if _HELD.get(key):
            yield
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab") as file:
            while not _try_lock(file.fileno()):
                if time.monotonic() >= give_up:
                    raise LockBusyError(path)
                time.sleep(POLL_SECONDS)
            _HELD[key] = 1
            try:
                yield
            finally:
                del _HELD[key]
                _unlock(file.fileno())
    finally:
        threads.release()


if sys.platform == "win32":
    import msvcrt

    _FAR = 1 << 30
    """Windows locks a range of bytes against reading too. One past the file's end stops nobody
    who only copies the file."""

    def _try_lock(fd: int) -> bool:
        os.lseek(fd, _FAR, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(fd: int) -> None:
        os.lseek(fd, _FAR, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)
