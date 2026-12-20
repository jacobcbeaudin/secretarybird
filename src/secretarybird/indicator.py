"""Define how the loop's state is shown. This module avoids AppKit because the loop imports it."""

from __future__ import annotations

import threading
import time
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from secretarybird.logs import log

if TYPE_CHECKING:
    from collections.abc import Callable


class State(StrEnum):
    REST = "rest"
    STARTING = "starting"  # The key is down but no frame has arrived yet.
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"  # The key is released. This covers saving, the model and the paste.
    COPIED = "copied"  # The text was copied but not pasted.
    TROUBLE = "trouble"


class NoticeKind(StrEnum):
    """List the kinds of card. The kind decides a card's cues and what VoiceOver says."""

    TROUBLE = "trouble"
    NOTHING_HEARD = "nothing_heard"
    DROPPED = "dropped"  # A key-down or request was refused.
    GRANT = "grant"  # A permission or privacy setting is in the way.
    COPIED = "copied"
    INFO = "info"  # This is not a problem, for example the recording limit or a quiet microphone.
    WAITING = "waiting"  # The microphone is waiting for paused media to go quiet. It goes when the microphone opens.


class Indicator(Protocol):
    """Show the tool's state. Every method is safe to call from any thread and returns at once."""

    def show(self, state: State) -> None: ...
    def level(self, value: float) -> None: ...  # The value runs from 0 to 1 while recording.
    def notice(self, title: str, detail: str, kind: NoticeKind = NoticeKind.TROUBLE) -> None: ...
    # Show the input that is recording now, or "" when unknown. This only changes the display.
    def microphone(self, name: str) -> None: ...


class NullIndicator:
    def show(self, state: State) -> None:
        pass

    def level(self, value: float) -> None:
        pass

    def notice(self, title: str, detail: str, kind: NoticeKind = NoticeKind.TROUBLE) -> None:
        pass

    def microphone(self, name: str) -> None:
        pass


class Guarded:
    """Wrap an indicator so that its first error is logged once and switches it off."""

    def __init__(self, inner: Indicator) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self._off = threading.Event()

    @property
    def off(self) -> bool:
        return self._off.is_set()

    def show(self, state: State) -> None:
        self._call(self._inner.show, state)

    def level(self, value: float) -> None:
        self._call(self._inner.level, value)

    def notice(self, title: str, detail: str, kind: NoticeKind = NoticeKind.TROUBLE) -> None:
        self._call(self._inner.notice, title, detail, kind)

    def microphone(self, name: str) -> None:
        self._call(self._inner.microphone, name)

    def _call(self, method: Callable[..., None], *args: object) -> None:
        if self._off.is_set():
            return
        try:
            method(*args)
        except Exception as error:
            with self._lock:  # Only the first failing thread logs.
                first = not self._off.is_set()
                self._off.set()
            if first:
                log.warning("pill.failed", error_type=type(error).__name__)


class Mark(StrEnum):
    """List the changes whose first draw is timed."""

    DOWN = "down"
    RELEASE = "release"


def _monotonic_ns() -> int:
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)  # The loop uses this clock.


class DrawSlot:
    """Record when the pill first drew each armed change, for the loop to take once.

    Any thread may call it.
    """

    def __init__(self, clock: Callable[[], int] = _monotonic_ns) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._armed: set[Mark] = set()
        self._drawn: dict[Mark, int] = {}

    def arm(self, mark: Mark) -> None:
        with self._lock:
            self._armed.add(mark)
            self._drawn.pop(mark, None)

    def drawn(self, mark: Mark) -> None:
        with self._lock:
            if mark in self._armed and mark not in self._drawn:
                self._drawn[mark] = self._clock()

    def take(self, mark: Mark) -> int | None:
        with self._lock:
            self._armed.discard(mark)
            return self._drawn.pop(mark, None)
