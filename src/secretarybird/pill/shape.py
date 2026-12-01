"""What the pill shows and how it moves, on an injected clock. No AppKit."""

from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from secretarybird.indicator import NoticeKind, State

if TYPE_CHECKING:
    from collections.abc import Callable

Size = tuple[float, float]  # points

SIZES: dict[State, Size] = {
    State.REST: (40.0, 8.0),
    State.STARTING: (73.0, 30.0),  # as Recording: only the dots turn to bars
    State.RECORDING: (73.0, 30.0),
    State.TRANSCRIBING: (73.0, 30.0),  # the bars collapse, the size stays
    State.COPIED: (104.0, 30.0),
    State.TROUBLE: (91.0, 30.0),
}
HOVER_SIZE: Size = (50.0, 30.0)  # resting pill under the pointer
SLOW_SIZE: Size = (98.0, 30.0)  # late Transcribing, with the ring
RESIZE_S = 0.100  # ease-out
RING_DELAY_S = 0.5  # after the release
FADE_S = 0.120  # ring fade-in
TROUBLE_HOLD_S = 0.5
COPIED_HOLD_S = 3.0  # at most
HOLDS: dict[State, float] = {State.TROUBLE: TROUBLE_HOLD_S, State.COPIED: COPIED_HOLD_S}


@dataclass(frozen=True)
class Display:
    reduce_motion: bool = False  # sizes change at once
    reduce_transparency: bool = False  # an opaque fill and no blur
    increase_contrast: bool = False  # a stronger edge


def size_for(state: State, *, hover: bool, slow: bool = False) -> Size:
    """The pill's size; hover applies only at rest, `slow` only to Transcribing."""
    if state is State.TRANSCRIBING and slow:
        return SLOW_SIZE
    return HOVER_SIZE if hover and state is State.REST else SIZES[state]


def is_slow(since_release: float) -> bool:
    return since_release >= RING_DELAY_S


def ring_alpha(since_release: float, *, reduce_motion: bool) -> float:
    """The ring's opacity this long after the release."""
    # fade only once the grow to SLOW_SIZE ends, so the ring is never cut off
    start = RING_DELAY_S + (0.0 if reduce_motion else RESIZE_S)
    return min(max((since_release - start) / FADE_S, 0.0), 1.0)


LABELS: dict[State, str] = {  # VoiceOver labels
    State.REST: "Secretarybird, ready",
    State.STARTING: "Secretarybird, starting",
    State.RECORDING: "Secretarybird, recording",
    State.TRANSCRIBING: "Secretarybird, transcribing",
    State.COPIED: "Secretarybird, copied",
    State.TROUBLE: "Secretarybird, no text",
}
ANNOUNCEMENTS: dict[State, str] = {  # spoken on entry; a Trouble is spoken through its notice
    State.COPIED: "Copied, not pasted. Press Command V where you want the text.",
}
ANNOUNCED_NOTICES = frozenset({NoticeKind.TROUBLE, NoticeKind.NOTHING_HEARD, NoticeKind.GRANT})  # others are shown only


def ease_out(t: float) -> float:
    """Cubic ease-out on 0 to 1."""
    return 1 - math.pow(1 - min(max(t, 0.0), 1.0), 3)


class Motion:
    """The pill's size, animated over RESIZE_S (at once under Reduce Motion)."""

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
    """The state shown: the last asked for, except that Trouble and Copied give way to rest by themselves."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._asked = State.REST
        self._since = -math.inf

    def ask(self, state: State) -> None:
        if state is State.REST and self._asked is State.TROUBLE:  # rests by itself; a click may end Copied
            return
        self._asked, self._since = state, self._clock()

    def current(self) -> State:
        return State.REST if self._left() <= 0 else self._asked

    def since(self) -> float:
        return self._since

    def left(self) -> float:
        """Seconds until it gives way to rest by itself; infinite when it will not."""
        left = self._left()
        return left if left > 0 else math.inf

    def _left(self) -> float:
        hold = HOLDS.get(self._asked)
        return math.inf if hold is None else self._since + hold - self._clock()


BAR_COUNT = 10
LEVEL_ATTACK_S = 0.025  # rise time constant
LEVEL_RELEASE_S = 0.10  # fall
CALM_RELEASE_S = 0.30  # fall under Reduce Motion
SPREAD_S = 0.09  # end bars lag the centre, so an onset opens from the middle
BAR_EDGE = 0.55  # end bar height relative to the centre
BAR_CURVE = 1.6  # weight falls as |x| ** BAR_CURVE
VARIATION = (0.96, 0.90, 1.0, 0.92, 1.0, 0.93, 0.99, 0.91, 1.0, 0.90)  # fixed per bar
CALM_HEIGHT = 1 / 3  # Reduce Motion: still bars at this share of their weight
CALM_ALPHA, CALM_GAIN = 0.35, 1.4  # Reduce Motion: opacity at silence, and its gain


_OFFSETS = tuple(abs(i - (BAR_COUNT - 1) / 2) / ((BAR_COUNT - 1) / 2) for i in range(BAR_COUNT))  # 0 centre, 1 ends
WEIGHTS = tuple(1 - (1 - BAR_EDGE) * math.pow(x, BAR_CURVE) for x in _OFFSETS)
DELAYS = tuple(SPREAD_S * x for x in _OFFSETS)


class Bars:
    """The bars' heights (0 to 1) and opacity, following the voice level through an attack/release follower."""

    # one exponential segment per frame, so the level at any recent time is exact at any frame rate

    def __init__(self, clock: Callable[[], float], reduce_motion: Callable[[], bool] = lambda: False) -> None:
        self._clock = clock
        self._reduce_motion = reduce_motion
        self._lock = threading.Lock()  # `feed` and `reset` run on other threads than `step`
        self.alpha = 1.0  # opacity at the last step
        self.reset()

    def reset(self) -> None:
        """Start from silence. Any thread."""
        with self._lock:
            self._peak: float | None = None
            self._target = 0.0
            # (start, value at start, target, tau)
            self._segments: deque[tuple[float, float, float, float]] = deque(
                [(self._clock(), 0.0, 0.0, LEVEL_RELEASE_S)]
            )

    def feed(self, level: float) -> None:
        """A voice level, 0 to 1. Any thread."""
        level = min(max(level, 0.0), 1.0)
        with self._lock:
            self._peak = level if self._peak is None else max(self._peak, level)

    def _at(self, t: float) -> float:
        """The follower's value at time t, no earlier than SPREAD_S before the last step."""
        for start, value, target, tau in reversed(self._segments):
            if start <= t:
                return target + (value - target) * math.exp(-(t - start) / tau)
        return self._segments[0][1]

    def step(self) -> list[float]:
        """Advance to now and return each bar's height; sets `alpha`."""
        release = CALM_RELEASE_S if (calm := self._reduce_motion()) else LEVEL_RELEASE_S
        with self._lock:
            now = self._clock()
            if self._peak is not None:  # else the last target stays
                self._target, self._peak = self._peak, None
            start, value, *_ = self._segments[-1]  # the frame just ended follows its own levels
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
