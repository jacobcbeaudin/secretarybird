"""What the pointer does to the pill, on an injected clock. No AppKit."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from secretarybird.indicator import State
from secretarybird.pill.shape import HOVER_SIZE

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

Point = tuple[float, float]
Rect = tuple[float, float, float, float]  # x, y, w, h in screen points from the main display's bottom left
Screen = tuple[Rect, Rect]  # frame, visible frame

POLL_S = 0.400  # pointer away from the pill
MOVED_POLL_S = 0.050  # just after it moves
OVER_POLL_S = 0.020  # over the pill or card: shorter than a quick click
FADE_FRAME_S = 1 / 60  # hint fading in
HOVER_DELAY_S = 0.150  # over the resting pill this long enters hover
HINT_FADE_S = 0.120
HOVER_SLOP_PT = 8.0  # around the drawn edge
REACH_FLOOR_PT = 8.0  # leave the bottom edge to reveal an auto-hidden Dock
REACH_W_PT = 80.0  # twice the resting pill, inside the 120-point rest window
REACH_UP_PT = HOVER_SIZE[1] + HOVER_SLOP_PT  # to the hovered pill's slop, so what starts hover keeps it
NOTICE_S = 6.0


def inside(point: Point, rect: Rect, slop: float = 0.0) -> bool:
    x, y, w, h = rect
    return x - slop <= point[0] <= x + w + slop and y - slop <= point[1] <= y + h + slop


def floored(rect: Rect, floor: float) -> Rect:
    x, y, w, h = rect
    return (x, y, w, h) if y >= floor else (x, floor, w, max(0.0, y + h - floor))


def reach(pill: Rect, floor: float = -math.inf) -> Rect:
    """The box about the pill's bottom centre that takes the pointer; the resting pill is too small to find."""
    x, y, w, _ = pill
    return floored((x + (w - REACH_W_PT) / 2, y - HOVER_SLOP_PT, REACH_W_PT, HOVER_SLOP_PT + REACH_UP_PT), floor)


def hit_area(pill: Rect, floor: float = -math.inf) -> Rect:
    x, y, w, h = pill
    s = HOVER_SLOP_PT
    return floored((x - s, y - s, w + 2 * s, h + 2 * s), floor)


def over_pill(point: Point, pill: Rect, floor: float = -math.inf) -> bool:
    return inside(point, hit_area(pill, floor)) or inside(point, reach(pill, floor))


def screen_at(point: Point, screens: Sequence[Screen]) -> Screen | None:
    """The screen whose frame holds `point`, or None."""
    x, y = point
    for screen in screens:
        fx, fy, fw, fh = screen[0]
        if fx <= x < fx + fw and fy <= y < fy + fh:
            return screen
    return None


def screen_of(rect: Rect, screens: Sequence[Screen]) -> Screen | None:
    """The screen holding most of `rect`, as macOS places a window, or None."""
    x, y, w, h = rect

    def overlap(screen: Screen) -> float:
        fx, fy, fw, fh = screen[0]
        return max(0.0, min(x + w, fx + fw) - max(x, fx)) * max(0.0, min(y + h, fy + fh) - max(y, fy))

    best = max(screens, key=overlap, default=None)
    return best if best is not None and overlap(best) > 0 else None


def flipped(bounds: Rect, main_height: float) -> Rect:
    """A window server rect (top left, y down) in AppKit coordinates (bottom left, y up)."""
    x, y, w, h = bounds
    return x, main_height - y - h, w, h


@dataclass(frozen=True)
class Decision:
    """What one reading of the pointer means."""

    hover: bool
    hint: float  # opacity, 0 to 1
    click_through: bool
    click: str | None  # "pill" or "card": a press and release over it
    wait: float  # seconds to the next read
    over: str | None = None  # "pill" or "card"; only that window takes the mouse


class Hover:
    """Turns pointer readings into hover, the hint, click-through and clicks."""

    def __init__(self, clock: Callable[[], float], reduce_motion: Callable[[], bool]) -> None:
        self._clock, self._reduce_motion = clock, reduce_motion
        self.state = State.REST
        self._at: Point | None = None
        self._pressed, self._down = False, None  # button at the last read, and where its press began
        self._since: float | None = None  # when the pointer came over the resting pill

    def read(
        self, at: Point, pill: Rect, card: Rect | None, *, pressed: bool = False, floor: float = -math.inf
    ) -> Decision:
        """Decide one reading; `card` is None when hidden, `floor` is REACH_FLOOR_PT above the screen's bottom."""
        now = self._clock()
        over = "card" if card is not None and inside(at, card) else "pill" if over_pill(at, pill, floor) else None
        moved, self._at = at != self._at, at
        click = None
        if pressed and not self._pressed:
            self._down = over
        elif self._pressed and not pressed:
            click, self._down = (over if over == self._down else None), None
        self._pressed = pressed
        self._since = (
            (now if self._since is None else self._since) if over == "pill" and self.state is State.REST else None
        )
        hovered = -math.inf if self._since is None else now - self._since - HOVER_DELAY_S
        hint = (
            0.0
            if hovered < 0 or card is not None
            else 1.0
            if self._reduce_motion()
            else min(1.0, hovered / HINT_FADE_S)
        )
        fading = hovered >= 0 and hint < 1 and card is None
        wait = FADE_FRAME_S if fading else OVER_POLL_S if over else MOVED_POLL_S if moved else POLL_S
        return Decision(hovered >= 0, hint, over is None, click, wait, over)


class Notice:
    """The notice, shown for NOTICE_S or until dismissed."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._words: tuple[str, str] | None = None
        self._until = -math.inf

    def show(self, title: str, detail: str) -> None:
        self._words, self._until = (title, detail), self._clock() + NOTICE_S

    def dismiss(self) -> None:
        self._words = None

    def words(self) -> tuple[str, str] | None:
        return self._words if self._clock() < self._until else None

    def left(self) -> float:
        """Seconds until it hides by itself; infinite when hidden."""
        return self._until - self._clock() if self.words() is not None else math.inf
