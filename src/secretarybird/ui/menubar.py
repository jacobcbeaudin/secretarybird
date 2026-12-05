"""Show the menu bar item, a template bird icon for the app's state with a menu rebuilt on each open.

Use this module only on the main thread.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import AppKit

from secretarybird import keys, logs
from secretarybird.audio_devices import SYSTEM_DEFAULT, DeviceKind
from secretarybird.logs import log
from secretarybird.requests import Request, RequestKind, Via
from secretarybird.ui import design as ui_design
from secretarybird.ui import shell

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from secretarybird.audio_devices import Device
    from secretarybird.history import RecentEntry
    from secretarybird.keys import Chord
    from secretarybird.paste import App


RECENT_COUNT = 5
PREVIEW_CHARS = 40
CHOICES = 8  # Number of choices besides the status line.
MINUTE_S = 60
HOUR_S = 60 * MINUTE_S
CLOCK_FORMAT = "%H:%M"  # "16:05"
DAY_FORMAT = "%-d %b %H:%M"  # "24 Nov 16:05"
OTHER_YEAR_FORMAT = "%-d %b %Y %H:%M"
# NSMenuItem subtitles need macOS 14.4.
SUBTITLES = bool(AppKit.NSMenuItem.instancesRespondToSelector_(b"setSubtitle:"))


class Phase(StrEnum):
    """What the app is doing, as the menu bar shows it."""

    READY = "ready"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"
    LOADING = "loading"
    PAUSED = "paused"
    NOT_RUNNING = "not_running"
    KEY_NOT_HEARD = "key_not_heard"
    SECURE_INPUT = "secure_input"
    NEEDS_ACCESSIBILITY = "needs_accessibility"
    NEEDS_MICROPHONE = "needs_microphone"


IN_FLIGHT = frozenset({Phase.RECORDING, Phase.TRANSCRIBING})  # Paste, copy and recent are disabled in these phases.
SET_UP = frozenset({Phase.NEEDS_ACCESSIBILITY, Phase.NEEDS_MICROPHONE})  # A grant is missing in these phases.
# Granting a permission does not fix these phases.
STUCK = frozenset({Phase.NOT_RUNNING, Phase.KEY_NOT_HEARD, Phase.SECURE_INPUT})
ATTENTION = frozenset({*STUCK, *SET_UP})  # These phases show the attention icon and the SIGNAL dot.


@dataclass(frozen=True)
class Status:
    phase: Phase = Phase.LOADING
    key: str = "right_option"  # The key the running loop listens to.
    paused: bool = False  # Pause can be on whatever phase is shown.
    in_flight: bool = False  # A dictation can be in flight under a phase that outranks it, such as KEY_NOT_HEARD.


STATUS_WORDS = {
    Phase.RECORDING: "Recording…",
    Phase.TRANSCRIBING: "Transcribing…",
    Phase.LOADING: shell.Status.LOADING.value,
    Phase.PAUSED: shell.Status.PAUSED.value,
    Phase.NOT_RUNNING: "Not running. Open Secretarybird to see why.",
    Phase.KEY_NOT_HEARD: shell.KEY_NOT_HEARD_LINE,
    Phase.SECURE_INPUT: "Secure input is on in another app: key shortcuts may not work, but holding the key should.",
    Phase.NEEDS_ACCESSIBILITY: "Accessibility is off: words are copied, not pasted",
    Phase.NEEDS_MICROPHONE: "Microphone is off: dictation cannot hear you",
}
TURN_ON = {  # Each of these items opens Permissions.
    Phase.NEEDS_ACCESSIBILITY: "Turn On Accessibility…",
    Phase.NEEDS_MICROPHONE: "Turn On Microphone…",
}


def status_words(status: Status) -> str:
    if status.phase is not Phase.READY:
        return STATUS_WORDS[status.phase]
    return shell.READY_LINE.format(key=keys.name_of(status.key).symbol)


class Dot(StrEnum):
    GREEN = "green"
    GREY = "grey"
    SIGNAL = "signal"


def dot_for(phase: Phase) -> Dot:
    if phase in ATTENTION:
        return Dot.SIGNAL
    return Dot.GREY if phase in {Phase.LOADING, Phase.PAUSED} else Dot.GREEN


def clock_words(moment: datetime, now: datetime) -> str:
    """Return the time as "10:42" today, "Yesterday 16:05", "24 Nov 16:05" or "24 Nov 2025 16:05"."""
    moment, now = moment.astimezone(), now.astimezone()  # A naive time is local.
    if moment.date() == now.date():
        return moment.strftime(CLOCK_FORMAT)
    if moment.date() == now.date() - timedelta(days=1):
        return f"Yesterday {moment.strftime(CLOCK_FORMAT)}"
    return moment.strftime(DAY_FORMAT if moment.year == now.year else OTHER_YEAR_FORMAT)


def age_words(moment: datetime | None, now: datetime) -> str:
    """Return the age as "Just now", "2 min ago" or "3 h ago", then the clock time, or "" when unknown."""
    if moment is None:
        return ""
    seconds = (now.astimezone() - moment.astimezone()).total_seconds()
    if seconds < MINUTE_S:
        return "Just now"
    if seconds < HOUR_S:
        return f"{int(seconds // MINUTE_S)} min ago"
    if moment.astimezone().date() == now.astimezone().date():
        return f"{int(seconds // HOUR_S)} h ago"
    return clock_words(moment, now)


def preview(text: str) -> str:
    """Return the text on one line, cut to PREVIEW_CHARS with an ellipsis."""
    line = " ".join(text.split())
    return line if len(line) <= PREVIEW_CHARS else line[:PREVIEW_CHARS].rstrip() + ui_design.ELLIPSIS


def joined(*parts: str) -> str:
    return ", ".join(part for part in parts if part)


def last_subtitle(entry: RecentEntry, now: datetime) -> str:
    """Return the subtitle of Paste Last and Copy Last, such as "2 min ago, Notes, 23 words"."""
    return joined(age_words(entry.time, now), entry.app, ui_design.word_count(entry.words))


class Choice(StrEnum):
    """List what a click can do. `Click.value` names the dictation or device."""

    STATUS = "status"
    PASTE_LAST = "paste_last"
    COPY_LAST = "copy_last"
    RECENT = "recent"
    SHOW_HISTORY = "show_history"
    MICROPHONE = "microphone"
    PAUSE = "pause"
    OPEN = "open"
    SETTINGS = "settings"
    QUIT = "quit"


@dataclass(frozen=True)
class Click:
    choice: Choice
    value: str = ""


COMMAND = ("command",)


@dataclass(frozen=True)
class Item:
    """One menu item as plain values."""

    title: str = ""
    click: Click | None = None
    enabled: bool = True
    subtitle: str = ""
    symbol: str = ""
    key: str = ""
    modifiers: tuple[str, ...] = ()
    checked: bool = False
    tooltip: str = field(default="", repr=False)
    children: tuple[Item, ...] = ()
    dot: Dot | None = None
    separator: bool = False


SEPARATOR = Item(separator=True)
NO_DICTATION = "No dictation yet"
NOT_READ = "Recent dictations could not be read"
TITLES = {
    Choice.PASTE_LAST: "Paste Last Dictation",
    Choice.COPY_LAST: "Copy Last Dictation",
    Choice.RECENT: "Paste Recent",
    Choice.SHOW_HISTORY: "Show All in History",
    Choice.MICROPHONE: "Microphone",
    Choice.PAUSE: "Pause Dictation",
    Choice.OPEN: "Open Secretarybird",
    Choice.SETTINGS: "Settings…",
    Choice.QUIT: "Quit Secretarybird",
}
SYMBOLS = {
    Choice.PASTE_LAST: "doc.on.clipboard",
    Choice.COPY_LAST: "doc.on.doc",
    Choice.RECENT: "clock.arrow.circlepath",
    Choice.MICROPHONE: "mic",
    Choice.PAUSE: "pause.circle",
    Choice.OPEN: "macwindow",
    Choice.SETTINGS: "gearshape",
}
RESUME, RESUME_SYMBOL = "Resume Dictation", "play.circle"  # Pause shows this while paused.
ASKS_FOR_MORE = frozenset({TITLES[Choice.SETTINGS], *TURN_ON.values()})  # These are the only titles with an ellipsis.
DOT_SYMBOL = "circle.fill"
NOT_CONNECTED = "(not connected)"
DID_NOT_START = "(did not start)"
CHOSEN_UNNAMED = "Chosen microphone"


@dataclass(frozen=True)
class Snapshot:
    """What the menu shows, read from `Sources` when it opens."""

    status: Status = Status()
    recent: tuple[RecentEntry, ...] = ()  # newest first
    previews: bool = True
    devices: tuple[Device, ...] = ()
    default_uid: str | None = None
    microphone: str = ""  # Chosen UID, where "" means the system default.
    microphone_name: str = ""
    failed: str = ""  # UID of a chosen input that did not start
    unavailable: frozenset[str] = frozenset()  # hot keys that did not register
    unread: bool = False


def build(snap: Snapshot, now: datetime) -> tuple[Item, ...]:
    """Build the whole menu in its fixed order."""
    phase = snap.status.phase
    # A request made while in flight, not running or loading would be dropped.
    in_flight = snap.status.in_flight or phase in IN_FLIGHT
    runs = not in_flight and phase not in {Phase.NOT_RUNNING, Phase.LOADING}
    last = snap.recent[0] if snap.recent else None
    paused = snap.status.paused
    status = Item(status_words(snap.status), enabled=False, symbol=DOT_SYMBOL, dot=dot_for(phase))
    turn_on = (Item(TURN_ON[phase], Click(Choice.STATUS)),) if phase in SET_UP else ()
    return (
        status,
        *turn_on,
        SEPARATOR,
        _last_item(Choice.PASTE_LAST, keys.PASTE_LAST, last, snap, now, enabled=runs),
        _last_item(Choice.COPY_LAST, keys.COPY_LAST, last, snap, now, enabled=runs),
        Item(
            TITLES[Choice.RECENT],
            symbol=SYMBOLS[Choice.RECENT],
            children=_recent_items(snap, now, enabled=runs),
        ),
        SEPARATOR,
        Item(TITLES[Choice.MICROPHONE], symbol=SYMBOLS[Choice.MICROPHONE], children=_microphone_items(snap)),
        Item(
            RESUME if paused else TITLES[Choice.PAUSE],
            Click(Choice.PAUSE),
            symbol=RESUME_SYMBOL if paused else SYMBOLS[Choice.PAUSE],
        ),
        SEPARATOR,
        Item(TITLES[Choice.OPEN], Click(Choice.OPEN), symbol=SYMBOLS[Choice.OPEN]),
        Item(
            TITLES[Choice.SETTINGS], Click(Choice.SETTINGS), symbol=SYMBOLS[Choice.SETTINGS], key=",", modifiers=COMMAND
        ),
        SEPARATOR,
        Item(TITLES[Choice.QUIT], Click(Choice.QUIT), key="q", modifiers=COMMAND),
    )


def _last_item(
    choice: Choice, chord: Chord, last: RecentEntry | None, snap: Snapshot, now: datetime, *, enabled: bool
) -> Item:
    shown_key = "" if chord.name in snap.unavailable else chord.key
    return Item(
        TITLES[choice],
        Click(choice),
        enabled=enabled and last is not None,
        subtitle=nothing_words(snap) if last is None else last_subtitle(last, now),
        symbol=SYMBOLS[choice],
        key=shown_key,
        modifiers=chord.modifiers if shown_key else (),
    )


def nothing_words(snap: Snapshot) -> str:
    return NOT_READ if snap.unread else NO_DICTATION


def _recent_items(snap: Snapshot, now: datetime, *, enabled: bool) -> tuple[Item, ...]:
    items: list[Item] = []
    for entry in snap.recent[:RECENT_COUNT]:
        click = Click(Choice.RECENT, entry.id)
        if snap.previews:
            subtitle = joined(age_words(entry.time, now), entry.app)
            items.append(Item(preview(entry.text), click, enabled=enabled, subtitle=subtitle, tooltip=entry.text))
        else:
            when = clock_words(entry.time, now) if entry.time is not None else ""
            items.append(Item(joined(when, entry.app, ui_design.word_count(entry.words)), click, enabled=enabled))
    if not items:
        items.append(Item(nothing_words(snap), enabled=False))
    return (*items, SEPARATOR, Item(TITLES[Choice.SHOW_HISTORY], Click(Choice.SHOW_HISTORY)))


def _microphone_items(snap: Snapshot) -> tuple[Item, ...]:
    default = next((d for d in snap.devices if snap.default_uid is not None and d.uid == snap.default_uid), None)
    title = f"{SYSTEM_DEFAULT} ({default.name})" if default is not None else SYSTEM_DEFAULT
    items = [Item(title, Click(Choice.MICROPHONE, ""), checked=not snap.microphone)]
    for device in snap.devices:
        name = f"{device.name} {DID_NOT_START}" if snap.failed and device.uid == snap.failed else device.name
        items.append(Item(name, Click(Choice.MICROPHONE, device.uid), checked=device.uid == snap.microphone))
    if snap.microphone and all(d.uid != snap.microphone for d in snap.devices):
        name = f"{snap.microphone_name or CHOSEN_UNNAMED} {NOT_CONNECTED}"
        items.append(Item(name, Click(Choice.MICROPHONE, snap.microphone), checked=True))
    return tuple(items)


def fallback() -> tuple[Item, ...]:
    """Return a menu with only Open and Quit, for when building the menu failed."""
    open_app = Item(TITLES[Choice.OPEN], Click(Choice.OPEN), symbol=SYMBOLS[Choice.OPEN])
    return (open_app, SEPARATOR, Item(TITLES[Choice.QUIT], Click(Choice.QUIT)))


def choices(items: Sequence[Item]) -> list[str]:
    """Return the titles of the top-level choices after the status group."""
    first = next(n for n, item in enumerate(items) if item.separator)
    return [item.title for item in items[first:] if not item.separator]


@dataclass(frozen=True)
class Sources:
    """Hold in-memory reads, each fast enough for the main thread."""

    status: Callable[[], Status]
    recent: Callable[[], Sequence[RecentEntry]]  # newest first
    previews: Callable[[], bool]
    devices: Callable[[], Sequence[Device]]  # Returns the cached list, because a Core Audio read is too slow here.
    default_uid: Callable[[], str | None]
    microphone: Callable[[], tuple[str, str]]  # chosen UID and name
    failed: Callable[[], str]
    unavailable: Callable[[], frozenset[str]] = frozenset
    unread: Callable[[], bool] = lambda: False

    def snapshot(self) -> Snapshot:
        uid, name = self.microphone()
        return Snapshot(
            status=self.status(),
            recent=tuple(self.recent())[:RECENT_COUNT],
            previews=self.previews(),
            devices=tuple(self.devices()),
            default_uid=self.default_uid(),
            microphone=uid,
            microphone_name=name,
            failed=self.failed(),
            unavailable=self.unavailable(),
            unread=self.unread(),
        )


@dataclass(frozen=True)
class Actions:
    post: Callable[[Request], None]  # Queues a paste or copy request for the loop.
    frontmost: Callable[[], App | None]  # Read at the time of the click.
    pause: Callable[[bool], None]
    choose_microphone: Callable[[str, str], None]  # Takes UID and name, or ("", "") for the system default.
    open_app: Callable[[], None]
    open_settings: Callable[[], None]
    open_history: Callable[[], None]
    set_up: Callable[[], None]  # Opens Permissions.
    quit: Callable[[], None]
    menu_open: Callable[[bool], None] = lambda _open: None  # The loop waits for the menu to close before a paste.
    now: Callable[[], float] = time.monotonic  # The loop's clock, used for a request's `t`.


def local_now() -> datetime:
    return datetime.now().astimezone()


ICON_PT = 18.0  # The icon is square.
GLYPH_HEIGHT_PT = 16.0
STROKE_MIN_PT = 1.25
PIXELS_PER_PT = 2  # The capsule snaps to the 2x grid.
CURVE_SAMPLES = 32  # Samples per curve, used to find the bounds.
# These shapes come from packaging/icon/master.svg in its 240-unit tile, with y pointing down.
# A test reads them from the file.
LASHES = (  # Quadratic curves, each given as start, control and end.
    ((93.0, 82.0), (70.0, 70.0), (64.0, 50.0)),
    ((112.0, 66.0), (102.0, 46.0), (108.0, 30.0)),
    ((136.0, 66.0), (142.0, 44.0), (158.0, 34.0)),
    ((155.0, 82.0), (176.0, 66.0), (188.0, 68.0)),
)
LASH_WIDTH = 11.0
CAPSULE = (88.0, 64.0, 72.0, 108.0)  # x, y, width, height
BEAK = ((158.0, 98.0), (194.0, 110.0), (158.0, 122.0))
EYE = (130.0, 100.0, 15.0)  # centre x, centre y, radius
STAND = ((70.0, 146.0), (70.0, 200.0), (178.0, 200.0), (178.0, 146.0))  # cubic curve
STEM = ((124.0, 194.0), (124.0, 210.0))
BASE = ((104.0, 212.0), (144.0, 212.0))
STAND_WIDTH = 10.0
# Variant marks, in points in the 18 pt square with y pointing down, placed clear of the stand.
SLASH = ((3.0, 1.5), (15.0, 8.5))
SLASH_PT = 1.5
KNOCKOUT_PT = 1.0  # Clear gap around a mark.
DOT_CENTRE = (14.75, 3.25)
DOT_RADIUS_PT = 2.5


class Icon(StrEnum):
    BIRD = "bird"
    PAUSED = "paused"
    ATTENTION = "attention"


ICON_WORDS = {
    Icon.BIRD: ui_design.APP_NAME,
    Icon.PAUSED: f"{ui_design.APP_NAME}, paused",
    Icon.ATTENTION: f"{ui_design.APP_NAME}, needs attention",
}


def icon_for(phase: Phase) -> Icon:
    """Return the icon for a phase. Loading shows the bird, dimmed."""
    if phase is Phase.PAUSED:
        return Icon.PAUSED
    if phase in ATTENTION:
        return Icon.ATTENTION
    return Icon.BIRD  # The pill shows recording, so the menu bar icon stays calm.


def dimmed(phase: Phase) -> bool:
    return phase is Phase.LOADING


def _quad(
    start: tuple[float, float], control: tuple[float, float], end: tuple[float, float], t: float
) -> tuple[float, float]:
    u = 1 - t
    x = u * u * start[0] + 2 * u * t * control[0] + t * t * end[0]
    y = u * u * start[1] + 2 * u * t * control[1] + t * t * end[1]
    return x, y


def _cubic(points: tuple[tuple[float, float], ...], t: float) -> tuple[float, float]:
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = points
    u = 1 - t
    x = u**3 * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t**3 * x3
    y = u**3 * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t**3 * y3
    return x, y


def stand_bounds() -> tuple[float, float, float, float]:
    """Return the stand's bounds in tile units, including the round caps."""
    half = STAND_WIDTH / 2
    points = [_cubic(STAND, step / CURVE_SAMPLES) for step in range(CURVE_SAMPLES + 1)] + [*STEM, *BASE]
    xs = [x + d for x, _ in points for d in (-half, half)]
    ys = [y + d for _, y in points for d in (-half, half)]
    return min(xs), min(ys), max(xs), max(ys)


def glyph_bounds() -> tuple[float, float, float, float]:
    """Return the logo's bounds in tile units as min x, min y, max x, max y, including the round caps."""
    half = LASH_WIDTH / 2
    xs: list[float] = []
    ys: list[float] = []
    for lash in LASHES:
        for step in range(CURVE_SAMPLES + 1):
            x, y = _quad(*lash, step / CURVE_SAMPLES)
            xs.extend((x - half, x + half))
            ys.extend((y - half, y + half))
    x, y, w, h = CAPSULE
    xs.extend((x, x + w, *(p[0] for p in BEAK)))
    ys.extend((y, y + h, *(p[1] for p in BEAK)))
    left, top, right, bottom = stand_bounds()
    return min(*xs, left), min(*ys, top), max(*xs, right), max(*ys, bottom)


@dataclass(frozen=True)
class Placement:
    """Convert tile units to icon points with `point = offset + scale * unit`."""

    scale: float
    offset: tuple[float, float]

    def at(self, x: float, y: float) -> tuple[float, float]:
        return self.offset[0] + self.scale * x, self.offset[1] + self.scale * y


def placement() -> Placement:
    left, top, right, bottom = glyph_bounds()
    scale = GLYPH_HEIGHT_PT / (bottom - top)
    return Placement(
        scale, ((ICON_PT - (right - left) * scale) / 2 - left * scale, (ICON_PT - GLYPH_HEIGHT_PT) / 2 - top * scale)
    )


def snap(value: float) -> float:
    return round(value * PIXELS_PER_PT) / PIXELS_PER_PT


def capsule_rect(place: Placement) -> tuple[float, float, float, float]:
    x, y, w, h = CAPSULE
    left, top = place.at(x, y)
    return snap(left), snap(top), snap(w * place.scale), snap(h * place.scale)


def lash_width_pt(place: Placement) -> float:
    return max(LASH_WIDTH * place.scale, STROKE_MIN_PT)


def stand_width_pt(place: Placement) -> float:
    return max(STAND_WIDTH * place.scale, STROKE_MIN_PT)


def _draw_bird(place: Placement) -> None:
    lashes = AppKit.NSBezierPath.bezierPath()
    for start, control, end in LASHES:
        # Convert the quadratic curve to a cubic one. Each cubic control point lies two thirds of the way
        # to the quadratic's control point.
        first = tuple(s + 2 / 3 * (c - s) for s, c in zip(start, control, strict=True))
        second = tuple(e + 2 / 3 * (c - e) for e, c in zip(end, control, strict=True))
        lashes.moveToPoint_(place.at(*start))
        lashes.curveToPoint_controlPoint1_controlPoint2_(place.at(*end), place.at(*first), place.at(*second))
    lashes.setLineWidth_(lash_width_pt(place))
    lashes.setLineCapStyle_(AppKit.NSLineCapStyleRound)
    lashes.stroke()
    x, y, w, h = capsule_rect(place)
    radius = w / 2  # Use the snapped width so the shape stays a capsule.
    AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(((x, y), (w, h)), radius, radius).fill()
    beak = AppKit.NSBezierPath.bezierPath()
    beak.moveToPoint_(place.at(*BEAK[0]))
    for point in BEAK[1:]:
        beak.lineToPoint_(place.at(*point))
    beak.closePath()
    beak.fill()
    cx, cy, r = EYE
    ex, ey = place.at(cx, cy)
    eye = max(r * place.scale, STROKE_MIN_PT / 2)
    eye_rect = ((ex - eye, ey - eye), (2 * eye, 2 * eye))
    _with_clear(lambda: AppKit.NSBezierPath.bezierPathWithOvalInRect_(eye_rect).fill())
    stand = AppKit.NSBezierPath.bezierPath()
    stand.moveToPoint_(place.at(*STAND[0]))
    stand.curveToPoint_controlPoint1_controlPoint2_(place.at(*STAND[3]), place.at(*STAND[1]), place.at(*STAND[2]))
    for start, end in (STEM, BASE):
        stand.moveToPoint_(place.at(*start))
        stand.lineToPoint_(place.at(*end))
    stand.setLineWidth_(stand_width_pt(place))
    stand.setLineCapStyle_(AppKit.NSLineCapStyleRound)
    stand.stroke()


def _with_clear(draw: Callable[[], None]) -> None:
    """Draw with the clear operation, knocking the shape out."""
    context = AppKit.NSGraphicsContext.currentContext()
    context.saveGraphicsState()
    context.setCompositingOperation_(AppKit.NSCompositingOperationClear)
    draw()
    context.restoreGraphicsState()


def _stroke_line(points: tuple[tuple[float, float], tuple[float, float]], width: float) -> None:
    line = AppKit.NSBezierPath.bezierPath()
    line.moveToPoint_(points[0])
    line.lineToPoint_(points[1])
    line.setLineWidth_(width)
    line.setLineCapStyle_(AppKit.NSLineCapStyleRound)
    line.stroke()


def _dot(radius: float) -> None:
    cx, cy = DOT_CENTRE
    AppKit.NSBezierPath.bezierPathWithOvalInRect_(((cx - radius, cy - radius), (radius * 2, radius * 2))).fill()


def _draw_mark(icon: Icon) -> None:
    if icon is Icon.PAUSED:
        _with_clear(lambda: _stroke_line(SLASH, SLASH_PT + 2 * KNOCKOUT_PT))
        _stroke_line(SLASH, SLASH_PT)
    elif icon is Icon.ATTENTION:
        _with_clear(lambda: _dot(DOT_RADIUS_PT + KNOCKOUT_PT))
        _dot(DOT_RADIUS_PT)


def icon_image(icon: Icon) -> Any:
    """Return the icon as a template NSImage, drawn at the screen's scale."""
    place = placement()

    def draw(_rect: Any) -> bool:
        AppKit.NSColor.blackColor().set()
        _draw_bird(place)
        _draw_mark(icon)
        return True

    image = AppKit.NSImage.imageWithSize_flipped_drawingHandler_((ICON_PT, ICON_PT), True, draw)
    image.setTemplate_(True)  # macOS colours a template image for the bar.
    image.setAccessibilityDescription_(ICON_WORDS[icon])
    return image


MODIFIER_FLAGS = {
    "control": "NSEventModifierFlagControl",
    "option": "NSEventModifierFlagOption",
    "command": "NSEventModifierFlagCommand",
}


def dot_color(dot: Dot) -> Any:
    if dot is Dot.GREEN:
        return ui_design.success_color()
    if dot is Dot.SIGNAL:
        return ui_design.color(ui_design.SIGNAL)
    return AppKit.NSColor.systemGrayColor()


class SBMenuBarTarget(AppKit.NSObject):
    """Act as the menu's delegate and item target, and forward each call to MenuBarMenu."""

    owner: MenuBarMenu

    def menuNeedsUpdate_(self, _menu: object) -> None:  # NSMenuDelegate
        self.owner.rebuild()

    def menuWillOpen_(self, _menu: object) -> None:
        self.owner.guard("menu.open", lambda: self.owner.actions.menu_open(True))

    def menuDidClose_(self, _menu: object) -> None:
        self.owner.guard("menu.close", lambda: self.owner.actions.menu_open(False))

    def clicked_(self, sender: Any) -> None:
        self.owner.clicked(int(sender.tag()))


class MenuBarMenu:
    """Build the menu from `Sources` on each open, and send clicks to `Actions`."""

    def __init__(self, sources: Sources, actions: Actions, clock: Callable[[], datetime] = local_now) -> None:
        self.sources, self.actions, self.clock = sources, actions, clock
        self.target = SBMenuBarTarget.alloc().init()
        self.target.owner = self
        self.menu = AppKit.NSMenu.alloc().initWithTitle_(ui_design.APP_NAME)
        self.menu.setAutoenablesItems_(False)  # Each item's enabled state comes from the model.
        self.menu.setDelegate_(self.target)
        self.items: tuple[Item, ...] = ()
        self.snapshot = Snapshot()
        self._clicks: list[Click] = []

    def guard(self, where: str, work: Callable[[], object]) -> bool:
        return logs.guarded(where, work)

    def rebuild(self) -> None:
        """Rebuild every item, or leave only Open and Quit if that fails."""

        def read() -> None:
            self.snapshot = self.sources.snapshot()
            self._fill(build(self.snapshot, self.clock()))

        if not self.guard("menu.build", read):
            self._fill(fallback())

    def _fill(self, items: tuple[Item, ...]) -> None:
        self.items, self._clicks = items, []
        self.menu.removeAllItems()
        for item in items:
            self.menu.addItem_(self._ns_item(item))

    def _ns_item(self, item: Item) -> Any:
        if item.separator:
            return AppKit.NSMenuItem.separatorItem()
        action = "clicked:" if item.click is not None else None
        ns = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(item.title, action, item.key)
        if item.click is not None:
            ns.setTarget_(self.target)
            ns.setTag_(len(self._clicks))
            self._clicks.append(item.click)
        self._decorate(ns, item)
        if item.children:
            sub = AppKit.NSMenu.alloc().initWithTitle_(item.title)
            sub.setAutoenablesItems_(False)
            for child in item.children:
                sub.addItem_(self._ns_item(child))
            ns.setSubmenu_(sub)
        return ns

    def _decorate(self, ns: Any, item: Item) -> None:
        if item.key:
            mask = 0
            for name in item.modifiers:
                mask |= getattr(AppKit, MODIFIER_FLAGS[name])
            ns.setKeyEquivalentModifierMask_(mask)
        ns.setEnabled_(item.enabled)
        if item.subtitle and SUBTITLES:
            ns.setSubtitle_(item.subtitle)
        if item.tooltip:
            ns.setToolTip_(item.tooltip)
        if item.checked:
            ns.setState_(AppKit.NSControlStateValueOn)
        if item.symbol:
            ns.setImage_(self._image(item))

    @staticmethod
    def _image(item: Item) -> Any:
        image = ui_design.symbol(item.symbol, item.title)
        if item.dot is None:
            return image
        palette = AppKit.NSImageSymbolConfiguration.configurationWithPaletteColors_([dot_color(item.dot)])
        return image.imageWithSymbolConfiguration_(palette)

    def clicked(self, tag: int) -> None:
        if 0 <= tag < len(self._clicks):
            click = self._clicks[tag]
            self.guard(f"menu.{click.choice.value}", lambda: self._run(click))

    def _request(self, kind: RequestKind, dictation_id: str | None = None) -> None:
        actions = self.actions
        actions.post(Request(kind, actions.frontmost(), actions.now(), Via.MENU, dictation_id))

    def _run(self, click: Click) -> None:
        actions, choice = self.actions, click.choice
        if choice is Choice.PASTE_LAST:
            self._request(RequestKind.PASTE)
        elif choice is Choice.COPY_LAST:
            self._request(RequestKind.COPY)
        elif choice is Choice.RECENT:
            self._request(RequestKind.PASTE, click.value)
        elif choice is Choice.PAUSE:
            paused = not self.snapshot.status.paused
            actions.pause(paused)
            log.info("ui.pause", paused=paused)
        elif choice is Choice.MICROPHONE:
            self._choose_microphone(click.value)
        else:
            {
                Choice.STATUS: actions.set_up,
                Choice.SHOW_HISTORY: actions.open_history,
                Choice.OPEN: actions.open_app,
                Choice.SETTINGS: actions.open_settings,
                Choice.QUIT: actions.quit,
            }[choice]()

    def _choose_microphone(self, uid: str) -> None:
        snap = self.snapshot
        device = next((d for d in snap.devices if d.uid == (uid or snap.default_uid)), None)
        name = "" if not uid else device.name if device is not None else snap.microphone_name
        self.actions.choose_microphone(uid, name)
        kind = device.kind if device is not None else DeviceKind.OTHER
        log.info("ui.microphone_chosen", kind=kind.value, default=not uid)  # Never log the device name.


class MenuBar:
    """Show the status item with the phase's icon and the menu. `autosave_name` keeps its position."""

    def __init__(self, menu: MenuBarMenu, autosave_name: str | None = None) -> None:
        self.menu = menu
        self.images = {icon: icon_image(icon) for icon in Icon}
        self.item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSVariableStatusItemLength)
        if autosave_name is not None:
            self.item.setAutosaveName_(autosave_name)
        self.item.setMenu_(menu.menu)
        self.refresh()

    def refresh(self) -> None:
        def show() -> None:
            status = self.menu.sources.status()
            button = self.item.button()
            button.setImage_(self.images[icon_for(status.phase)])
            button.setAppearsDisabled_(dimmed(status.phase))
            button.setToolTip_(status_words(status))

        self.menu.guard("menubar.refresh", show)

    def remove(self) -> None:
        AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(self.item)
