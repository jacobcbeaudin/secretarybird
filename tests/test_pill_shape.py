from __future__ import annotations

import math
import subprocess
import sys

import pytest

from secretarybird.indicator import State
from secretarybird.pill import shape
from secretarybird.pill.shape import (
    BAR_COUNT,
    BAR_EDGE,
    CALM_ALPHA,
    CALM_HEIGHT,
    CALM_RELEASE_S,
    COPIED_HOLD_S,
    DELAYS,
    FADE_S,
    HOVER_SIZE,
    LEVEL_ATTACK_S,
    LEVEL_RELEASE_S,
    RESIZE_S,
    RING_DELAY_S,
    SIZES,
    SLOW_SIZE,
    VARIATION,
    WEIGHTS,
    Bars,
    Motion,
    Shown,
    is_slow,
    ring_alpha,
    size_for,
)
from tests import support


def test_each_state_has_its_size_and_hover_changes_only_rest() -> None:
    for state in State:
        assert size_for(state, hover=False) == SIZES[state]
        assert size_for(state, hover=True) == (HOVER_SIZE if state is State.REST else SIZES[state])
        assert size_for(state, hover=False, slow=True) == (SLOW_SIZE if state is State.TRANSCRIBING else SIZES[state])
    assert SIZES[State.REST] != HOVER_SIZE
    assert SIZES[State.TRANSCRIBING] != SLOW_SIZE


def test_the_release_keeps_the_size_so_only_the_shape_changes() -> None:
    assert size_for(State.TRANSCRIBING, hover=False) == size_for(State.RECORDING, hover=False)


def test_the_ring_is_absent_at_400_ms_and_comes_after_500_ms() -> None:
    assert RING_DELAY_S == 0.5
    assert not is_slow(0.4)
    assert not is_slow(RING_DELAY_S - 0.001)
    assert is_slow(RING_DELAY_S)
    assert ring_alpha(0.4, reduce_motion=False) == 0
    # 600 ms after the grow began, the ring is fully drawn.
    assert ring_alpha(0.6 + FADE_S, reduce_motion=False) == 1


def test_the_ring_fades_in_over_120_ms_once_the_pill_has_grown() -> None:
    start = RING_DELAY_S + RESIZE_S
    assert FADE_S == 0.120
    assert ring_alpha(start, reduce_motion=False) == 0
    assert ring_alpha(start + FADE_S / 2, reduce_motion=False) == pytest.approx(0.5)
    assert ring_alpha(start + FADE_S, reduce_motion=False) == 1
    # Under Reduce Motion there is no grow to wait for.
    assert ring_alpha(RING_DELAY_S + FADE_S / 2, reduce_motion=True) == pytest.approx(0.5)


@pytest.mark.parametrize("paste_ms", [0, 100, 300, 499, 550, 599])
def test_a_paste_before_the_pill_has_grown_never_shows_any_ring(paste_ms: int) -> None:
    assert all(ring_alpha(ms / 1000, reduce_motion=False) == 0 for ms in range(paste_ms + 1))


def test_a_size_change_eases_out_over_100_ms() -> None:
    clock = support.Clock(100.0)
    motion = Motion((40, 8), clock, reduce_motion=lambda: False)
    motion.go((73, 30))
    assert motion.size() == (40, 8)
    assert motion.moving
    clock.ms(50)
    w, h = motion.size()
    assert w == pytest.approx(40 + 33 * 0.875)  # Ease-out reaches seven eighths of the way at half the time.
    assert h == pytest.approx(8 + 22 * 0.875)
    clock.ms(50)
    assert motion.size() == (73, 30)
    assert not motion.moving


def test_a_new_target_starts_from_the_size_shown_now() -> None:
    clock = support.Clock(100.0)
    motion = Motion((40, 8), clock, reduce_motion=lambda: False)
    motion.go((73, 30))
    clock.ms(50)
    halfway = motion.size()
    motion.go((40, 8))
    assert motion.size() == pytest.approx(halfway)
    clock.ms(100)
    assert motion.size() == (40, 8)


def test_with_reduce_motion_the_size_changes_at_once() -> None:
    clock = support.Clock(100.0)
    reduce = [False]
    motion = Motion((40, 8), clock, reduce_motion=lambda: reduce[0])
    reduce[0] = True
    motion.go((98, 30))
    assert motion.size() == (98, 30)
    assert not motion.moving


def test_trouble_holds_half_a_second_then_rests_by_itself() -> None:
    clock = support.Clock(100.0)
    shown = Shown(clock)
    shown.ask(State.TROUBLE)
    clock.ms(100)
    # The loop's rest right after the failure does not cut Trouble short.
    shown.ask(State.REST)
    assert shown.current() is State.TROUBLE
    clock.ms(399)
    assert shown.current() is State.TROUBLE
    clock.ms(1)
    assert shown.current() is State.REST


def test_a_new_dictation_ends_trouble_at_once() -> None:
    clock = support.Clock(100.0)
    shown = Shown(clock)
    shown.ask(State.TROUBLE)
    clock.ms(100)
    shown.ask(State.RECORDING)
    assert shown.current() is State.RECORDING


def test_copied_rests_by_itself_after_its_hold_and_not_before() -> None:
    clock = support.Clock(100.0)
    shown = Shown(clock)
    assert shown.left() == math.inf  # Rest is never held.
    shown.ask(State.COPIED)
    assert shown.left() == COPIED_HOLD_S == 3.0
    clock.ms(COPIED_HOLD_S * 1000 - 1)
    assert shown.current() is State.COPIED
    assert shown.left() == pytest.approx(0.001)
    clock.ms(1)
    assert shown.current() is State.REST
    assert shown.left() == math.inf  # Nothing is left to wait for.


def test_a_click_before_the_hold_takes_copied_to_rest_at_once() -> None:
    clock = support.Clock(100.0)
    shown = Shown(clock)
    shown.ask(State.COPIED)
    clock.ms(500)
    shown.ask(State.REST)  # This is the click. Unlike Trouble, Copied goes to rest at once.
    assert shown.current() is State.REST
    assert shown.left() == math.inf


def test_a_new_state_before_the_hold_cancels_copied_with_no_late_rest() -> None:
    clock = support.Clock(100.0)
    shown = Shown(clock)
    shown.ask(State.COPIED)
    clock.ms(2000)
    shown.ask(State.RECORDING)  # The next key-down.
    assert shown.left() == math.inf
    clock.ms(COPIED_HOLD_S * 1000)
    assert shown.current() is State.RECORDING


FRAME_MS = 1000 / 60


def frames(bars: Bars, clock: support.Clock, level: float, ms: float) -> list[float]:
    """Feed `level` and step at 60 frames a second for `ms`, then return the last frame's heights."""
    heights = bars.step()
    for _ in range(round(ms / FRAME_MS)):
        for _ in range(3):  # Each frame holds about three audio blocks of 5.3 ms.
            bars.feed(level)
        clock.ms(FRAME_MS)
        heights = bars.step()
    return heights


def test_silence_keeps_the_bars_low_and_a_voice_raises_them_smoothly() -> None:
    clock = support.Clock(100.0)
    assert Bars(clock).step() == [0.0] * 10
    bars = Bars(clock)
    bars.feed(1.0)
    bars.step()
    clock.ms(FRAME_MS)
    # The centre bar shows the voice from DELAYS[4] ago, one fast-attack frame in.
    first = bars.step()
    assert first[4] == pytest.approx(WEIGHTS[4] * (1 - math.exp(-(1 / 60 - DELAYS[4]) / LEVEL_ATTACK_S)))
    assert 0 < first[4] < 1
    clock.ms(1000)
    settled = bars.step()
    assert max(settled) == pytest.approx(1.0, abs=0.02)
    assert settled[0] == pytest.approx(BAR_EDGE * settled[4], abs=0.05)  # The bars are centre-weighted.
    assert settled == pytest.approx([w * v for w, v in zip(WEIGHTS, VARIATION, strict=True)])


def test_each_bar_reaches_a_new_level_within_the_attack_time_from_the_centre_out() -> None:
    clock = support.Clock(100.0)
    bars = Bars(clock)
    frames(bars, clock, 0.0, 200)
    onset = clock()
    reached: dict[int, float] = {}
    while len(reached) < BAR_COUNT:
        heights = frames(bars, clock, 0.8, FRAME_MS)
        for i, h in enumerate(heights):
            if i not in reached and h >= 0.9 * 0.8 * WEIGHTS[i] * VARIATION[i]:
                reached[i] = clock() - onset
    # Each bar reaches 90 % in 2.3 time constants after its own delay, to within a frame.
    for i, at in reached.items():
        assert at <= DELAYS[i] + 2.31 * LEVEL_ATTACK_S + 1 / 60
    assert 2.31 * LEVEL_ATTACK_S + 1 / 60 < 0.1  # This is under the ~100 ms that people notice as audio-visual lag.
    assert reached[4] < reached[0]  # The centre opens first.
    assert reached[5] < reached[9]


def test_a_fall_decays_smoothly_with_the_release_time() -> None:
    clock = support.Clock(100.0)
    bars = Bars(clock)
    frames(bars, clock, 0.8, 1000)
    full = bars.step()
    bars.feed(0.0)
    clock.ms(1000 * (DELAYS[4] + LEVEL_RELEASE_S))
    one_tau = bars.step()
    # The fall is exponential, so 37 % is left after one RELEASE_S.
    assert one_tau[4] == pytest.approx(full[4] * math.exp(-1))
    previous = one_tau[4]
    for _ in range(round(1000 * 1.3 * LEVEL_RELEASE_S / FRAME_MS)):
        clock.ms(FRAME_MS)
        now = bars.step()[4]
        assert now < previous  # No step, and no overshoot below and back.
        previous = now
    assert previous <= 0.1 * full[4] + 1e-9  # 90 % is gone within 2.3 RELEASE_S.
    assert 2.31 * LEVEL_RELEASE_S < 0.3  # This fits inside the dictation path's 300 ms.
    assert previous >= 0  # There is no spring, so the bars never go below silence.


def test_the_bars_move_independently_not_as_one_mirrored_shape() -> None:
    clock = support.Clock(100.0)
    bars = Bars(clock)
    # The levels are not symmetric in time.
    history = [level for level in (0.1, 0.3, 0.9, 0.7, 0.2, 0.6, 0.0) for _ in range(3)]
    shapes = [s for s in (frames(bars, clock, level, FRAME_MS) for level in history) if min(s) > 0.01]
    # No shape mirrors itself.
    assert all(abs(s[i] / s[-1 - i] - 1) > 0.05 for s in shapes for i in range(BAR_COUNT // 2))
    ratios = [s[0] / s[4] for s in shapes if s[4] > 0.01]  # The shapes are not one profile scaled by one level.
    assert max(ratios) - min(ratios) > 0.2


def test_reduce_motion_stands_the_bars_still_and_lets_only_their_opacity_follow() -> None:
    clock = support.Clock(100.0)
    calm = Bars(clock, lambda: True)
    still = [CALM_HEIGHT * w for w in WEIGHTS]
    assert calm.step() == pytest.approx(still)
    assert calm.alpha == pytest.approx(CALM_ALPHA)  # In silence the bars are dim but still there.
    for level in (0.9, 0.2, 0.6, 0.0):
        assert frames(calm, clock, level, 300) == pytest.approx(still)  # The bars do not move in space.
    moving = Bars(clock)
    for _ in range(18):  # Feed 300 ms of a loud voice into both.
        for bars in (calm, moving):
            bars.feed(0.9)
        clock.ms(FRAME_MS)
        calm.step()
        moving.step()
    assert calm.alpha == pytest.approx(1.0)
    calm.feed(0.0)
    moving.feed(0.0)
    clock.ms(1000 * (2.31 * LEVEL_RELEASE_S + DELAYS[4]))
    calm.step()
    assert moving.step()[4] < 0.1 * 0.9  # The moving bars have fallen by now.
    assert moving.alpha == 1.0
    assert calm.alpha > CALM_ALPHA + 0.3 * (1 - CALM_ALPHA)  # The calmer CALM_RELEASE_S fall leaves them still lit.
    clock.ms(1000 * 2.31 * CALM_RELEASE_S)
    calm.step()
    assert calm.alpha < CALM_ALPHA + 0.15 * (1 - CALM_ALPHA)


def test_the_smoothing_does_not_depend_on_the_frame_rate() -> None:
    fast, slow = support.Clock(100.0), support.Clock(100.0)
    a, b = Bars(fast), Bars(slow)
    for bars in (a, b):
        bars.feed(0.8)
        bars.step()
    for _ in range(6):
        fast.ms(1000 / 120)
        a.step()
    for _ in range(3):
        slow.ms(1000 / 60)
        b.step()
    assert a.step() == pytest.approx(b.step())


def test_a_steady_level_holds_the_bars_still_with_no_ripple() -> None:
    clock = support.Clock(100.0)
    bars = Bars(clock)
    for _ in range(200):  # This is long enough for the smoothing to settle.
        bars.feed(0.6)
        clock.ms(1000 / 60)
        bars.step()
    first = bars.step()
    for _ in range(60):  # One second at 60 frames a second, with the level unchanged.
        bars.feed(0.6)
        clock.ms(1000 / 60)
        assert bars.step() == pytest.approx(first, abs=1e-6)
    assert not hasattr(shape, "RIPPLE")


def test_every_state_has_a_voiceover_label_and_only_copied_is_announced_by_its_state() -> None:
    assert set(shape.LABELS) == set(State)
    assert shape.LABELS[State.RECORDING] == "Secretarybird, recording"
    assert all(label.startswith("Secretarybird, ") for label in shape.LABELS.values())
    # Trouble is spoken through its notice, and Recording is never spoken.
    assert set(shape.ANNOUNCEMENTS) == {State.COPIED}


def test_the_logic_does_not_import_appkit() -> None:
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, secretarybird.pill.shape; print(*sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert not {name.partition(".")[0] for name in loaded} & {"AppKit", "Quartz", "objc", "Foundation"}
