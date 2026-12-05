"""Run timers on the main run loop in every common mode, so they fire while a menu is open or a window is dragged."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import AppKit

if TYPE_CHECKING:
    from collections.abc import Callable


class Timer:
    """Wrap an `NSTimer`. Create, fire and cancel it on the main thread."""

    def __init__(self, interval_s: float, fire: Callable[[], None], *, repeats: bool) -> None:
        def block(_timer: Any) -> None:
            if not repeats:
                self._timer = None
            fire()

        self._timer: Any = AppKit.NSTimer.timerWithTimeInterval_repeats_block_(max(interval_s, 0.0), repeats, block)
        AppKit.NSRunLoop.mainRunLoop().addTimer_forMode_(self._timer, AppKit.NSRunLoopCommonModes)

    @property
    def active(self) -> bool:
        return self._timer is not None

    def cancel(self) -> None:
        if self._timer is not None:
            self._timer.invalidate()
            self._timer = None


def after(delay_s: float, work: Callable[[], None]) -> Timer:
    return Timer(delay_s, work, repeats=False)


def repeat(interval_s: float, tick: Callable[[], bool]) -> Timer:
    """Call `tick` every `interval_s` until it returns True."""
    timer: Timer | None = None

    def fire() -> None:
        if tick() and timer is not None:
            timer.cancel()

    timer = Timer(interval_s, fire, repeats=True)
    return timer
