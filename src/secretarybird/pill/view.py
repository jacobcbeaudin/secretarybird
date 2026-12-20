"""Draw the on-screen pill in a borderless, non-activating panel at the bottom centre of a display."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import AppKit

from secretarybird.indicator import DrawSlot, Mark, NoticeKind, State
from secretarybird.macos import timers
from secretarybird.pill.hover import Point, Rect, Screen, screen_at
from secretarybird.pill.shape import (
    ANNOUNCEMENTS,
    BAR_COUNT,
    LABELS,
    RING_DELAY_S,
    SIZES,
    SLOW_SIZE,
    Bars,
    Display,
    Motion,
    Shown,
    Size,
    is_slow,
    ring_alpha,
    size_for,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


REST_WINDOW: Size = (120.0, 72.0)
STAGE: Size = (512.0, 614.0)  # The window's size while active. It is a clear stage with the same bottom centre.
PILL_BOTTOM_PT = 14.0  # The pill's distance above the window's bottom edge.
FRAME_S = 1 / 60
LIVE = (State.RECORDING, State.TROUBLE)  # These redraw every frame, as does Transcribing once it is slow.
PANEL_LEVEL = "NSScreenSaverWindowLevel"  # The status and floating levels sit below full-screen apps.
PANEL_BEHAVIOURS = (  # NSWindowCollectionBehavior names that let the panel float over full-screen apps.
    "CanJoinAllSpaces",
    "CanJoinAllApplications",  # Join other apps' full-screen Spaces too.
    "Stationary",
    "FullScreenAuxiliary",
    "IgnoresCycle",
)

GLASS = (18 / 255, 18 / 255, 22 / 255)  # Near black, drawn over a blur.
GLASS_ALPHA, TROUBLE_GLASS_ALPHA, REST_GLASS_ALPHA = 0.80, 0.86, 0.80
OPAQUE = 1.0  # Used under Reduce Transparency.
EDGE_ALPHA = 0.36  # Reaches 3:1 contrast on black, which 0.35 does not.
EDGE_PT = 1.0
# The resting rim has a dark hairline outside and a light edge inside, so one of them reaches 3:1 contrast on any
# grey. test_pill_view checks this.
REST_EDGE_ALPHA = 0.70
REST_HAIRLINE_ALPHA, HAIRLINE_PT = 0.60, 1.0
CONTRAST_EDGE_ALPHA = 0.85  # Used under Increase Contrast.
SHINE_ALPHA = 0.18  # Drawn along the top inside edge.
SHADOW_ALPHA, SHADOW_BLUR_PT, SHADOW_DROP_PT = 0.28, 26.0, 10.0
WHITE = (1.0, 1.0, 1.0)
# #FF7A45, used only for the voice bars and trouble. The windows use ui.design.SIGNAL instead.
SIGNAL = (1.0, 0x7A / 255, 0x45 / 255)
TROUBLE_EDGE_PT = 1.5
TROUBLE_WORDS = "No text"
COPIED_WORDS, COPIED_KEY = "Copied", "⌘V"

BAR_WIDTH, BAR_GAP = 3.0, 3.0
BAR_LOW, BAR_HIGH = 3.0, 18.0
DIM_ALPHA = 0.36  # The opacity of the collapsed bars while transcribing.
STARTING_ALPHA = 0.24  # The opacity of the Starting dots, shown while the key is down and the microphone is not live.
RELEASE_BAR_HEIGHT_PT = 4.0  # The height of the even row of bars after the key is released.
ICON_PT, ICON_GRID = 14.0, 16.0  # Icons use a 16-unit grid scaled to 14 points.
RING_TRACK_ALPHA, RING_ARC_DEG, RING_TURN_S = 0.25, 90.0, 0.8
RING_GAP = 10.0  # The gap between the bars and the ring.
LABEL_GAP = 6.0  # The gap between the icon, the words and the key cap.
TEXT_PT, KEY_PT = 12.0, 11.0
KEY_CAP_ALPHA, KEY_CAP_PAD, KEY_CAP_RADIUS = 0.14, (6.0, 2.0), 5.0
DETAIL_RGB = (0xC9 / 255, 0xC9 / 255, 0xD0 / 255)  # The colour of secondary text.
# Sizes for the microphone tag above the pill.
TAG_PT, TAG_H, TAG_PAD, TAG_MAX_W, TAG_GAP = 11.0, 20.0, 9.0, 160.0, 6.0
TAGGED = (State.RECORDING, State.TRANSCRIBING)

ICONS: dict[str, tuple[float, tuple[tuple[str, tuple[float, ...]], ...]]] = {
    # Each icon is a line width, then shapes on the grid with y running down. A box is (x, y, w, h, r), an arc is
    # (cx, cy, r, start, end), and a line or a poly is a list of points.
    "microphone": (1.5, (("box", (5.5, 1.5, 5, 8, 2.5)), ("arc", (8, 7.5, 5, 180, 0)), ("line", (8, 12.5, 8, 14.5)))),
    "clipboard": (1.5, (("box", (3, 3, 10, 11.5, 2)), ("box", (6, 1.5, 4, 3, 1)))),
    "warning": (
        1.6,
        (("poly", (8, 2.2, 14.2, 13.2, 1.8, 13.2)), ("line", (8, 6.5, 8, 9.7)), ("line", (8, 11.6, 8, 11.8))),
    ),
}


@dataclass(frozen=True)
class Look:
    state: State
    hover: bool
    size: Size
    heights: Sequence[float]
    ring_deg: float = 0.0
    ring: float = 0.0  # The ring's opacity.
    display: Display = field(default_factory=Display)
    starting: bool = False  # Draw the Starting form until the first audio frame arrives.
    bar_alpha: float = 1.0  # Below 1 only under Reduce Motion.


def _colour(rgb: tuple[float, float, float], alpha: float = 1.0) -> Any:
    return AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*rgb, alpha)


def _box(x: float, y: float, w: float, h: float, r: float | None = None) -> Any:
    """Return a rounded rectangle, which is a capsule unless a radius is given."""
    r = min(w, h) / 2 if r is None else r
    return AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(((x, y), (w, h)), r, r)


def _icon(name: str, x: float, top: float, colour: Any) -> None:
    """Stroke an icon from ICONS with its top-left corner at (x, top)."""
    line, shapes = ICONS[name]
    path = AppKit.NSBezierPath.bezierPath()
    for shape, n in shapes:
        if shape == "box":
            path.appendBezierPath_(_box(*n))
        elif shape == "arc":
            arc = AppKit.NSBezierPath.bezierPath()
            arc.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_clockwise_(n[:2], n[2], n[3], n[4], True)
            path.appendBezierPath_(arc)
        else:
            path.moveToPoint_(n[:2])
            for i in range(2, len(n), 2):
                path.lineToPoint_(n[i : i + 2])
            if shape == "poly":
                path.closePath()
    move = AppKit.NSAffineTransform.transform()
    move.translateXBy_yBy_(x, top)
    move.scaleXBy_yBy_(ICON_PT / ICON_GRID, -ICON_PT / ICON_GRID)  # The grid runs down and the view up.
    path.transformUsingAffineTransform_(move)
    path.setLineWidth_(line * ICON_PT / ICON_GRID)
    path.setLineCapStyle_(AppKit.NSLineCapStyleRound)
    path.setLineJoinStyle_(AppKit.NSLineJoinStyleRound)
    colour.set()
    path.stroke()


def _ring(x: float, cy: float, turn_deg: float, alpha: float) -> None:
    r, line = ICON_PT * 6 / ICON_GRID, ICON_PT * 2 / ICON_GRID
    track = AppKit.NSBezierPath.bezierPathWithOvalInRect_(((x + ICON_PT / 2 - r, cy - r), (2 * r, 2 * r)))
    arc = AppKit.NSBezierPath.bezierPath()
    arc.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_clockwise_(
        (x + ICON_PT / 2, cy),
        r,
        -turn_deg,
        -turn_deg - RING_ARC_DEG,
        True,
    )
    for path, colour in ((track, _colour(WHITE, RING_TRACK_ALPHA * alpha)), (arc, _colour(WHITE, alpha))):
        path.setLineWidth_(line)
        path.setLineCapStyle_(AppKit.NSLineCapStyleRound)
        colour.set()
        path.stroke()


def _text(words: str, font: Any) -> Any:
    attributes = {AppKit.NSFontAttributeName: font, AppKit.NSForegroundColorAttributeName: _colour(WHITE)}
    return AppKit.NSAttributedString.alloc().initWithString_attributes_(words, attributes)


def _label(centre: tuple[float, float], icon: str, rgb: tuple[float, float, float], words: str, key: str = "") -> None:
    """Draw an icon, words and an optional key cap in a row, centred on `centre`."""
    cx, cy = centre
    label = _text(words, AppKit.NSFont.systemFontOfSize_weight_(TEXT_PT, AppKit.NSFontWeightMedium))
    cap = _text(key, AppKit.NSFont.monospacedSystemFontOfSize_weight_(KEY_PT, AppKit.NSFontWeightRegular))
    cap_w = cap.size().width + 2 * KEY_CAP_PAD[0] if key else -LABEL_GAP
    x = cx - (ICON_PT + LABEL_GAP + label.size().width + LABEL_GAP + cap_w) / 2
    _icon(icon, x, cy + ICON_PT / 2, _colour(rgb))
    x += ICON_PT + LABEL_GAP
    label.drawAtPoint_((x, cy - label.size().height / 2))
    x += label.size().width + LABEL_GAP
    if key:
        cap_h = cap.size().height + 2 * KEY_CAP_PAD[1]
        _colour(WHITE, KEY_CAP_ALPHA).set()
        _box(x, cy - cap_h / 2, cap_w, cap_h, KEY_CAP_RADIUS).fill()
        cap.drawAtPoint_((x + KEY_CAP_PAD[0], cy - cap.size().height / 2))


def _inset(x: float, y: float, w: float, h: float, by: float) -> Any:
    """Return the capsule shrunk by `by` on every side."""
    return _box(x + by, y + by, w - 2 * by, h - 2 * by)


def _stroke(path: Any, width: float, colour: Any) -> None:
    path.setLineWidth_(width)
    colour.set()
    path.stroke()


def _bars(heights: Sequence[float], left: float, cy: float, colour: Any) -> None:
    colour.set()
    for i, height in enumerate(heights):
        h = BAR_LOW + (BAR_HIGH - BAR_LOW) * height
        _box(left + i * (BAR_WIDTH + BAR_GAP), cy - h / 2, BAR_WIDTH, h).fill()


def _dots(left: float, cy: float, colour: Any) -> None:
    """Draw the Starting form, which shows round dots where the bars will be."""
    colour.set()
    for i in range(BAR_COUNT):
        x = left + i * (BAR_WIDTH + BAR_GAP)
        AppKit.NSBezierPath.bezierPathWithOvalInRect_(((x, cy - BAR_WIDTH / 2), (BAR_WIDTH, BAR_WIDTH))).fill()


def _row(left: float, cy: float, colour: Any) -> None:
    """Draw the bars collapsed into a row, as they look once the key is released."""
    colour.set()
    for i in range(BAR_COUNT):
        _box(left + i * (BAR_WIDTH + BAR_GAP), cy - RELEASE_BAR_HEIGHT_PT / 2, BAR_WIDTH, RELEASE_BAR_HEIGHT_PT).fill()


def paint(look: Look, width: float) -> None:
    """Draw the pill centred in a view of this width."""
    w, h = look.size
    x, y, cx, cy = (width - w) / 2, PILL_BOTTOM_PT, width / 2, PILL_BOTTOM_PT + h / 2
    plain, trouble = look.state is State.REST and not look.hover, look.state is State.TROUBLE
    shown = look.display
    AppKit.NSGraphicsContext.saveGraphicsState()
    if not plain:
        shadow = AppKit.NSShadow.alloc().init()
        # A negative offset moves the shadow down, because the view is not flipped.
        shadow.setShadowOffset_((0, -SHADOW_DROP_PT))
        shadow.setShadowBlurRadius_(SHADOW_BLUR_PT)
        shadow.setShadowColor_(_colour((0, 0, 0), SHADOW_ALPHA))
        shadow.set()
    fill = REST_GLASS_ALPHA if plain else TROUBLE_GLASS_ALPHA if trouble else GLASS_ALPHA
    _colour(GLASS, OPAQUE if shown.reduce_transparency else fill).set()
    _box(x, y, w, h).fill()
    AppKit.NSGraphicsContext.restoreGraphicsState()
    AppKit.NSGraphicsContext.saveGraphicsState()
    _box(x, y, w, h).addClip()
    if not plain and not trouble:  # Draw a crescent of shine along the top.
        shine = _box(x, y, w, h)
        shine.appendBezierPath_(_box(x, y - EDGE_PT, w, h))
        shine.setWindingRule_(AppKit.NSWindingRuleEvenOdd)
        _colour(WHITE, SHINE_ALPHA).set()
        shine.fill()
    inset = 0.0
    if plain:  # Draw the hairline outermost and the light edge inside it.
        inset = HAIRLINE_PT
        _stroke(_inset(x, y, w, h, HAIRLINE_PT / 2), HAIRLINE_PT, _colour((0.0, 0.0, 0.0), REST_HAIRLINE_ALPHA))
    edge = TROUBLE_EDGE_PT if trouble else EDGE_PT
    light = CONTRAST_EDGE_ALPHA if shown.increase_contrast else REST_EDGE_ALPHA if plain else EDGE_ALPHA
    _stroke(_inset(x, y, w, h, inset + edge / 2), edge, _colour(SIGNAL) if trouble else _colour(WHITE, light))
    _content(look, cx, cy)
    AppKit.NSGraphicsContext.restoreGraphicsState()


def _content(look: Look, cx: float, cy: float) -> None:
    """Draw the pill's content for its state, centred on (cx, cy)."""
    span = BAR_COUNT * BAR_WIDTH + (BAR_COUNT - 1) * BAR_GAP
    if look.state is State.REST and look.hover:
        _icon("microphone", cx - ICON_PT / 2, cy + ICON_PT / 2, _colour(WHITE))
    elif look.state is State.RECORDING and look.starting:
        _dots(cx - span / 2, cy, _colour(WHITE, STARTING_ALPHA))
    elif look.state is State.RECORDING:
        _bars(look.heights, cx - span / 2, cy, _colour(SIGNAL, look.bar_alpha))
    elif look.state is State.TRANSCRIBING:  # The row moves left as the pill grows to fit the ring.
        narrow, wide = SIZES[State.TRANSCRIBING][0], SLOW_SIZE[0]
        grown = min(max((look.size[0] - narrow) / (wide - narrow), 0.0), 1.0)
        left = cx - (span + grown * (RING_GAP + ICON_PT)) / 2
        _row(left, cy, _colour(WHITE, DIM_ALPHA))
        if look.ring > 0:
            _ring(left + span + RING_GAP, cy, look.ring_deg, look.ring)
    elif look.state is State.COPIED:
        _label((cx, cy), "clipboard", WHITE, COPIED_WORDS, COPIED_KEY)
    elif look.state is State.TROUBLE:
        _label((cx, cy), "warning", SIGNAL, TROUBLE_WORDS)


def tag_text(name: str) -> Any:
    """Return the microphone's name as text whose tail is truncated with "…" when it is too long."""
    style = AppKit.NSMutableParagraphStyle.alloc().init()
    style.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
    attributes = {
        AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(TAG_PT, AppKit.NSFontWeightRegular),
        AppKit.NSForegroundColorAttributeName: _colour(DETAIL_RGB),
        AppKit.NSParagraphStyleAttributeName: style,
    }
    return AppKit.NSAttributedString.alloc().initWithString_attributes_(name, attributes)


def tag_width(text: Any) -> float:
    return float(min(math.ceil(text.size().width) + 2 * TAG_PAD, TAG_MAX_W))


def tag_frame(stage_w: float, pill_h: float, w: float) -> tuple[tuple[float, float], tuple[float, float]]:
    """Return the tag's frame in the stage, centred just above the pill."""
    return ((stage_w - w) / 2, PILL_BOTTOM_PT + pill_h + TAG_GAP), (w, TAG_H)


def paint_tag(text: Any, w: float, shown: Display) -> None:
    """Draw the tag in a (w, TAG_H) view as a quieter capsule with the pill's glass and rim."""
    _colour(GLASS, OPAQUE if shown.reduce_transparency else GLASS_ALPHA).set()
    _box(0, 0, w, TAG_H).fill()
    light = CONTRAST_EDGE_ALPHA if shown.increase_contrast else EDGE_ALPHA
    _stroke(_inset(0, 0, w, TAG_H, EDGE_PT / 2), EDGE_PT, _colour(WHITE, light))
    h = text.size().height
    text.drawInRect_(((TAG_PAD, (TAG_H - h) / 2), (w - 2 * TAG_PAD, h)))


class SBTagView(AppKit.NSView):
    """Show the microphone tag by drawing `text` through `guard`."""

    def drawRect_(self, _dirty: object) -> None:
        self.guard(lambda: paint_tag(self.text, self.bounds().size.width, self.display))


class SBPillView(AppKit.NSView):
    """Draw `look` through `guard`, then call `drawn` if it is set."""

    def drawRect_(self, _dirty: object) -> None:
        self.guard(lambda: paint(self.look, self.bounds().size.width))
        if (drawn := getattr(self, "drawn", None)) is not None:
            self.guard(lambda: drawn(self.look))


def behaviour_mask(names: Sequence[str]) -> int:
    mask = 0
    for name in names:
        mask |= int(getattr(AppKit, f"NSWindowCollectionBehavior{name}"))
    return mask


GLASS_STYLE_REGULAR = 0  # NSGlassEffectViewStyleRegular
GLASS_TINT_ALPHA = 0.6


def glass_effect_class() -> Any:
    """Return NSGlassEffectView where AppKit has it (macOS 26), or None otherwise."""
    return getattr(AppKit, "NSGlassEffectView", None)


def glass_backdrop(radius: float, display: Display) -> Any:
    """Return dark-tinted glass on macOS 26, or the HUD blur on earlier versions.

    Never put text straight onto this backdrop. Draw the GLASS fill over it first.
    """
    glass_class = glass_effect_class()
    if glass_class is not None:
        made = glass_class.alloc().initWithFrame_(((0.0, 0.0), (0.0, 0.0)))
        made.setStyle_(GLASS_STYLE_REGULAR)
        made.setCornerRadius_(radius)
        made.setTintColor_(_colour(GLASS, GLASS_TINT_ALPHA))
    else:
        made = AppKit.NSVisualEffectView.alloc().initWithFrame_(((0.0, 0.0), (0.0, 0.0)))
        made.setMaterial_(AppKit.NSVisualEffectMaterialHUDWindow)
        made.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
        made.setState_(AppKit.NSVisualEffectStateActive)
    made.setWantsLayer_(True)
    layer = made.layer()
    layer.setCornerRadius_(radius)
    layer.setMasksToBounds_(True)
    layer.setBorderWidth_(EDGE_PT if display.increase_contrast else 0.0)
    layer.setBorderColor_(AppKit.NSColor.separatorColor().CGColor())
    return made


def make_panel() -> Any:
    """Make a clear, non-activating panel that sits above everything on every Space and ignores the mouse.

    The panel is not shown yet.
    """
    style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
    panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        ((0, 0), REST_WINDOW),
        style,
        AppKit.NSBackingStoreBuffered,
        False,
    )
    panel.setLevel_(getattr(AppKit, PANEL_LEVEL))
    panel.setCollectionBehavior_(behaviour_mask(PANEL_BEHAVIOURS))
    panel.setOpaque_(False)
    panel.setBackgroundColor_(AppKit.NSColor.clearColor())
    panel.setHasShadow_(False)  # The pill draws its own shadow.
    panel.setIgnoresMouseEvents_(True)  # Clicks pass through unless hover turns this off.
    panel.setHidesOnDeactivate_(False)  # The app is always inactive.
    panel.setCanHide_(False)  # The panel stays when the app is hidden.
    panel.setAnimationBehavior_(AppKit.NSWindowAnimationBehaviorNone)
    return panel


def display() -> Display:
    workspace = AppKit.NSWorkspace.sharedWorkspace()
    return Display(
        reduce_motion=bool(workspace.accessibilityDisplayShouldReduceMotion()),
        reduce_transparency=bool(workspace.accessibilityDisplayShouldReduceTransparency()),
        increase_contrast=bool(workspace.accessibilityDisplayShouldIncreaseContrast()),
    )


DISPLAY_CHANGED = "NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification"


def _rect(r: Any) -> Rect:
    return float(r.origin.x), float(r.origin.y), float(r.size.width), float(r.size.height)


def screens() -> list[Screen]:
    """Return every display's frame and visible frame, with the main display first."""
    return [(_rect(screen.frame()), _rect(screen.visibleFrame())) for screen in AppKit.NSScreen.screens()]


def pointer_at() -> Point:
    """Return the pointer's position in screen points. This needs no permission."""
    at = AppKit.NSEvent.mouseLocation()
    return float(at.x), float(at.y)


def announce(words: str) -> None:
    """Ask VoiceOver to speak `words` now. Call this on the main thread."""
    AppKit.NSAccessibilityPostNotificationWithUserInfo(
        AppKit.NSApp(),
        AppKit.NSAccessibilityAnnouncementRequestedNotification,
        {
            AppKit.NSAccessibilityAnnouncementKey: words,
            AppKit.NSAccessibilityPriorityKey: AppKit.NSAccessibilityPriorityHigh,
        },
    )


class Pill:
    """Show the on-screen pill, which is an `Indicator`.

    Make it on the main thread. The caller sets the activation policy.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        display: Callable[[], Display] = display,
        announce: Callable[[str], None] = announce,
        screens: Callable[[], Sequence[Screen]] = screens,
        pointer_at: Callable[[], Point] = pointer_at,
        *,
        slot: DrawSlot | None = None,
    ) -> None:
        self._clock, self._shown, self._display = clock, Shown(clock), display
        self._bars = Bars(clock, lambda: display().reduce_motion)
        self.announce, self.screens, self._pointer_at = announce, screens, pointer_at
        self._on: Rect | None = None  # The frame of the pill's display, or None for the main display.
        self._listed: Sequence[Screen] = ()
        self._starting = False
        self._device = ""  # The microphone's name, which appears only on screen.
        self._watch: Any = None  # The observer for display settings.
        self._arranged: Any = None  # The observer for the list of displays.
        self._motion = Motion(SIZES[State.REST], clock, lambda: display().reduce_motion)
        self._heights, self._holds = [0.0] * BAR_COUNT, set[str]()
        self._failed: Exception | None = None
        self._timer: timers.Timer | None = None  # The frame timer.
        # Without a frame timer, this fires at the next change that happens by itself.
        self._wake: timers.Timer | None = None
        self.state, self.hover = State.REST, False
        self.on_state: Callable[[State], None] = lambda _state: None
        self.on_notice: Callable[[str, str, NoticeKind], None] = lambda _title, _detail, _kind: None
        self.on_microphone: Callable[[], None] = lambda: None  # The microphone is open.
        self.window = make_panel()
        self.stage = self.window.contentView()
        self.blur = AppKit.NSVisualEffectView.alloc().initWithFrame_(((0, 0), (0, 0)))
        self.blur.setMaterial_(AppKit.NSVisualEffectMaterialHUDWindow)
        self.blur.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
        self.blur.setState_(AppKit.NSVisualEffectStateActive)
        self.view = SBPillView.alloc().initWithFrame_(self.stage.bounds())
        self.view.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        self.view.guard = self._guard
        self.slot = slot or DrawSlot()
        self.view.drawn = self._drawn
        self.view.setAccessibilityElement_(True)
        self.view.setAccessibilityRole_(AppKit.NSAccessibilityImageRole)
        self.view.setAccessibilityLabel_(LABELS[State.REST])
        self.tag = SBTagView.alloc().initWithFrame_(((0, 0), (0, TAG_H)))
        self.tag.guard, self.tag.text, self.tag.display = self._guard, tag_text(""), Display()
        self.tag.setAccessibilityElement_(True)
        self.tag.setAccessibilityRole_(AppKit.NSAccessibilityStaticTextRole)
        self.tag_glass = glass_backdrop(TAG_H / 2, display())
        for view in (self.blur, self.view, self.tag_glass, self.tag):
            self.stage.addSubview_(view)
        centre = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
        self._watch = centre.addObserverForName_object_queue_usingBlock_(
            getattr(AppKit, DISPLAY_CHANGED, DISPLAY_CHANGED),
            None,
            AppKit.NSOperationQueue.mainQueue(),
            lambda _note: self._guard(self._update),
        )
        # At rest nothing else runs `_update`, so a pill that found no display would keep its old frame.
        self._arranged = AppKit.NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
            AppKit.NSApplicationDidChangeScreenParametersNotification,
            None,
            AppKit.NSOperationQueue.mainQueue(),
            lambda _note: self._guard(self._update),
        )
        self._update()
        self.window.orderFrontRegardless()  # Show the window without activating the app.

    # The `Indicator` methods below may be called from any thread.

    def show(self, state: State) -> None:
        """Show `state`. STARTING is drawn as a form of RECORDING, and `on_state` receives RECORDING."""
        self._check()
        if state is State.RECORDING:  # Reset here, not on the main thread, so that no later level is lost.
            self._bars.reset()
        if state is State.STARTING:
            self.on_main(lambda: self._ask(State.RECORDING, starting=True))
        else:
            self.on_main(lambda: self._ask(state))

    def level(self, value: float) -> None:
        self._check()
        self._bars.feed(value)

    def notice(self, title: str, detail: str, kind: NoticeKind = NoticeKind.TROUBLE) -> None:
        self._check()
        self.on_main(lambda: self.on_notice(title, detail, kind))

    def microphone(self, name: str) -> None:
        self._check()
        self.on_main(lambda: self._opened(name))

    def on_main(self, work: Callable[[], None]) -> None:
        """Run `work` on the main thread, in order and guarded. Call this from any thread."""
        AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(lambda: self._guard(work))

    # The methods below serve hover, the hint and the notice. Call them on the main thread only.

    def pill_rect(self) -> tuple[float, float, float, float]:
        """Return the pill's rectangle as drawn now, in screen points."""
        frame, (w, h) = self.window.frame(), self._motion.size()
        return (float(frame.origin.x + (frame.size.width - w) / 2), float(frame.origin.y + PILL_BOTTOM_PT), w, h)

    def screen(self) -> Screen | None:
        """Return the pill's display, or the main display if it is not listed, or None if none was ever listed."""
        # While displays change, macOS can list none for a moment, so keep the last list.
        listed = self._listed = self.screens() or self._listed
        if not listed:
            return None
        return next((each for each in listed if each[0] == self._on), listed[0])

    def screen_frame(self) -> Rect | None:
        """Return the whole frame of the pill's screen, or None if no display was ever listed."""
        on = self.screen()
        return None if on is None else on[0]

    def set_hover(self, on: bool) -> None:
        self.hover = on
        self._update()

    def hold_stage(self, holder: str, on: bool) -> None:
        """Keep the window at its active size while any holder wants it."""
        (self._holds.add if on else self._holds.discard)(holder)
        self._update()

    def set_click_through(self, on: bool) -> None:
        self.window.setIgnoresMouseEvents_(on)

    def close(self) -> None:
        for timer in (self._timer, self._wake):
            if timer is not None:
                timer.cancel()
        self._timer = self._wake = None
        if self._watch is not None:
            AppKit.NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(self._watch)
            self._watch = None
        if self._arranged is not None:
            AppKit.NSNotificationCenter.defaultCenter().removeObserver_(self._arranged)
            self._arranged = None
        self.window.orderOut_(None)

    # The methods below run on the main thread.

    def _drawn(self, look: Look) -> None:
        """Record a Starting or Transcribing draw in the slot."""
        if look.starting:
            self.slot.drawn(Mark.DOWN)
        elif look.state is State.TRANSCRIBING:
            self.slot.drawn(Mark.RELEASE)

    def _check(self) -> None:
        if self._failed is not None:
            raise RuntimeError(f"the pill failed on the main thread: {self._failed!r}") from self._failed

    def _guard(self, work: Callable[[], None]) -> None:
        if self._failed is None:
            try:
                work()
            except Exception as error:  # `_check` raises it at the loop's next call.
                self._failed = error
                self.close()

    def _opened(self, name: str) -> None:
        self._name(name)
        self.on_microphone()

    def _name(self, name: str) -> None:
        self._device = name
        self._update()

    def _ask(self, state: State, *, starting: bool = False) -> None:
        self._starting = starting
        if starting:  # The name arrives once the microphone opens.
            self._device = ""
        self._shown.ask(state)
        self._update()

    def _update(self) -> None:
        state = self._shown.current()
        if state is not self.state:
            self._enter(state)
        released = self._clock() - self._shown.since() if state is State.TRANSCRIBING else 0.0
        slow = state is State.TRANSCRIBING and is_slow(released)
        if (target := size_for(state, hover=self.hover, slow=slow)) != self._motion.target:
            self._motion.go(target)
        if state is State.RECORDING and not self._starting:
            self._heights = self._bars.step()
        moving, (w, h) = self._motion.moving, self._motion.size()
        self._place(active=state is not State.REST or bool(self._holds) or moving)
        turn = (self._clock() % RING_TURN_S) / RING_TURN_S * 360
        shown = self._display()
        ring = ring_alpha(released, reduce_motion=shown.reduce_motion) if slow else 0.0
        starting = self._starting and state is State.RECORDING
        label = LABELS[State.STARTING] if starting else LABELS[state]
        if self.view.accessibilityLabel() != label:
            self.view.setAccessibilityLabel_(label)
        alpha = self._bars.alpha
        self.view.look = Look(state, self.hover, (w, h), self._heights, turn, ring, shown, starting, alpha)
        self.view.setNeedsDisplay_(True)
        self.blur.setHidden_(shown.reduce_transparency or (state is State.REST and not self.hover))
        self.blur.setFrame_((((self.stage.frame().size.width - w) / 2, PILL_BOTTOM_PT), (w, h)))
        mask = AppKit.NSImage.imageWithSize_flipped_drawingHandler_((w, h), False, _fill_capsule)
        self.blur.setMaskImage_(mask)
        self._tag(self._device if state in TAGGED else "", h, shown)
        if (moving or state in LIVE or slow) != (self._timer is not None):
            if self._timer is None:
                self._timer = timers.repeat(FRAME_S, self._frame)
            else:
                self._timer.cancel()
                self._timer = None
        if self._wake is not None:
            self._wake.cancel()
            self._wake = None
        ring_due = RING_DELAY_S - released if state is State.TRANSCRIBING and not slow else math.inf
        if self._timer is None and math.isfinite(left := min(self._shown.left(), ring_due)):
            self._wake = timers.after(left, lambda: self._guard(self._update))

    def _tag(self, name: str, pill_h: float, shown: Display) -> None:
        """Place the microphone tag centred above the pill, or hide it."""
        if self.tag.text.string() != name:
            self.tag.text = tag_text(name)
            self.tag.setAccessibilityLabel_(name)
            self.tag.setNeedsDisplay_(True)
        if self.tag.display != shown:
            self.tag.display = shown
            self.tag.setNeedsDisplay_(True)
        frame = tag_frame(self.stage.frame().size.width, pill_h, tag_width(self.tag.text))
        if _rect(self.tag.frame()) != (*frame[0], *frame[1]):
            self.tag.setFrame_(frame)
            self.tag_glass.setFrame_(frame)
        self.tag.setHidden_(not name)
        self.tag_glass.setHidden_(not name or shown.reduce_transparency)

    def _frame(self) -> bool:
        """Redraw the pill. `_update` cancels the timer itself."""
        self._guard(self._update)
        return False

    def _enter(self, state: State) -> None:
        """Enter a state. When leaving rest, move to the pointer's display."""
        under = screen_at(self._pointer_at(), self.screens()) if self.state is State.REST else None
        if under is not None:
            self._on = under[0]
        self.state = state
        if (words := ANNOUNCEMENTS.get(state)) is not None:
            self.announce(words)
        self.on_state(state)

    def _place(self, *, active: bool) -> None:
        """Size the window in one step, at the usable bottom centre of the pill's display."""
        w, h = STAGE if active else REST_WINDOW
        if (on := self.screen()) is None:  # The window keeps its frame until a display is listed.
            return
        ax, ay, aw, _ = on[1]
        x, y = round(ax + (aw - w) / 2), ay
        frame = self.window.frame()
        if (frame.origin.x, frame.origin.y, frame.size.width, frame.size.height) != (x, y, w, h):
            self.window.setFrame_display_(((x, y), (w, h)), True)


def _fill_capsule(rect: Any) -> bool:
    """Draw the blur's mask, a capsule that fills `rect`."""
    _box(*rect.origin, *rect.size).fill()
    return True
