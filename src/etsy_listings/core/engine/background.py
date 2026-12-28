"""One listing's slow writes, sent from a thread of their own (ADR-0009)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context

from etsy_listings.core import telemetry


class InBackground[T]:
    """``work`` starts at once. It is given a question to ask before each write: whether
    the run has ended, so that it should send no more."""

    def __init__(self, name: str, work: Callable[[Callable[[], bool]], T]) -> None:
        self._ended = threading.Event()

        def run() -> T:
            with telemetry.span("stage", name):
                return work(self._ended.is_set)

        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=name)
        self._answer = pool.submit(copy_context().run, run)
        pool.shutdown(wait=False)

    def result(self) -> T:
        try:
            return self._answer.result()
        except BaseException:
            self.give_up()
            raise

    def give_up(self) -> None:
        """Returns once the write on its way has landed and been recorded."""
        self._ended.set()
        wait([self._answer])
