"""Test timers by running the run loop in the event-tracking mode, so no menu or window is needed."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any

import AppKit
import Foundation
import pytest

from secretarybird.macos import runloop, timers
from tests import support

if TYPE_CHECKING:
    from collections.abc import Callable

DEFAULT_MODE_TIMER = re.compile(r"scheduledTimerWithTimeInterval")
TIMER_MADE = re.compile(r"timerWithTimeInterval")
MAKERS = support.existing({"macos.timers"})
WAIT_S = 2.0  # Earlier UI tests can leave the run loop busy for a while.


@pytest.fixture(autouse=True)
def app() -> None:
    """Create the shared application and add the event-tracking mode to the main run loop's common modes."""
    AppKit.NSApplication.sharedApplication()
    # In the running app AppKit adds the mode. Without a window server (as in CI) it may not, so add it here.
    Foundation.CFRunLoopAddCommonMode(Foundation.CFRunLoopGetMain(), AppKit.NSEventTrackingRunLoopMode)


def run_in(mode: Any, seconds: float) -> None:
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        AppKit.NSRunLoop.mainRunLoop().runMode_beforeDate_(mode, AppKit.NSDate.dateWithTimeIntervalSinceNow_(left))


def tracking(seconds: float) -> None:
    run_in(AppKit.NSEventTrackingRunLoopMode, seconds)


def test_a_timer_from_here_fires_while_a_menu_tracks_and_a_default_mode_timer_does_not() -> None:
    fired: list[str] = []
    ours = timers.after(0.02, lambda: fired.append("ours"))
    default = AppKit.NSTimer.timerWithTimeInterval_repeats_block_(0.02, False, lambda _t: fired.append("default"))
    AppKit.NSRunLoop.mainRunLoop().addTimer_forMode_(default, AppKit.NSDefaultRunLoopMode)  # As scheduledTimer does.
    try:
        assert support.wait_until(lambda: fired, WAIT_S, run=tracking)
        tracking(0.05)  # The default-mode timer has been due for as long as ours.
        assert fired == ["ours"]
        assert not ours.active  # A one-shot timer is done once it has fired.
    finally:
        default.invalidate()


def test_repeat_ticks_until_the_tick_says_stop() -> None:
    ticks: list[int] = []

    def tick() -> bool:
        ticks.append(1)
        return len(ticks) == 3

    timer = timers.repeat(0.01, tick)
    assert support.wait_until(lambda: not timer.active, WAIT_S, run=tracking)
    tracking(0.05)  # No tick arrives after it stopped.
    assert len(ticks) == 3


def test_a_cancelled_timer_never_fires_and_cancel_twice_is_harmless() -> None:
    fired: list[int] = []
    once = timers.after(0.01, lambda: fired.append(1))
    every = timers.repeat(0.01, lambda: bool(fired.append(2)))
    once.cancel()
    every.cancel()
    every.cancel()
    run_in(AppKit.NSDefaultRunLoopMode, 0.08)
    assert fired == []


def test_a_delay_of_zero_or_less_fires_at_the_next_turn() -> None:
    fired: list[int] = []
    timers.after(-1.0, lambda: fired.append(1))
    assert support.wait_until(lambda: fired, WAIT_S, run=tracking)
    assert fired == [1]


def test_no_module_makes_a_default_mode_timer() -> None:
    found = [
        f"{name}:{n}"
        for name, source in support.sources().items()
        for n, line in enumerate(source.splitlines(), 1)
        if DEFAULT_MODE_TIMER.search(line)
    ]
    assert found == []


def test_only_the_common_mode_helpers_make_a_timer_of_their_own() -> None:
    found = [name for name, source in support.sources().items() if name not in MAKERS and TIMER_MADE.search(source)]
    assert found == []


def test_an_error_out_of_a_timer_ends_only_its_slice_and_is_reported_once_per_type(
    said: Callable[[], list[str]],
) -> None:
    fired: list[int] = []

    def fails() -> None:
        fired.append(1)
        raise ValueError

    for _ in range(3):
        timers.after(0.0, fails)
    timers.after(0.05, lambda: fired.append(2))
    end = time.monotonic() + WAIT_S
    runloop.run_main_loop(lambda: len(fired) == 4 or time.monotonic() >= end)
    assert fired == [1, 1, 1, 2]
    assert said() == ["an error in a window (main_loop: ValueError); it goes on"]
