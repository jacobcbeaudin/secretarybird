from __future__ import annotations

import json
import subprocess
import sys
from itertools import pairwise
from pathlib import Path
from typing import override

import pytest

from secretarybird.indicator import State
from secretarybird.pill.hover import (
    HOVER_SLOP_PT,
    MOVED_POLL_S,
    NOTICE_S,
    OVER_POLL_S,
    POLL_S,
    REACH_FLOOR_PT,
    REACH_W_PT,
    Decision,
    Hover,
    Notice,
    Point,
    Rect,
    Screen,
    flipped,
    hit_area,
    reach,
    screen_at,
    screen_of,
)
from tests import support

PILL: Rect = (100.0, 14.0, 40.0, 8.0)  # The resting pill on screen.
CARD: Rect = (40.0, 60.0, 232.0, 70.0)
ON_PILL: Point = (120.0, 18.0)
ON_CARD: Point = (150.0, 90.0)
AWAY: Point = (600.0, 400.0)
FLOOR = 0.0 + REACH_FLOOR_PT  # The screen's bottom edge is at y 0 in these tests.
# A recorded first hover, with one pointer reading per line. Each line's `hover` is the state from before the
# reading. The pill is at rest at x 844.
DIAG_HOVER = Path(__file__).parent / "fixtures" / "diag_hover.jsonl"


class Floored(Hover):
    """Run a Hover on a screen whose bottom edge is at y 0."""

    @override
    def read(
        self, at: Point, pill: Rect, card: Rect | None, *, pressed: bool = False, floor: float = FLOOR
    ) -> Decision:
        return super().read(at, pill, card, pressed=pressed, floor=floor)


def make(*, reduce: bool = False) -> tuple[Hover, support.Clock]:
    clock = support.Clock()
    return Floored(clock, lambda: reduce), clock


def test_clicks_pass_through_except_over_the_pill_or_the_card() -> None:
    hover, _ = make()
    assert hover.read(AWAY, PILL, None).click_through
    assert not hover.read(ON_PILL, PILL, None).click_through
    assert not hover.read((97.0, 25.0), PILL, None).click_through  # Within the slop.
    assert hover.read(ON_CARD, PILL, None).click_through  # No card is shown.
    assert not hover.read(ON_CARD, PILL, CARD).click_through
    assert hover.read(AWAY, PILL, CARD).click_through


def test_hover_starts_150_ms_after_the_pointer_arrives_and_the_hint_fades_in_over_120_ms() -> None:
    hover, clock = make()
    assert not hover.read(ON_PILL, PILL, None).hover
    clock.ms(149)
    assert not hover.read(ON_PILL, PILL, None).hover
    clock.ms(1)
    seen = hover.read(ON_PILL, PILL, None)
    assert seen.hover
    assert seen.hint == 0
    assert seen.wait < OVER_POLL_S  # It polls every frame while the hint fades in.
    clock.ms(60)
    assert hover.read(ON_PILL, PILL, None).hint == pytest.approx(0.5)
    clock.ms(60)
    seen = hover.read(ON_PILL, PILL, None)
    assert seen.hint == 1
    assert seen.wait == OVER_POLL_S
    seen = hover.read(AWAY, PILL, None)
    assert (seen.hover, seen.hint, seen.click_through) == (False, 0, True)


def test_reduce_motion_shows_the_hint_at_once() -> None:
    hover, clock = make(reduce=True)
    hover.read(ON_PILL, PILL, None)
    clock.ms(150)
    assert hover.read(ON_PILL, PILL, None).hint == 1


def test_no_hover_outside_rest_and_the_wait_restarts_at_rest() -> None:
    hover, clock = make()
    hover.state = State.RECORDING
    for _ in range(10):
        seen = hover.read(ON_PILL, PILL, None)
        assert not seen.hover
        assert not seen.click_through  # The pill still takes the click.
        clock.ms(100)
    hover.state = State.REST
    hover.read(ON_PILL, PILL, None)
    clock.ms(149)
    assert not hover.read(ON_PILL, PILL, None).hover
    clock.ms(2)
    assert hover.read(ON_PILL, PILL, None).hover
    hover.state = State.COPIED
    assert not hover.read(ON_PILL, PILL, None).hover


def test_no_hint_while_the_notice_card_shows() -> None:
    hover, clock = make()
    hover.read(ON_PILL, PILL, CARD)
    clock.ms(300)
    seen = hover.read(ON_PILL, PILL, CARD)
    assert seen.hover
    assert seen.hint == 0


def test_a_click_is_a_press_and_a_release_over_the_same_target() -> None:
    hover, _ = make()
    assert hover.read(ON_PILL, PILL, CARD).click is None
    assert hover.read(ON_PILL, PILL, CARD, pressed=True).click is None
    assert hover.read(ON_PILL, PILL, CARD).click == "pill"
    hover.read(ON_CARD, PILL, CARD, pressed=True)
    assert hover.read(ON_CARD, PILL, CARD).click == "card"
    hover.read(ON_PILL, PILL, CARD, pressed=True)  # Pressed on the pill and released on the card.
    assert hover.read(ON_CARD, PILL, CARD).click is None
    hover.read(AWAY, PILL, CARD, pressed=True)  # A drag that starts elsewhere.
    hover.read(ON_PILL, PILL, CARD, pressed=True)
    assert hover.read(ON_PILL, PILL, CARD).click is None


def test_the_pointer_is_read_every_400_ms_and_50_ms_after_it_moves() -> None:
    hover, _ = make()
    assert hover.read(AWAY, PILL, None).wait == MOVED_POLL_S  # The first reading.
    assert hover.read(AWAY, PILL, None).wait == POLL_S
    assert hover.read((610.0, 400.0), PILL, None).wait == MOVED_POLL_S
    assert hover.read(ON_PILL, PILL, None).wait == OVER_POLL_S


def replay(path: Path) -> list[tuple[float, bool, bool]]:
    """Replay each logged reading and return its time, the hover decided, and the hover logged next."""
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    now = [float(rows[0]["t"])]
    hover = Hover(lambda: now[0], lambda: False)
    decided = []
    for row, after in pairwise(rows):  # The last reading has no logged result.
        now[0] = float(row["t"])
        seen = hover.read(tuple(row["at"]), tuple(row["pill"]), None, pressed=bool(row["pressed"]))
        decided.append((now[0] - float(rows[0]["t"]), seen.hover, bool(after["hover"])))
    return decided


def test_a_recorded_hover_on_the_real_screen_replays_to_hover_sooner_with_the_reach() -> None:
    decided = replay(DIAG_HOVER)
    assert decided[-1][1]  # It ends in hover, as the real pill did.
    first = next(i for i, (_, hover, _) in enumerate(decided) if hover)
    logged = next(i for i, (_, _, hover) in enumerate(decided) if hover)
    assert decided[first][0] == pytest.approx(0.219)  # The pointer rested at y 39, above the old 20-point strip.
    assert decided[logged][0] - decided[first][0] == pytest.approx(0.580)
    assert all(hover for _, hover, _ in decided[first:])  # Hover stays on all the way down to the bar itself.


def test_the_reach_takes_the_pointer_above_and_beside_the_resting_pill() -> None:
    hover, _ = make()
    left = PILL[0] + (PILL[2] - REACH_W_PT) / 2  # 80, as the reach is 80 wide around the pill's centre at 120.
    for point in [(left, 8.0), (left + REACH_W_PT, 52.0), (82.0, 45.0), (120.0, 8.0)]:
        assert not hover.read(point, PILL, None).click_through, point
    for point in [(left - 1, 30.0), (left + REACH_W_PT + 1, 30.0), (120.0, 53.0), (120.0, 7.0)]:
        assert hover.read(point, PILL, None).click_through, point  # At y 7 and below, the Dock's reveal stays free.


def test_the_hit_area_is_20_tall_at_rest_and_8_beyond_the_hovered_pill() -> None:
    """Check that only the floor may cut the slop."""
    _, rest_y, _, rest_h = reach(PILL, FLOOR)
    assert (rest_y, rest_h) == (FLOOR, PILL[1] + 30 + HOVER_SLOP_PT - FLOOR)  # From 8 to 52, so 44 points tall.
    assert rest_h >= 20
    hovered: Rect = (95.0, 14.0, 50.0, 30.0)
    x, y, w, h = hit_area(hovered, FLOOR)
    assert (x, w) == (hovered[0] - 8, hovered[2] + 16)
    assert y + h == hovered[1] + hovered[3] + 8
    assert y == max(hovered[1] - 8, FLOOR)
    high: Rect = (95.0, 300.0, 50.0, 30.0)  # Far from the floor, the slop is 8 on every side.
    assert hit_area(high, FLOOR) == (87.0, 292.0, 66.0, 46.0)


def test_the_floor_follows_the_screen_so_a_raised_dock_leaves_the_slop_whole() -> None:
    hover, _ = make()
    dock_up: Rect = (100.0, 84.0, 40.0, 8.0)  # The usable area starts 70 up, above a Dock that stays shown.
    assert not hover.read((120.0, 76.0), dock_up, None).click_through  # 8 below the pill is inside the slop.
    assert hover.read((120.0, 75.0), dock_up, None).click_through


def test_hover_entered_in_the_reach_holds_while_the_pill_grows() -> None:
    hover, clock = make()
    corner: Point = (82.0, 48.0)  # Outside the hovered pill's slop but inside the reach.
    hover.read(corner, PILL, None)
    clock.ms(150)
    assert hover.read(corner, PILL, None).hover
    for grown in [(97.5, 14.0, 45.0, 19.0), (95.0, 14.0, 50.0, 30.0)]:  # Mid-animation, then at the hover size.
        clock.ms(50)
        assert hover.read(corner, grown, None).hover


def test_the_window_gives_clicks_back_on_the_first_reading_off_the_pill() -> None:
    hover, clock = make()
    hover.read(ON_PILL, PILL, None)
    clock.ms(300)
    seen = hover.read(ON_PILL, (95.0, 14.0, 50.0, 30.0), None)
    assert (seen.hover, seen.click_through, seen.wait) == (True, False, OVER_POLL_S)  # It reads again within 20 ms.
    seen = hover.read((120.0, 60.0), (95.0, 14.0, 50.0, 30.0), None)  # On the hint, above the reach.
    assert (seen.hover, seen.click_through) == (False, True)


MAIN: Screen = ((0.0, 0.0, 1728.0, 1117.0), (0.0, 0.0, 1728.0, 1080.0))
SIDE: Screen = ((1728.0, -200.0, 1920.0, 1080.0), (1728.0, -130.0, 1920.0, 1080.0))


def test_the_pointer_picks_the_display_that_holds_it() -> None:
    assert screen_at((10.0, 10.0), [MAIN, SIDE]) == MAIN
    assert screen_at((1728.0, 0.0), [MAIN, SIDE]) == SIDE  # The shared edge belongs to the display on its right.
    assert screen_at((2000.0, -150.0), [MAIN, SIDE]) == SIDE  # Below the main display, on the second.
    assert screen_at((2000.0, 1000.0), [MAIN, SIDE]) is None  # Above the second display is on neither.


def test_a_window_belongs_to_the_display_that_holds_most_of_it() -> None:
    assert screen_of((100.0, 100.0, 400.0, 300.0), [MAIN, SIDE]) == MAIN
    assert screen_of((1600.0, 100.0, 400.0, 300.0), [MAIN, SIDE]) == SIDE  # 128 on the main display, 272 on the second.
    assert screen_of((5000.0, 100.0, 400.0, 300.0), [MAIN, SIDE]) is None
    assert screen_of((100.0, 100.0, 400.0, 300.0), []) is None


def test_window_server_bounds_flip_to_appkit_against_the_main_displays_height() -> None:
    assert flipped((100.0, 50.0, 400.0, 300.0), 1117.0) == (100.0, 767.0, 400.0, 300.0)
    assert flipped((1728.0, 1117.0, 100.0, 100.0), 1117.0) == (1728.0, -100.0, 100.0, 100.0)


def test_the_notice_hides_after_6_s_or_when_dismissed() -> None:
    clock = support.Clock()
    notice = Notice(clock)
    assert notice.words() is None
    notice.show("No sound from the microphone", "Check the input, then hold the key again.")
    assert notice.words() == ("No sound from the microphone", "Check the input, then hold the key again.")
    assert notice.left() == NOTICE_S
    clock.ms(5999)
    assert notice.words() is not None
    clock.ms(1)
    assert notice.words() is None
    assert notice.left() == float("inf")
    notice.show("a", "b")
    notice.dismiss()
    assert notice.words() is None


def test_the_logic_never_imports_appkit() -> None:
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, secretarybird.pill.hover; print(*sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert not {name.partition(".")[0] for name in loaded} & {"AppKit", "Quartz", "objc", "Foundation"}
