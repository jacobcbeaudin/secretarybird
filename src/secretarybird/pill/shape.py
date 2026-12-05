"""Decide what the pill shows and how it moves, using an injected clock and no AppKit."""

from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from secretarybird.indicator import NoticeKind, State

if TYPE_CHECKING:
    from collections.abc import Callable

Size = tuple[float, float]  # Width and height in points.

SIZES: dict[State, Size] = {
    State.REST: (40.0, 8.0),
    State.STARTING: (73.0, 30.0),  # Same as Recording. Only the dots turn into bars.
    State.RECORDING: (73.0, 30.0),
    State.TRANSCRIBING: (73.0, 30.0),  # The bars collapse but the size stays.
    State.COPIED: (104.0, 30.0),
    State.TROUBLE: (91.0, 30.0),
}
HOVER_SIZE: Size = (50.0, 30.0)  # The resting pill under the pointer.
SLOW_SIZE: Size = (98.0, 30.0)  # Transcribing that runs late, with the ring.
RESIZE_S = 0.100  # Resizes use an ease-out curve.
RING_DELAY_S = 0.5  # Measured from the release.
FADE_S = 0.120  # The ring fades in over this time.
TROUBLE_HOLD_S = 0.5
COPIED_HOLD_S = 3.0  # This is the longest Copied is held.
HOLDS: dict[State, float] = {State.TROUBLE: TROUBLE_HOLD_S, State.COPIED: COPIED_HOLD_S}


@dataclass(frozen=True)
class Display:
    reduce_motion: bool = False  # Sizes change at once.
    reduce_transparency: bool = False  # Use an opaque fill and no blur.
    increase_contrast: bool = False  # Use a stronger edge.


def size_for(state: State, *, hover: bool, slow: bool = False) -> Size:
    """Return the pill's size. Hover applies only at rest, and `slow` only to Transcribing."""
    if state is State.TRANSCRIBING and slow:
        return SLOW_SIZE
    return HOVER_SIZE if hover and state is State.REST else SIZES[state]


def is_slow(since_release: float) -> bool:
    return since_release >= RING_DELAY_S


def ring_alpha(since_release: float, *, reduce_motion: bool) -> float:
    """Return the ring's opacity this long after the release."""
    # Fade in only once the pill has grown to SLOW_SIZE, so the ring is never cut off.
    start = RING_DELAY_S + (0.0 if reduce_motion else RESIZE_S)
    return min(max((since_release - start) / FADE_S, 0.0), 1.0)


LABELS: dict[State, str] = {  # VoiceOver labels.
    State.REST: "Secretarybird, ready",
    State.STARTING: "Secretarybird, starting",
    State.RECORDING: "Secretarybird, recording",
    State.TRANSCRIBING: "Secretarybird, transcribing",
    State.COPIED: "Secretarybird, copied",
    State.TROUBLE: "Secretarybird, no text",
}
# VoiceOver speaks these on entering the state. Trouble is spoken through its notice instead.
ANNOUNCEMENTS: dict[State, str] = {
    State.COPIED: "Copied, not pasted. Press Command V where you want the text.",
}
# Notices of other kinds are shown but not announced.
ANNOUNCED_NOTICES = frozenset({NoticeKind.TROUBLE, NoticeKind.NOTHING_HEARD, NoticeKind.GRANT})


def ease_out(t: float) -> float:
    """Apply a cubic ease-out to `t`, clamped to 0 to 1."""
    return 1 - math.pow(1 - min(max(t, 0.0), 1.0), 3)


class Motion:
    """Animate the pill's size over RESIZE_S, or change it at once under Reduce Motion."""

    def __init__(self, start: Size, clock: Callable[[], float], reduce_motion: Callable[[], bool]) -> None:
        self._clock = clock
        self._reduce_motion = reduce_motion
        self._from = self.target = start
        self._started = -math.inf

    def go(self, target: Size) -> None:
        self._from = self.size()
        self.target = target
        self._started = -math.inf if self._reduce_motion() else self._clock()

    def _progress(self) -> float:
        return ease_out((self._clock() - self._started) / RESIZE_S)

    def size(self) -> Size:
        p = self._progress()
        (w0, h0), (w1, h1) = self._from, self.target
        return (w0 + (w1 - w0) * p, h0 + (h1 - h0) * p)

    @property
    def moving(self) -> bool:
        return self._progress() < 1


class Shown:
    """Track the state shown, which is the last one asked for.

    Trouble and Copied return to rest by themselves after their hold time.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._asked = State.REST
        self._since = -math.inf

    def ask(self, state: State) -> None:
        # Trouble returns to rest by itself, so a REST request is ignored. A click may still end Copied early.
        if state is State.REST and self._asked is State.TROUBLE:
            return
        self._asked, self._since = state, self._clock()

    def current(self) -> State:
        return State.REST if self._left() <= 0 else self._asked

    def since(self) -> float:
        return self._since

    def left(self) -> float:
        """Return the seconds until the state returns to rest by itself, or infinity when it will not."""
        left = self._left()
        return left if left > 0 else math.inf

    def _left(self) -> float:
        hold = HOLDS.get(self._asked)
        return math.inf if hold is None else self._since + hold - self._clock()


BAR_COUNT = 10
LEVEL_ATTACK_S = 0.025  # Rise time constant.
LEVEL_RELEASE_S = 0.10  # Fall time constant.
CALM_RELEASE_S = 0.30  # Fall time constant under Reduce Motion.
SPREAD_S = 0.09  # End bars lag the centre, so an onset opens from the middle.
BAR_EDGE = 0.55  # End bar height relative to the centre.
BAR_CURVE = 1.6  # Weight falls as |x| ** BAR_CURVE.
VARIATION = (0.96, 0.90, 1.0, 0.92, 1.0, 0.93, 0.99, 0.91, 1.0, 0.90)  # A fixed variation per bar.
CALM_HEIGHT = 1 / 3  # Under Reduce Motion the bars stay still at this share of their weight.
CALM_ALPHA, CALM_GAIN = 0.35, 1.4  # Under Reduce Motion, the opacity at silence and its gain.


# Each bar's distance from the centre, from 0 at the centre to 1 at the ends.
_OFFSETS = tuple(abs(i - (BAR_COUNT - 1) / 2) / ((BAR_COUNT - 1) / 2) for i in range(BAR_COUNT))
WEIGHTS = tuple(1 - (1 - BAR_EDGE) * math.pow(x, BAR_CURVE) for x in _OFFSETS)
DELAYS = tuple(SPREAD_S * x for x in _OFFSETS)


class Bars:
    """Compute the bars' heights (0 to 1) and opacity by following the voice level with an attack/release follower."""

    # Keep one exponential segment per frame, so the level at any recent time is exact at any frame rate.

    def __init__(self, clock: Callable[[], float], reduce_motion: Callable[[], bool] = lambda: False) -> None:
        self._clock = clock
        self._reduce_motion = reduce_motion
        self._lock = threading.Lock()  # `feed` and `reset` run on different threads from `step`.
        self.alpha = 1.0  # Opacity at the last step.
        self.reset()

    def reset(self) -> None:
        """Start again from silence. Any thread may call this."""
        with self._lock:
            self._peak: float | None = None
            self._target = 0.0
            # Each segment is (start, value at start, target, tau).
            self._segments: deque[tuple[float, float, float, float]] = deque(
                [(self._clock(), 0.0, 0.0, LEVEL_RELEASE_S)]
            )

    def feed(self, level: float) -> None:
        """Take a voice level from 0 to 1. Any thread may call this."""
        level = min(max(level, 0.0), 1.0)
        with self._lock:
            self._peak = level if self._peak is None else max(self._peak, level)

    def _at(self, t: float) -> float:
        """Return the follower's value at time t, which must be no earlier than SPREAD_S before the last step."""
        for start, value, target, tau in reversed(self._segments):
            if start <= t:
                return target + (value - target) * math.exp(-(t - start) / tau)
        return self._segments[0][1]

    def step(self) -> list[float]:
        """Advance to now, set `alpha` and return each bar's height."""
        release = CALM_RELEASE_S if (calm := self._reduce_motion()) else LEVEL_RELEASE_S
        with self._lock:
            now = self._clock()
            if self._peak is not None:  # Otherwise the last target stays.
                self._target, self._peak = self._peak, None
            start, value, *_ = self._segments[-1]  # The frame that just ended follows its own levels.
            self._segments[-1] = (start, value, self._target, LEVEL_ATTACK_S if self._target > value else release)
            value = self._at(now)
            if now > start:
                self._segments.append((now, value, *self._segments[-1][2:]))
            while len(self._segments) > 1 and self._segments[1][0] <= now - SPREAD_S:
                self._segments.popleft()
            if calm:
                self.alpha = CALM_ALPHA + (1 - CALM_ALPHA) * min(value * CALM_GAIN, 1.0)
                return [CALM_HEIGHT * w for w in WEIGHTS]
            self.alpha = 1.0
            return [self._at(now - d) * w * v for d, w, v in zip(DELAYS, WEIGHTS, VARIATION, strict=True)]
