"""Treat Ctrl-C, SIGTERM and SIGHUP as one stop, and provide a watchdog for calls that could hang."""

from __future__ import annotations

import contextvars
import signal
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from types import FrameType


@contextmanager
def watchdog(limit_s: float, on_hang: Callable[[], None]) -> Generator[None]:
    """Run `on_hang` on a timer thread if the block has not finished within `limit_s`."""
    # Run `on_hang` in a copy of this context so that its log lines name the dictation.
    timer = threading.Timer(limit_s, contextvars.copy_context().run, args=(on_hang,))
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


class _PerThread(threading.local):
    shielded = False
    raised = False


class Interrupts:
    """Stop the program on the first signal and kill it on the second.

    After `hand_off`, the worker thread raises at its next `check` instead of the main thread raising at once.
    """

    SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

    def __init__(self, wake: Callable[[], None] = lambda: None) -> None:
        self.installed = False
        self.on_main = True  # A signal raises on the main thread until `hand_off`.
        self.stopping = threading.Event()
        self.wake = wake  # Ends the worker's wait for a key.
        self._here = _PerThread()

    def install(self) -> None:
        for number in self.SIGNALS:
            signal.signal(number, self.handle)
        self.installed = True

    def hand_off(self) -> None:
        """Record that the work now runs on a worker thread, so a signal only asks it to stop."""
        self.on_main = False

    def handle(self, _number: int, _frame: FrameType | None) -> None:
        self.stop()
        if self.on_main:
            self.check()

    def stop(self) -> None:
        """Stop as a signal would, but without raising.

        The app's Quit uses this. Call it on the main thread only.
        """
        if self.installed:
            # Restore the default handlers so that a second signal ends the process even when it is stuck in C.
            for number in self.SIGNALS:
                signal.signal(number, signal.SIG_DFL)
        self.stopping.set()
        self.wake()

    def check(self) -> None:
        """Raise KeyboardInterrupt once per thread after a stop, unless shielded."""
        here = self._here
        if self.stopping.is_set() and not here.shielded and not here.raised:
            here.raised = True
            raise KeyboardInterrupt

    def sleep(self, seconds: float) -> None:
        self.stopping.wait(seconds)

    @contextmanager
    def shield(self) -> Generator[None]:
        here = self._here
        outer, here.shielded = here.shielded, True
        try:
            yield
        finally:
            here.shielded = outer
            if not outer:
                self.check()  # Raise a stop that arrived during the shield, now that the step is done.
