from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import AppKit
import pytest
import Quartz

from secretarybird.indicator import Guarded, Mark, State
from secretarybird.macos.runloop import use_accessory_policy
from secretarybird.pill import cards, view
from secretarybird.pill import shape as pill_logic
from secretarybird.pill.shape import HOVER_SIZE, SIZES, SLOW_SIZE, Display, Size
from secretarybird.pill.view import (
    GLASS,
    HAIRLINE_PT,
    PANEL_BEHAVIOURS,
    PILL_BOTTOM_PT,
    REST_GLASS_ALPHA,
    REST_WINDOW,
    STAGE,
    Look,
    Pill,
    SBPillView,
    behaviour_mask,
    make_panel,
    paint,
)
from secretarybird.pill.view import screens as real_screens
from tests import support
from tests.support import from_worker, spin, wait_until

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from secretarybird.pill.hover import Point, Screen


WINDOW_LIMIT_S = 2.0  # The window server shows a new frame within this time.
SCALE = 2  # Pixels per point, as on a Retina display.
MAIN_BUDGET_MS = 8  # No UI callback on the main thread may run longer than this.
CANVAS: Size = (160.0, 60.0)
HEIGHTS = [0.2, 0.55, 0.95, 0.5, 0.85, 0.35, 0.7, 0.45, 0.2, 0.1]
LOOKS = {
    "rest": Look(State.REST, hover=False, size=SIZES[State.REST], heights=[0.0] * 10),
    "hover": Look(State.REST, hover=True, size=HOVER_SIZE, heights=[0.0] * 10),
    "recording": Look(State.RECORDING, hover=False, size=SIZES[State.RECORDING], heights=HEIGHTS),
    "transcribing": Look(State.TRANSCRIBING, hover=False, size=SIZES[State.TRANSCRIBING], heights=HEIGHTS),
    "starting": Look(State.RECORDING, hover=False, size=SIZES[State.RECORDING], heights=[0.0] * 10, starting=True),
    "slow": Look(State.TRANSCRIBING, hover=False, size=SLOW_SIZE, heights=HEIGHTS, ring=1.0),
    "copied": Look(State.COPIED, hover=False, size=SIZES[State.COPIED], heights=[0.0] * 10),
    "trouble": Look(State.TROUBLE, hover=False, size=SIZES[State.TROUBLE], heights=[0.0] * 10),
}
screen = pytest.mark.skipif(
    os.environ.get("SECRETARYBIRD_SCREEN_TESTS") != "1", reason="shows a window: set SECRETARYBIRD_SCREEN_TESTS=1"
)


def render(look: Look) -> Any:
    w, h = CANVAS
    view = SBPillView.alloc().initWithFrame_(((0, 0), CANVAS))
    view.look, view.guard = look, support.at_once
    alpha, planar = True, False
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(  # noqa: E501
        None, int(w * SCALE), int(h * SCALE), 8, 4, alpha, planar, AppKit.NSDeviceRGBColorSpace, 0, 0
    )
    rep.setSize_(CANVAS)
    view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
    return rep


@pytest.mark.parametrize("name", LOOKS)
def test_each_state_draws_a_pill_of_its_size_at_the_bottom_centre(name: str) -> None:
    look = LOOKS[name]
    rep = render(look)
    if (folder := os.environ.get("PILL_RENDERS")) is not None:
        png = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
        png.writeToFile_atomically_(str(Path(folder) / f"{name}@{SCALE}x.png"), True)
    w, h = look.size
    # The pill's middle row. Image rows run downward.
    row = round((CANVAS[1] - PILL_BOTTOM_PT - h / 2) * SCALE)
    column = round(CANVAS[0] / 2 * SCALE)
    solid_x = [x for x in range(rep.pixelsWide()) if rep.colorAtX_y_(x, row).alphaComponent() > 0.5]
    solid_y = [y for y in range(rep.pixelsHigh()) if rep.colorAtX_y_(column, y).alphaComponent() > 0.5]
    assert (max(solid_x) - min(solid_x) + 1) / SCALE == pytest.approx(w, abs=1)
    # The shadow is fainter than the solid threshold, so it does not add to the height.
    assert (max(solid_y) - min(solid_y) + 1) / SCALE == pytest.approx(h, abs=1)
    assert (min(solid_x) + max(solid_x) + 1) / 2 / SCALE == pytest.approx(CANVAS[0] / 2, abs=0.5)
    assert CANVAS[1] - (max(solid_y) + 1) / SCALE == pytest.approx(PILL_BOTTOM_PT, abs=1)


def pixels(rep: Any) -> bytes:
    return bytes(rep.bitmapData()[: rep.bytesPerRow() * rep.pixelsHigh()])


def changed_columns(a: Any, b: Any) -> list[int]:
    row, data_a, data_b = a.bytesPerRow(), pixels(a), pixels(b)
    return sorted(
        {(i % row) // 4 for i in range(len(data_a)) if data_a[i] != data_b[i]},
    )


def test_the_release_collapses_the_bars_to_one_even_row_whatever_the_level() -> None:
    loud = render(LOOKS["transcribing"])
    silent = render(Look(State.TRANSCRIBING, hover=False, size=SIZES[State.TRANSCRIBING], heights=[0.0] * 10))
    assert pixels(loud) == pixels(silent)


def test_transcribing_differs_from_recording_at_zero_level() -> None:
    zero = [0.0] * 10
    recording = render(Look(State.RECORDING, hover=False, size=SIZES[State.RECORDING], heights=zero))
    transcribing = render(Look(State.TRANSCRIBING, hover=False, size=SIZES[State.TRANSCRIBING], heights=zero))
    assert pixels(recording) != pixels(transcribing)


def test_the_starting_form_differs_from_transcribing_and_from_recording_at_zero_level() -> None:
    """Starting draws dim round dots, recording draws orange bars, and transcribing draws the collapsed row."""
    zero = [0.0] * 10
    starting = render(LOOKS["starting"])
    recording = render(Look(State.RECORDING, hover=False, size=SIZES[State.RECORDING], heights=zero))
    transcribing = render(Look(State.TRANSCRIBING, hover=False, size=SIZES[State.TRANSCRIBING], heights=zero))
    assert len({pixels(starting), pixels(recording), pixels(transcribing)}) == 3


def test_the_ring_is_drawn_whole_inside_the_grown_pill_only_above_zero_opacity() -> None:
    without = render(Look(State.TRANSCRIBING, hover=False, size=SLOW_SIZE, heights=HEIGHTS, ring=0.0))
    with_ring = render(LOOKS["slow"])
    columns = changed_columns(without, with_ring)
    assert columns  # The ring is there.
    right_edge = (CANVAS[0] + SLOW_SIZE[0]) / 2 * SCALE
    # The ring is inside the pill with room to spare, so the pill's edge never cuts it off.
    assert max(columns) < right_edge - 4 * SCALE


# The tests below measure the resting pill's WCAG 2 contrast from rendered pixels.

GREYS = range(0, 256, 5)  # The backdrop ramp, from #000000 to #FFFFFF.
RIM_MIN = 3.0  # WCAG 2.2 SC 1.4.11, non-text contrast.
DISPLAYS = {
    "plain": Display(),
    "increase-contrast": Display(increase_contrast=True),
    "reduce-transparency": Display(reduce_transparency=True),
    "both": Display(reduce_transparency=True, increase_contrast=True),
}


def luminance(rgb: tuple[int, int, int]) -> float:
    """Return the WCAG 2 relative luminance of an 8-bit sRGB colour."""
    lin = [c / 255 / 12.92 if c / 255 <= 0.04045 else math.pow((c / 255 + 0.055) / 1.055, 2.4) for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def resting_over(grey: int, shown: Display) -> dict[str, tuple[int, int, int]]:
    """Draw the resting pill over an opaque grey and return its backdrop, hairline, edge and fill pixels."""
    w, h = int(CANVAS[0] * SCALE), int(CANVAS[1] * SCALE)
    srgb = Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB)
    context = Quartz.CGBitmapContextCreate(None, w, h, 8, w * 4, srgb, Quartz.kCGImageAlphaPremultipliedLast)
    Quartz.CGContextScaleCTM(context, SCALE, SCALE)
    Quartz.CGContextSetFillColorWithColor(context, Quartz.CGColorCreate(srgb, [grey / 255] * 3 + [1.0]))
    Quartz.CGContextFillRect(context, ((0, 0), CANVAS))
    AppKit.NSGraphicsContext.saveGraphicsState()
    try:
        AppKit.NSGraphicsContext.setCurrentContext_(
            AppKit.NSGraphicsContext.graphicsContextWithCGContext_flipped_(context, False)
        )
        paint(Look(State.REST, hover=False, size=SIZES[State.REST], heights=[0.0] * 10, display=shown), CANVAS[0])
    finally:
        AppKit.NSGraphicsContext.restoreGraphicsState()
    image = Quartz.CGBitmapContextCreateImage(context)
    data = bytes(Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(image)))

    def at(row: int) -> tuple[int, int, int]:
        i = row * w * 4 + w // 2 * 4  # Read the centre column. Rows run down from the top.
        return data[i], data[i + 1], data[i + 2]

    # The pill's top pixel row.
    top = round((CANVAS[1] - PILL_BOTTOM_PT - SIZES[State.REST][1]) * SCALE)
    step = round(HAIRLINE_PT * SCALE)
    return {"backdrop": at(4), "hairline": at(top), "edge": at(top + step), "fill": at(top + 2 * step + 1)}


def rim_contrast(shown: Display) -> list[tuple[int, float, float, float]]:
    """Return, for each grey, the contrast of the hairline, the edge and the fill against it."""
    rows = []
    for grey in GREYS:
        px = resting_over(grey, shown)
        hairline, edge, fill = (contrast(px[part], px["backdrop"]) for part in ("hairline", "edge", "fill"))
        rows.append((grey, hairline, edge, fill))
    return rows


@pytest.mark.parametrize("name", DISPLAYS)
def test_the_resting_pills_two_tone_rim_reaches_3_to_1_over_every_grey(name: str) -> None:
    """The light edge carries dark backdrops, and the black hairline carries light ones."""
    rows = rim_contrast(DISPLAYS[name])
    best = {grey: max(hairline, edge) for grey, hairline, edge, _ in rows}
    worst = min(best, key=best.__getitem__)
    assert best[worst] >= RIM_MIN, f"{name}: {best[worst]:.2f}:1 over grey {worst}"
    assert best[0] >= RIM_MIN  # Check the ends of the ramp too, where one tone alone must carry it.
    assert best[255] >= RIM_MIN


def test_the_resting_fill_is_80_percent_and_opaque_under_reduce_transparency() -> None:
    assert REST_GLASS_ALPHA >= 0.80
    glass = [round(c * 255) for c in GLASS]
    for grey in (0, 128, 255):
        fill = resting_over(grey, Display())["fill"]
        expected = [REST_GLASS_ALPHA * g + (1 - REST_GLASS_ALPHA) * grey for g in glass]
        assert all(abs(a - b) <= 2 for a, b in zip(fill, expected, strict=True)), (grey, fill, expected)
        opaque = resting_over(grey, DISPLAYS["reduce-transparency"])["fill"]
        assert all(abs(a - b) <= 1 for a, b in zip(opaque, glass, strict=True)), (grey, opaque, glass)


def test_the_panel_never_takes_focus_and_lets_clicks_through() -> None:
    panel = make_panel()  # Never put on screen.
    assert not panel.canBecomeKeyWindow()
    assert not panel.canBecomeMainWindow()
    assert panel.styleMask() & AppKit.NSWindowStyleMaskNonactivatingPanel
    assert panel.ignoresMouseEvents()
    assert not panel.isOpaque()
    assert not panel.hidesOnDeactivate()
    assert not panel.canHide()  # Hiding the app leaves the pill on screen.
    assert panel.level() == AppKit.NSScreenSaverWindowLevel
    assert panel.collectionBehavior() == behaviour_mask(PANEL_BEHAVIOURS)


def test_the_panel_joins_every_space_and_other_apps_full_screen_spaces() -> None:
    behaviour = make_panel().collectionBehavior()
    for flag in ("CanJoinAllSpaces", "CanJoinAllApplications", "Stationary", "FullScreenAuxiliary", "IgnoresCycle"):
        assert behaviour & getattr(AppKit, f"NSWindowCollectionBehavior{flag}"), flag
    for flag in ("MoveToActiveSpace", "Managed", "Transient", "FullScreenPrimary", "FullScreenNone"):
        assert not behaviour & getattr(AppKit, f"NSWindowCollectionBehavior{flag}"), flag


@pytest.fixture
def terminal_app() -> None:
    """Make this an accessory app, as terminal mode does."""
    use_accessory_policy()


def window_info(pill: Pill) -> dict[str, Any]:
    """Return the window server's record of the pill's window."""
    listed = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
    ours = [w for w in listed if w[Quartz.kCGWindowOwnerPID] == os.getpid()]
    (info,) = [w for w in ours if w[Quartz.kCGWindowNumber] == pill.window.windowNumber()]
    return dict(info)


def main_display_only() -> list[Screen]:
    return real_screens()[:1]


def pointer_on_main() -> Point:
    (x, y, w, h), _ = real_screens()[0]
    return x + w / 2, y + h / 2


def bounds(pill: Pill) -> dict[str, float]:
    """Return the window server's bounds for the window, or {} before it lists the window."""
    listed = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
    ours = [w for w in listed if w[Quartz.kCGWindowNumber] == pill.window.windowNumber()]
    return dict(ours[0][Quartz.kCGWindowBounds]) if ours else {}


def expected_bounds(size: Size) -> dict[str, float]:
    """Return the bottom centre of the main display's usable area, in top-down coordinates."""
    main = AppKit.NSScreen.screens()[0]
    area, full = main.visibleFrame(), main.frame()
    w, h = size
    x = round(area.origin.x + (area.size.width - w) / 2)
    return {"X": x, "Y": full.size.height - (area.origin.y + h), "Width": w, "Height": h}


def frontmost_pid() -> int:
    return int(AppKit.NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier())


@screen
@pytest.mark.usefixtures("terminal_app")
def test_the_window_sits_at_the_bottom_centre_above_everything_and_never_takes_focus() -> None:
    spin(0.1)
    before = frontmost_pid()
    pill = Pill(screens=main_display_only, pointer_at=pointer_on_main)
    try:
        assert wait_until(lambda: bounds(pill) == expected_bounds(REST_WINDOW), WINDOW_LIMIT_S), bounds(pill)
        assert window_info(pill)[Quartz.kCGWindowLayer] == AppKit.NSScreenSaverWindowLevel

        def record() -> None:
            pill.show(State.RECORDING)
            for _ in range(20):
                pill.level(0.7)

        from_worker(record)
        assert wait_until(lambda: pill.state is State.RECORDING, WINDOW_LIMIT_S)
        assert wait_until(lambda: bounds(pill) == expected_bounds(STAGE), WINDOW_LIMIT_S), bounds(pill)
        assert wait_until(lambda: pill.pill_rect()[2:] == SIZES[State.RECORDING], WINDOW_LIMIT_S)
        assert max(pill.view.look.heights) > 0
        from_worker(lambda: pill.show(State.REST))
        assert wait_until(lambda: bounds(pill) == expected_bounds(REST_WINDOW), WINDOW_LIMIT_S), bounds(pill)
        assert wait_until(lambda: pill._timer is None, WINDOW_LIMIT_S)
        from_worker(lambda: pill.show(State.TROUBLE))
        assert wait_until(lambda: pill.state is State.TROUBLE, WINDOW_LIMIT_S)
        # Trouble gives way to rest by itself.
        assert wait_until(lambda: pill.state is State.REST, WINDOW_LIMIT_S)
        assert wait_until(lambda: bounds(pill) == expected_bounds(REST_WINDOW), WINDOW_LIMIT_S), bounds(pill)
        assert not pill.window.isKeyWindow()
        assert not AppKit.NSApplication.sharedApplication().isActive()
        assert frontmost_pid() == before
    finally:
        pill.close()


@screen
@pytest.mark.usefixtures("terminal_app")
def test_on_screen_the_ring_comes_after_the_delay_and_grow_and_a_paste_removes_it() -> None:
    pill = Pill()
    try:
        from_worker(lambda: pill.show(State.TRANSCRIBING))
        spin(0.3)
        assert pill.state is State.TRANSCRIBING
        assert pill.pill_rect()[2:] == SIZES[State.TRANSCRIBING]
        assert pill.view.look.ring == 0
        assert pill._timer is None
        spin(0.5)  # Wait past the delay, the grow and the fade. The wake timer brought them.
        assert pill.pill_rect()[2:] == SLOW_SIZE
        assert pill.view.look.ring == 1
        from_worker(lambda: pill.show(State.REST))  # The paste.
        spin(0.05)
        assert pill.view.look.ring == 0
    finally:
        pill.close()


@screen
@pytest.mark.usefixtures("terminal_app")
def test_on_screen_the_pill_follows_reduce_motion_and_reduce_transparency_as_they_change() -> None:
    settings = [Display()]
    pill = Pill(display=lambda: settings[0])
    try:
        settings[0] = Display(reduce_motion=True, reduce_transparency=True)
        from_worker(lambda: pill.show(State.RECORDING))
        spin(0.03)  # This is less than RESIZE_S, but with Reduce Motion the size is already there.
        assert pill.pill_rect()[2:] == SIZES[State.RECORDING]
        assert pill.blur.isHidden()  # No blur, because the fill is opaque.
        assert pill.view.look.display == settings[0]
        settings[0] = Display()
        spin(0.05)  # The frame timer reads the settings again.
        assert not pill.blur.isHidden()
    finally:
        pill.close()


@screen
@pytest.mark.usefixtures("terminal_app")
def test_on_screen_voiceover_reads_the_state_and_hears_only_copied_from_the_pill() -> None:
    spoken: list[str] = []
    pill = Pill(announce=spoken.append)
    try:
        assert pill.view.isAccessibilityElement()
        assert pill.view.accessibilityLabel() == "Secretarybird, ready"
        for state in (State.RECORDING, State.TRANSCRIBING, State.COPIED):
            from_worker(lambda state=state: pill.show(state))
            spin(0.05)
            assert pill.view.accessibilityLabel() == pill_logic.LABELS[state]
        assert spoken == [pill_logic.ANNOUNCEMENTS[State.COPIED]]
    finally:
        pill.close()


def test_while_macos_lists_no_display_the_pill_stays_on_the_last_one_listed() -> None:
    main = ((0.0, 0.0, 1512.0, 982.0), (0.0, 0.0, 1512.0, 950.0))
    lists: list[list[Screen]] = [[main], []]
    # Give `Pill.screen` only the attributes it reads, with no window.
    seam = SimpleNamespace(screens=lambda: lists.pop(0), _on=None, _listed=())
    assert Pill.screen(seam) == main  # ty: ignore[invalid-argument-type]
    assert Pill.screen(seam) == main  # ty: ignore[invalid-argument-type]


def test_a_pill_made_while_macos_lists_no_display_waits_for_one(monkeypatch: pytest.MonkeyPatch) -> None:
    main = real_screens()[0]
    listed: list[Screen] = []
    monkeypatch.setattr(view, "make_panel", unshown_panel)
    pill = Pill(screens=lambda: listed, pointer_at=pointer_on_main)
    try:
        assert pill.screen() is None
        assert pill.screen_frame() is None
        pill.show(State.RECORDING)
        settled()
        pill.show(State.REST)  # This raises if the pill failed on the main thread.
        listed.append(main)
        pill.set_hover(False)
        assert pill.screen() == main
        assert pill.window.frame().origin.y == main[1][1]
    finally:
        pill.close()


def test_a_resting_pill_takes_its_place_when_macos_lists_a_display_again(monkeypatch: pytest.MonkeyPatch) -> None:
    main = real_screens()[0]
    listed: list[Screen] = []
    monkeypatch.setattr(view, "make_panel", unshown_panel)
    pill = Pill(screens=lambda: listed, pointer_at=pointer_on_main)
    centre = AppKit.NSNotificationCenter.defaultCenter()
    try:
        before = pill.window.frame()
        listed.append(main)
        centre.postNotificationName_object_(AppKit.NSApplicationDidChangeScreenParametersNotification, None)
        settled()
        (x, y, w, _), (rest_w, rest_h) = main[1], REST_WINDOW
        after = pill.window.frame()
        assert (after.origin.x, after.origin.y) == (round(x + (w - rest_w) / 2), y)
        assert (after.size.width, after.size.height) == (rest_w, rest_h)
        assert (after.origin.x, after.origin.y) != (before.origin.x, before.origin.y)
        pill.close()
        listed[0] = (main[0], (x + 100, y, w, main[1][3]))
        centre.postNotificationName_object_(AppKit.NSApplicationDidChangeScreenParametersNotification, None)
        settled()
        assert pill.window.frame().origin.x == after.origin.x  # A closed pill no longer hears the change.
    finally:
        pill.close()


def test_the_front_window_is_unknown_while_macos_lists_no_display(monkeypatch: pytest.MonkeyPatch) -> None:
    app = SimpleNamespace(processIdentifier=os.getpid)
    workspace = SimpleNamespace(sharedWorkspace=lambda: SimpleNamespace(frontmostApplication=lambda: app))
    bounds = {"X": 0.0, "Y": 0.0, "Width": 800.0, "Height": 600.0}
    monkeypatch.setattr(cards.desktop, "top_window", lambda _pid: {Quartz.kCGWindowBounds: bounds})
    listed: list[Any] = []
    monkeypatch.setattr(
        cards, "AppKit", SimpleNamespace(NSWorkspace=workspace, NSScreen=SimpleNamespace(screens=lambda: listed))
    )
    assert cards.front_window() is None
    listed.append(AppKit.NSScreen.screens()[0])
    assert cards.front_window() is not None


@screen
@pytest.mark.usefixtures("terminal_app")
def test_on_screen_the_pill_goes_to_the_pointers_display_when_it_leaves_rest_and_stays_there() -> None:
    """Use the real main display and a stand-in display beside it."""
    first = real_screens()[0]
    side_x = first[0][0] + first[0][2]
    second = ((side_x, 0.0, 1920.0, 1080.0), (side_x, 40.0, 1920.0, 1040.0))  # Its Dock is shown, 40 points high.
    pointer = [(side_x + 100.0, 500.0)]
    pill = Pill(screens=lambda: [first, second], pointer_at=lambda: pointer[0])
    try:
        spin(0.1)
        assert pill.screen() == first  # At start, before the pill ever left rest.
        from_worker(lambda: pill.show(State.RECORDING))
        spin(0.1)
        assert pill.screen() == second
        x, y, w, _ = pill.pill_rect()
        assert (x + w / 2, y) == pytest.approx((side_x + 960.0, 40.0 + PILL_BOTTOM_PT), abs=0.5)
        frame = pill.screen_frame()
        assert frame is not None and frame[1] == 0.0  # The hover floor is this display's bottom edge.
        pointer[0] = (100.0, 100.0)  # The pointer moves back while recording, and the pill stays.
        spin(0.05)
        assert pill.screen() == second
        from_worker(lambda: pill.show(State.REST))
        spin(0.2)
        assert pill.screen() == second  # The resting pill stays where it was.
        assert pill.window.frame().origin.x > side_x
        # The next dictation, with the pointer now on the main display.
        from_worker(lambda: pill.show(State.RECORDING))
        spin(0.1)
        assert pill.screen() == first
        assert dict(window_info(pill)[Quartz.kCGWindowBounds]) == expected_bounds(STAGE)
    finally:
        pill.close()


@screen
@pytest.mark.usefixtures("terminal_app")
def test_on_screen_starting_shows_dots_until_the_first_frame() -> None:
    pill = Pill()
    try:
        from_worker(lambda: pill.show(State.STARTING))  # The key-down.
        spin(0.15)  # Wait past the 100 ms grow.
        assert (pill.state, pill.view.look.starting) == (State.RECORDING, True)
        assert pill.view.accessibilityLabel() == pill_logic.LABELS[State.STARTING]
        assert pill.slot.take(Mark.DOWN) is None  # Not armed, because only the loop's own show is stamped.
        pill.slot.arm(Mark.DOWN)
        from_worker(lambda: pill.show(State.STARTING))
        spin(0.05)
        assert pill.slot.take(Mark.DOWN) is not None  # The first draw of Starting after the arm.
        assert pill.pill_rect()[2:] == SIZES[State.RECORDING]
        from_worker(lambda: pill.show(State.RECORDING))  # The first audio frame.
        spin(0.05)
        assert not pill.view.look.starting
        assert pill.view.accessibilityLabel() == pill_logic.LABELS[State.RECORDING]
    finally:
        pill.close()


def test_offscreen_a_recording_frame_with_the_bars_stays_inside_the_budget() -> None:
    clock = support.Clock(100.0)
    bars = pill_logic.Bars(clock)
    w, h = STAGE
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(  # noqa: E501
        None, int(w * SCALE), int(h * SCALE), 8, 4, True, False, AppKit.NSDeviceRGBColorSpace, 0, 0
    )
    rep.setSize_(STAGE)
    times = []
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    try:
        for frame in range(120):
            for block in range(3):
                bars.feed(0.5 + 0.4 * math.sin(frame / 5 + block))
            clock.ms(1000 / 60)
            start = time.perf_counter()
            heights = bars.step()
            paint(Look(State.RECORDING, hover=False, size=SIZES[State.RECORDING], heights=heights), w)
            times.append(time.perf_counter() - start)
    finally:
        AppKit.NSGraphicsContext.restoreGraphicsState()
    assert sorted(times)[len(times) // 2] * 1000 < MAIN_BUDGET_MS / 2
    assert max(times) * 1000 < 2 * MAIN_BUDGET_MS


def test_the_bars_are_drawn_at_their_opacity() -> None:
    lit = render(Look(State.RECORDING, hover=False, size=SIZES[State.RECORDING], heights=HEIGHTS))
    dim = render(Look(State.RECORDING, hover=False, size=SIZES[State.RECORDING], heights=HEIGHTS, bar_alpha=0.35))
    row = round((CANVAS[1] - PILL_BOTTOM_PT - SIZES[State.RECORDING][1] / 2) * SCALE)
    column = round((CANVAS[0] / 2 - 3) * SCALE)  # The middle of bar 4, 3 pt left of the centre gap.
    assert dim.colorAtX_y_(column, row).redComponent() < lit.colorAtX_y_(column, row).redComponent()


@screen
@pytest.mark.usefixtures("terminal_app")
def test_on_screen_a_frame_stays_inside_the_main_threads_budget() -> None:
    """Measure while recording, which is the busiest state."""
    pill = Pill()
    try:
        from_worker(lambda: pill.show(State.RECORDING))
        spin(0.15)
        times = []
        for _ in range(60):
            pill.level(0.6)
            start = time.perf_counter()
            pill._update()
            times.append(time.perf_counter() - start)
        assert sorted(times)[len(times) // 2] * 1000 < MAIN_BUDGET_MS
        assert max(times) * 1000 < 2 * MAIN_BUDGET_MS
    finally:
        pill.close()


@screen
@pytest.mark.usefixtures("terminal_app")
def test_copied_rests_by_itself_with_no_frame_timer_and_a_new_state_cancels_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # Use a short hold, because the test waits on the real run loop.
    monkeypatch.setitem(pill_logic.HOLDS, State.COPIED, 0.4)
    pill = Pill()
    try:
        from_worker(lambda: pill.show(State.COPIED))
        spin(0.25)
        assert pill.state is State.COPIED
        assert pill._timer is None
        spin(0.3)
        assert pill.state is State.REST
        assert pill._wake is None
        from_worker(lambda: pill.show(State.COPIED))
        spin(0.1)
        from_worker(lambda: pill.show(State.RECORDING))  # The next key-down.
        spin(0.5)
        assert pill.state is State.RECORDING
    finally:
        pill.close()


@screen
@pytest.mark.usefixtures("terminal_app")
def test_the_shown_window_is_on_screen_on_every_space_as_a_ui_element_app() -> None:
    pill = Pill()
    try:
        spin(0.2)
        # The window is in the on-screen list.
        assert window_info(pill)[Quartz.kCGWindowLayer] == AppKit.NSScreenSaverWindowLevel
        assert pill.window.collectionBehavior() == behaviour_mask(PANEL_BEHAVIOURS)
        assert pill.window.isOnActiveSpace()
        app = AppKit.NSApplication.sharedApplication()
        # The accessory policy is needed to show over full-screen apps.
        assert app.activationPolicy() == AppKit.NSApplicationActivationPolicyAccessory
        assert not pill.window.canHide()
    finally:
        pill.close()


LEAVES_POLICY = """
import AppKit
from secretarybird.pill.view import Pill

app = AppKit.NSApplication.sharedApplication()
before = app.activationPolicy()  # a fresh, unbundled process: Prohibited
pill = Pill()
print(before == AppKit.NSApplicationActivationPolicyProhibited, app.activationPolicy() == before, flush=True)
pill.close()
"""


@screen
def test_the_pill_leaves_the_activation_policy_to_its_caller() -> None:
    """Run in a fresh process, so that the policy is the default and not one another test set."""
    result = subprocess.run(
        [sys.executable, "-c", LEAVES_POLICY], capture_output=True, text=True, timeout=10, check=True
    )
    assert result.stdout == "True True\n"


@screen
@pytest.mark.usefixtures("terminal_app")
def test_an_error_on_the_main_thread_hides_the_pill_and_reaches_the_caller() -> None:
    pill = Pill()
    try:

        def broken(_state: State) -> None:
            raise RuntimeError("drawing failed")

        pill.on_state = broken
        from_worker(lambda: pill.show(State.RECORDING))
        spin(0.1)
        assert not pill.window.isVisible()
        with pytest.raises(RuntimeError, match="drawing failed"):
            pill.show(State.REST)
    finally:
        pill.close()


class SBUnshownPanel(AppKit.NSPanel):
    def orderFrontRegardless(self) -> None:
        pass


def unshown_panel() -> Any:
    """Make a pill panel that never reaches the screen."""
    style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
    return SBUnshownPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        ((0, 0), REST_WINDOW), style, AppKit.NSBackingStoreBuffered, False
    )


@pytest.fixture
def unshown(monkeypatch: pytest.MonkeyPatch) -> Iterator[Pill]:
    monkeypatch.setattr(view, "make_panel", unshown_panel)
    pill = Pill(screens=main_display_only, pointer_at=pointer_on_main)
    yield pill
    pill.close()


MIC = "MacBook Pro Microphone"
LONG_MIC = "Sam\u2019s AirPods Pro \u2013 Find My"


def settled() -> None:
    """Run the main loop until everything the main queue holds now has run. The queue runs in order."""
    ran: list[bool] = []
    AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(lambda: ran.append(True))
    assert wait_until(lambda: ran, WINDOW_LIMIT_S)


def tagged(pill: Pill, *calls: Callable[[], None]) -> list[str | None]:
    """Return the tag's words after each call, or None while the tag is hidden."""
    seen = []
    for call in calls:
        call()
        settled()
        seen.append(None if pill.tag.isHidden() else str(pill.tag.text.string()))
    return seen


def test_the_tag_names_the_microphone_while_recording_and_transcribing_only(unshown: Pill) -> None:
    pill = unshown
    assert tagged(
        pill,
        lambda: pill.show(State.STARTING),
        lambda: pill.microphone(MIC),
        lambda: pill.show(State.RECORDING),
        lambda: pill.show(State.TRANSCRIBING),
        lambda: pill.show(State.COPIED),
        lambda: pill.show(State.REST),
    ) == [None, MIC, MIC, MIC, None, None]


def test_the_next_dictation_never_shows_the_last_ones_microphone(unshown: Pill) -> None:
    pill = unshown
    tagged(pill, lambda: pill.microphone(MIC), lambda: pill.show(State.RECORDING), lambda: pill.show(State.REST))
    assert tagged(pill, lambda: pill.show(State.STARTING), lambda: pill.show(State.RECORDING)) == [None, None]
    assert tagged(pill, lambda: pill.microphone(LONG_MIC)) == [LONG_MIC]


def test_an_unknown_microphone_shows_no_tag(unshown: Pill) -> None:
    pill = unshown
    calls = (lambda: pill.show(State.STARTING), lambda: pill.microphone(""), lambda: pill.show(State.RECORDING))
    assert tagged(pill, *calls) == [None, None, None]


def test_the_tag_sits_centred_just_above_the_pill(unshown: Pill) -> None:
    pill = unshown
    tagged(pill, lambda: pill.microphone(MIC), lambda: pill.show(State.RECORDING))
    spin(0.2)  # Wait for the pill's grow from rest, which the tag follows.
    frame, stage = pill.tag.frame(), pill.stage.frame()
    assert frame.origin.x + frame.size.width / 2 == stage.size.width / 2
    assert frame.origin.y == PILL_BOTTOM_PT + SIZES[State.RECORDING][1] + view.TAG_GAP
    assert pill.tag_glass.frame() == frame


def test_a_long_name_is_cut_with_an_ellipsis_at_the_tags_widest() -> None:
    short, long = view.tag_text(MIC), view.tag_text(LONG_MIC)
    assert view.tag_width(short) < view.TAG_MAX_W
    assert view.tag_width(long) == view.TAG_MAX_W
    style = long.attribute_atIndex_effectiveRange_(AppKit.NSParagraphStyleAttributeName, 0, None)[0]
    assert style.lineBreakMode() == AppKit.NSLineBreakByTruncatingTail


def test_a_failing_tag_turns_the_pill_off_without_raising_into_the_dictation(
    unshown: Pill, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(name: str) -> Any:
        raise RuntimeError(f"cannot draw {name}")

    monkeypatch.setattr(view, "tag_text", broken)
    guarded = Guarded(unshown)
    guarded.show(State.STARTING)
    guarded.microphone(MIC)
    settled()
    guarded.show(State.RECORDING)
    assert guarded.off
