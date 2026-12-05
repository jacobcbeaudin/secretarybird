"""Show the Home page, with words, time saved, speaking speed, dictionary fixes and top apps."""

from __future__ import annotations

import bisect
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, override

import AppKit

from secretarybird import history, logs, settings, tomlfile
from secretarybird.logs import log
from secretarybird.macos import timers
from secretarybird.ui import design
from secretarybird.ui import settings as settings_page
from secretarybird.ui.design import SPACE_L, SPACE_M, SPACE_S, SPACE_XL, SPACE_XS, Style
from secretarybird.ui.shell import READY_LINE, Page, Status

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from secretarybird.history import Dictation
    from secretarybird.keys import KeyName
    from secretarybird.macos.runloop import Submit
    from secretarybird.store import Correction
    from secretarybird.ui.shell import PageFactory, Shell


DELIVERED = ("pasted", "copied")  # Only words that reached the user count.
SPEED_RECENT = 20  # Speaking speed is the median of this many newest timed dictations.
SPEED_MIN_MS = 1000.0  # A shorter recording says little about speaking speed.
TOP_APPS = 5
MINUTE_MS = 60_000.0
MINUTES_PER_HOUR = 60.0
ONE_DECIMAL_UNDER_H = 10.0


@dataclass(frozen=True)
class Tally:
    """Hold one delivered dictation's counts, never its text."""

    day: date | None
    words: int
    fixes: int  # Dictionary changes and Fix corrections count alike.
    app: str
    bundle_id: str
    wpm: float | None  # None for a recording under SPEED_MIN_MS.
    when: float  # 0 when the record has no time.
    spoken_ms: float

    @property
    def app_key(self) -> str:
        """Return the bundle id, or the app name when there is no bundle id."""
        return self.bundle_id or self.app


def tally(dictation: Dictation, fixes: Iterable[Correction] = ()) -> Tally | None:
    """Return a dictation's counts with its corrections applied, or None when it was not delivered."""
    if dictation.outcome not in DELIVERED:
        return None
    fixed = history.fixed(dictation, fixes)
    words = len(fixed.text.split())
    recorded = dictation.duration_ms
    wpm = words * MINUTE_MS / recorded if words and recorded >= SPEED_MIN_MS else None
    when = dictation.time.timestamp() if dictation.time is not None else 0.0
    day = history.local_day(dictation.time)
    return Tally(day, words, len(fixed.spans), dictation.app, dictation.bundle_id, wpm, when, recorded)


@dataclass(frozen=True)
class Read:
    """Hold the tallies and the lines that could not be used."""

    tallies: tuple[Tally, ...] = ()
    problems: tuple[str, ...] = ()


def read_tallies(reader: history.Reader) -> Read:
    """Read the history on the worker. The text is dropped here and never reaches the main thread."""
    read, fixes = reader.dictations(), reader.corrections()
    by_id = history.by_dictation(fixes.items)
    found = (tally(d, by_id.get(d.id, ())) for d in read.items)
    return Read(tuple(t for t in found if t is not None), (*read.problems, *fixes.problems))


@dataclass(frozen=True)
class AppWords:
    name: str
    bundle_id: str
    words: int


@dataclass(frozen=True)
class Numbers:
    """Hold what the tiles and the Top apps list show."""

    today: int = 0
    today_dictations: int = 0
    week: int = 0
    total: int = 0
    dictations: int = 0
    first_day: date | None = None
    spoken_min: float = 0.0
    speaking_wpm: float | None = None
    fixes: int = 0
    apps: tuple[AppWords, ...] = ()


@dataclass
class Totals:
    """Keep running sums over the tallies, so a new dictation or a new day needs no read."""

    words_by_day: Counter[date] = field(default_factory=Counter)
    dictations_by_day: Counter[date] = field(default_factory=Counter)
    total: int = 0
    dictations: int = 0
    fixes: int = 0
    first_day: date | None = None
    spoken_ms: float = 0.0
    app_words: Counter[str] = field(default_factory=Counter)
    app_names: dict[str, tuple[str, str]] = field(default_factory=dict)  # Maps an app key to (name, bundle id).
    speeds: list[tuple[float, float]] = field(default_factory=list)  # The newest (when, wpm) pairs, oldest first.

    def add(self, counted: Tally) -> None:
        self.total += counted.words
        self.dictations += 1
        self.fixes += counted.fixes
        self.spoken_ms += counted.spoken_ms
        if counted.day is not None:
            self.words_by_day[counted.day] += counted.words
            self.dictations_by_day[counted.day] += 1
            self.first_day = counted.day if self.first_day is None else min(self.first_day, counted.day)
        if counted.app_key and counted.words:
            self.app_words[counted.app_key] += counted.words
            self.app_names[counted.app_key] = (counted.app, counted.bundle_id)
        if counted.wpm is not None:
            bisect.insort(self.speeds, (counted.when, counted.wpm))
            del self.speeds[:-SPEED_RECENT]

    def numbers(self, today: date) -> Numbers:
        """Return the numbers as of `today`. The week starts on Monday."""
        monday = today - timedelta(days=today.weekday())
        week = sum(self.words_by_day[monday + timedelta(days=n)] for n in range(today.weekday() + 1))
        speaking = statistics.median(wpm for _when, wpm in self.speeds) if self.speeds else None
        apps = tuple(AppWords(*self.app_names[key], words) for key, words in self.app_words.most_common(TOP_APPS))
        return Numbers(
            today=self.words_by_day[today],
            today_dictations=self.dictations_by_day[today],
            week=week,
            total=self.total,
            dictations=self.dictations,
            first_day=self.first_day,
            spoken_min=self.spoken_ms / MINUTE_MS,
            speaking_wpm=speaking,
            fixes=self.fixes,
            apps=apps,
        )


def totals(tallies: Iterable[Tally]) -> Totals:
    made = Totals()
    for counted in tallies:
        made.add(counted)
    return made


@dataclass(frozen=True)
class Duration:
    """Hold a rough length of time, such as ("16", "hours"), which is spoken as "about 16 hours"."""

    value: str
    unit: str

    @property
    def spoken(self) -> str:
        return "under 1 minute" if self.value == "<1" else f"about {self.value} {self.unit.replace('min', 'minutes')}"


def duration(minutes: float) -> Duration:
    """Return minutes as a tile shows them: "<1" "min", "45" "min", "1.5" "hours" or "16" "hours"."""
    if minutes < 1:
        return Duration("<1", "min")
    if minutes < MINUTES_PER_HOUR:
        return Duration(f"{round(minutes)}", "min")
    hours = minutes / MINUTES_PER_HOUR
    shown = round(hours, 1) if hours < ONE_DECIMAL_UNDER_H else round(hours)
    return Duration(f"{shown:g}", "hour" if shown == 1 else "hours")


class State(StrEnum):
    LOADING = "loading"
    NUMBERS = "numbers"
    EMPTY = "empty"
    LOCKED = "locked"
    UNREADABLE = "unreadable"


class HomeModel:
    def __init__(self, *, locked: bool = False) -> None:
        self.state = State.LOCKED if locked else State.LOADING
        self.totals = Totals()
        self.read_once = False

    def loaded(self, read: Read) -> None:
        self.totals, self.read_once = totals(read.tallies), True
        if self.totals.dictations:
            self.state = State.NUMBERS
        else:
            self.state = State.UNREADABLE if read.problems else State.EMPTY

    def failed(self) -> None:
        """Handle a read that raised by keeping the last numbers, if there are any."""
        if not self.read_once:
            self.read_once, self.state = True, State.UNREADABLE

    def dictated(self, dictation: Dictation) -> bool:
        """Add one dictation. Return True when the numbers changed."""
        if self.state is State.LOCKED or not self.read_once:
            return False  # The next read includes it.
        counted = tally(dictation)
        if counted is None:
            return False
        self.totals.add(counted)
        self.state = State.NUMBERS
        return True

    def numbers(self, today: date) -> Numbers:
        return self.totals.numbers(today)


READ_THREAD = "home read"
LOADING_DELAY_S = 0.5  # Wait this long first, so a quick read never flashes the loading bars.
APP_ROW_PT = 36.0
APP_ICON_PT = 20.0
SHARE_BAR_W = 160.0
COUNT_W = 84.0
FIELD_W = 34.0
SINCE_FORMAT = "%-d %b"  # "3 Nov"
SINCE_OTHER_YEAR_FORMAT = "%-d %b %Y"

WORDS, TIME_AND_FIXES, TOP_APPS_TITLE = "Words", "Time and fixes", "Top apps"
TODAY, THIS_WEEK, ALL_TIME = "Today", "This week", "All time"
TIME_SAVED, SPEAKING_SPEED, DICTIONARY_FIXES = "Time saved", "Speaking speed", "Dictionary fixes"
WORDS_UNIT, WPM = "words", "wpm"
NOTHING_TODAY = "Nothing yet today"
SINCE_MONDAY = "Since Monday"
SINCE = "Since {day}"
TIMES_TYPING = "{ratio:.1f} times your typing"
FIXES_LINE = "Times your dictionary stepped in"
NOT_ENOUGH, NOT_ENOUGH_LINE = "Not enough yet", "Dictate for a second or more"
VS_TYPING_AT = "vs typing at"
TYPING_LABEL = "Typing speed, words per minute"
EMPTY_SYMBOL, EMPTY_TITLE = "waveform", "No dictations yet"
EMPTY_LINE = "Hold {key} in any app and speak. Your numbers show here."
LOCKED_SYMBOL, LOCKED_TITLE = "lock", "History is locked"
LOCKED_LINE = "This Mac's key does not open your history. Enter your recovery key to see your numbers."
ENTER_KEY = "Enter Recovery Key…"
UNREADABLE_SYMBOL, UNREADABLE_TITLE = "exclamationmark.triangle", "Your numbers could not be read"
UNREADABLE_LINE = "History says which dictations it could not read."
READY = "Ready"
LOCKED_SUBTITLE = "History locked"


def app_icon(bundle_id: str) -> Any:
    """Return an app's icon by bundle id, or the generic app icon."""
    workspace = AppKit.NSWorkspace.sharedWorkspace()
    url = workspace.URLForApplicationWithBundleIdentifier_(bundle_id) if bundle_id else None
    if url is None:
        return workspace.iconForFileType_("app")
    return workspace.iconForFile_(url.path())


@dataclass(frozen=True)
class Parts:
    """Hold what the page needs from the app or the demo."""

    reader: history.Reader | None  # None until the history opens.
    run: Submit  # Runs each read on a short-lived worker.
    settings: settings.SettingsFile
    key: KeyName
    locked: bool = False  # True when no key opens the history.
    enter_key: Callable[[], object] = lambda: None  # Shows the recovery key window.
    today: Callable[[], date] = date.today
    icon: Callable[[str], Any] = app_icon


def factory(parts: Parts) -> PageFactory:
    return lambda shell: HomePage(parts, shell)


def since(day: date | None, today: date) -> str:
    if day is None:
        return ""
    return SINCE.format(day=day.strftime(SINCE_FORMAT if day.year == today.year else SINCE_OTHER_YEAR_FORMAT))


def across(dictations: int) -> str:
    return f"Across {dictations:,} dictation" + ("" if dictations == 1 else "s")


class TypingSpeed:
    """Track the typing speed that Time saved assumes, and write it to settings.toml.

    A burst of changes writes only the last value.
    """

    def __init__(self, parts: Parts, changed: Callable[[], None]) -> None:
        self.parts, self.changed = parts, changed
        self.shown = parts.settings.current().typing_wpm
        self.writing = False
        self.pending: float | None = None

    @property
    def range(self) -> tuple[float, float]:
        """Return the range from Settings, widened to fit a larger value that the file holds."""
        typing = settings_page.TYPING
        return typing.minimum, min(typing.file_max, max(typing.maximum, self.shown))

    def set(self, wpm: float) -> None:
        low, high = self.range
        wpm = float(min(high, max(low, round(wpm))))
        if wpm == self.shown:
            return
        self.shown = wpm
        self.changed()
        if self.writing:
            self.pending = wpm
        else:
            self._write(wpm)

    def _write(self, wpm: float) -> None:
        self.writing = True
        changes = {settings_page.TYPING.name: wpm}

        def written(result: object) -> None:
            logs.guarded("home.typing_written", lambda: self._written(wpm, result))

        self.parts.settings.save(changes, written, settings_page.DECIMALS)

    def _written(self, wpm: float, result: object) -> None:
        self.writing = False
        if isinstance(result, tomlfile.Outcome):
            log.info("ui.settings_changed", setting=settings_page.TYPING.name, value=wpm)
        elif isinstance(result, BaseException):
            logs.report_error("home.typing_write", result)
        pending, self.pending = self.pending, None
        if pending is not None and pending != wpm:
            self._write(pending)
        elif not isinstance(result, tomlfile.Outcome):
            self.shown = self.parts.settings.current().typing_wpm  # The value was not saved, so show the one in effect.
            self.changed()


class SBHomeTarget(AppKit.NSObject):
    page: HomePage

    def stepped_(self, sender: Any) -> None:
        self.page.guard("home.typing", lambda: self.page.typing.set(float(sender.integerValue())))

    def typed_(self, sender: Any) -> None:
        text = str(sender.stringValue()).strip()
        typed = float(text) if text.isdigit() else None
        self.page.guard("home.typing", lambda: self.page.draw() if typed is None else self.page.typing.set(typed))

    def enterKey_(self, _sender: object) -> None:
        self.page.guard("home.enter_key", self.page.parts.enter_key)

    def dayChanged_(self, _note: object) -> None:  # NSCalendarDayChangedNotification
        self.page.guard("home.day_changed", self.page.draw)


@dataclass
class AppRow:
    view: Any
    icon: Any
    name: Any
    bar: Any
    count: Any


class HomePage(Page):
    """Show tiles of words, of time and fixes, and the top apps, in a centred column."""

    def __init__(self, parts: Parts, shell: Shell) -> None:
        self.parts, self.shell = parts, shell
        self.model = HomeModel(locked=parts.locked)
        self.target = SBHomeTarget.alloc().init()
        self.target.page = self
        self.typing = TypingSpeed(parts, self.draw)
        self.icons: dict[str, Any] = {}
        self._generation = 0
        self._reading = False
        self._delay: timers.Timer | None = None
        self.waited = parts.reader is None  # If the history is not open yet, show the loading bars at once.
        self._view: Any = None
        self.tiles: dict[str, design.StatTile] = {}
        self.app_rows: list[AppRow] = []
        self.states: dict[State, Any] = {}
        self.field: Any = None
        self.stepper: Any = None
        center = AppKit.NSNotificationCenter.defaultCenter()
        day = AppKit.NSCalendarDayChangedNotification
        center.addObserver_selector_name_object_(self.target, "dayChanged:", day, None)

    def guard(self, where: str, work: Callable[[], object]) -> bool:
        return logs.guarded(where, work)

    def later(self, where: str, work: Callable[[], object]) -> Callable[[], None]:
        def run() -> None:
            self.guard(where, work)

        return run

    def answer(self, where: str, done: Callable[[object], object]) -> Callable[[object], None]:
        def run(result: object) -> None:
            self.guard(where, lambda: done(result))

        return run

    @override
    def view(self) -> Any:
        if self._view is None:
            self._view = self._build()
            self.draw()
        return self._view

    @override
    def subtitle(self) -> str:
        """Return the live status. The empty page already says how to start, so its Ready names no key."""
        if self.model.state is State.LOCKED:
            return LOCKED_SUBTITLE
        if self.shell.model.status is Status.READY:
            return READY if self.model.state is State.EMPTY else READY_LINE.format(key=self.parts.key.symbol)
        return self.shell.model.status_line()

    @override
    def shown(self, *, focus: bool) -> None:
        self.typing.shown = self.parts.settings.current().typing_wpm  # Settings may have changed it.
        self._read()
        self.draw()

    @override
    def hidden(self) -> None:
        """Drop a running read. The counts stay for the next show."""
        self._generation += 1
        self._reading = False
        if self._delay is not None:
            self._delay.cancel()
            self._delay = None

    def dictated(self, dictation: Dictation) -> None:
        """Count a dictation the loop finished, unless a running read already includes it."""
        if not self._reading and self.model.dictated(dictation):
            self._fetch_icons()
            self.draw()

    def _read(self) -> None:
        reader = self.parts.reader
        if reader is None or self._reading:
            return
        self._reading = True
        self._generation += 1
        generation = self._generation
        if not self.model.read_once:
            self._delay = timers.after(LOADING_DELAY_S, self.later("home.loading", self._waited))
        self.parts.run(
            lambda: read_tallies(reader),
            self.answer("home.read", lambda result: self._read_done(generation, result)),
        )

    def _waited(self) -> None:
        self._delay, self.waited = None, True
        self.draw()

    def _read_done(self, generation: int, result: object) -> None:
        if generation != self._generation:
            return
        self._reading = False
        if self._delay is not None:
            self._delay.cancel()
            self._delay = None
        if isinstance(result, Read):
            self.model.loaded(result)
            self._fetch_icons()
        else:
            if isinstance(result, BaseException):
                logs.report_error("home.read", result)
            self.model.failed()
        self.draw()

    def _fetch_icons(self) -> None:
        """Look up missing top app icons on the worker."""
        wanted = [a.bundle_id for a in self.model.numbers(self.parts.today()).apps if a.bundle_id not in self.icons]
        if not wanted:
            return
        lookup = self.parts.icon
        self.parts.run(
            lambda: {bundle: lookup(bundle) for bundle in wanted},
            self.answer("home.icons", self._icons_done),
        )

    def _icons_done(self, result: object) -> None:
        if isinstance(result, dict):
            self.icons.update(result)
            self.draw()
        elif isinstance(result, BaseException):
            logs.report_error("home.icons", result)

    def draw(self) -> None:
        if self._view is None:
            return
        self.shell.refresh_subtitle()
        state = self.model.state
        shown = State.NUMBERS if state is State.LOADING else state
        for name, view in self.states.items():
            view.setHidden_(name is not shown)
        if state is State.LOADING:
            self.states[State.NUMBERS].setHidden_(not self.waited)
            for tile in self.tiles.values():
                tile.set_loading()
            self.apps_box.setHidden_(True)
            self.apps_loading.setHidden_(False)
            return
        if state is State.NUMBERS:
            self._draw_numbers(self.model.numbers(self.parts.today()))

    def _draw_numbers(self, numbers: Numbers) -> None:
        today, tiles, typing = self.parts.today(), self.tiles, self.typing.shown
        tiles[TODAY].set_value(
            f"{numbers.today:,}", WORDS_UNIT, across(numbers.today_dictations) if numbers.today else NOTHING_TODAY
        )
        tiles[THIS_WEEK].set_value(f"{numbers.week:,}", WORDS_UNIT, SINCE_MONDAY)
        tiles[ALL_TIME].set_value(f"{numbers.total:,}", WORDS_UNIT, since(numbers.first_day, today))
        saved = duration(max(numbers.total / typing - numbers.spoken_min, 0.0))  # Typing time minus speaking time.
        tiles[TIME_SAVED].set_value(saved.value, saved.unit, spoken=saved.spoken)
        if numbers.speaking_wpm is None:
            tiles[SPEAKING_SPEED].set_unknown(NOT_ENOUGH, NOT_ENOUGH_LINE)
        else:
            ratio = TIMES_TYPING.format(ratio=numbers.speaking_wpm / typing)
            wpm = f"{numbers.speaking_wpm:.0f}"
            tiles[SPEAKING_SPEED].set_value(wpm, WPM, ratio, spoken=f"{wpm} words per minute")
        tiles[DICTIONARY_FIXES].set_value(f"{numbers.fixes:,}", "", FIXES_LINE)
        low, high = self.typing.range
        self.stepper.setMinValue_(low)
        self.stepper.setMaxValue_(high)
        self.stepper.setIntegerValue_(round(typing))
        self.field.setStringValue_(f"{typing:.0f}")
        self.apps_loading.setHidden_(True)
        self.apps_box.setHidden_(not numbers.apps)
        self.apps_title.setHidden_(not numbers.apps)
        largest = numbers.apps[0].words if numbers.apps else 1
        for n, row in enumerate(self.app_rows):
            found = numbers.apps[n] if n < len(numbers.apps) else None
            row.view.setHidden_(found is None)
            if n:
                self.app_separators[n - 1].setHidden_(found is None)
            if found is None:
                continue
            words = design.word_count(found.words)
            row.name.setStringValue_(found.name)
            row.count.setStringValue_(words)
            row.icon.setImage_(self.icons.get(found.bundle_id))
            design.set_share(row.bar, found.words / largest)
            row.view.setAccessibilityLabel_(f"{found.name}, {words}")

    def _build(self) -> Any:
        root = AppKit.NSView.alloc().init()
        numbers = design.scrolling(design.column(self._numbers()))
        empty = design.empty_state(EMPTY_SYMBOL, EMPTY_TITLE, EMPTY_LINE.format(key=self.parts.key.symbol))
        locked = design.empty_state(LOCKED_SYMBOL, LOCKED_TITLE, LOCKED_LINE)
        locked.addArrangedSubview_(design.button(ENTER_KEY, self.target, "enterKey:"))
        unreadable = design.empty_state(UNREADABLE_SYMBOL, UNREADABLE_TITLE, UNREADABLE_LINE)
        self.states = {State.NUMBERS: numbers, State.EMPTY: empty, State.LOCKED: locked, State.UNREADABLE: unreadable}
        root.addSubview_(numbers)
        design.pin(numbers, root)
        for view in (empty, locked, unreadable):
            root.addSubview_(view)
            view.setTranslatesAutoresizingMaskIntoConstraints_(False)
            view.centerXAnchor().constraintEqualToAnchor_(root.centerXAnchor()).setActive_(True)
            view.centerYAnchor().constraintEqualToAnchor_(root.centerYAnchor()).setActive_(True)
            narrower = view.widthAnchor().constraintLessThanOrEqualToAnchor_constant_(
                root.widthAnchor(), -2 * design.MARGIN
            )
            narrower.setActive_(True)
        return root

    def _numbers(self) -> Any:
        self.tiles = {name: design.stat_tile(name) for name in (TODAY, THIS_WEEK, ALL_TIME)}
        self.tiles[TIME_SAVED] = design.stat_tile(TIME_SAVED, self._typing_accessory())
        self.tiles[SPEAKING_SPEED] = design.stat_tile(SPEAKING_SPEED)
        self.tiles[DICTIONARY_FIXES] = design.stat_tile(DICTIONARY_FIXES)
        words = _tile_row([self.tiles[n] for n in (TODAY, THIS_WEEK, ALL_TIME)])
        time = _tile_row([self.tiles[n] for n in (TIME_SAVED, SPEAKING_SPEED, DICTIONARY_FIXES)])
        self.apps_title = design.section(TOP_APPS_TITLE)
        self.apps_box = self._apps()
        self.apps_loading = design.card_box(AppKit.NSView.alloc().init())
        self.apps_loading.heightAnchor().constraintEqualToConstant_(APP_ROW_PT + 2 * SPACE_XS).setActive_(True)
        views = [design.section(WORDS), words, design.section(TIME_AND_FIXES), time]
        views += [self.apps_title, self.apps_box, self.apps_loading]
        stack = design.vertical(views, spacing=SPACE_M)
        stack.setDetachesHiddenViews_(True)
        for view in (words, time):
            stack.setCustomSpacing_afterView_(SPACE_XL, view)
        for view in views:
            view.setTranslatesAutoresizingMaskIntoConstraints_(False)
            view.widthAnchor().constraintEqualToAnchor_(stack.widthAnchor()).setActive_(True)
        return stack

    def _typing_accessory(self) -> Any:
        before = design.label(VS_TYPING_AT, Style.CALLOUT, secondary=True)
        field = AppKit.NSTextField.textFieldWithString_("")
        field.setFont_(design.digits(Style.CALLOUT))
        field.setAlignment_(AppKit.NSTextAlignmentRight)
        field.setControlSize_(AppKit.NSControlSizeSmall)
        field.setTarget_(self.target)
        field.setAction_("typed:")
        field.setAccessibilityLabel_(TYPING_LABEL)
        field.setTranslatesAutoresizingMaskIntoConstraints_(False)
        field.widthAnchor().constraintEqualToConstant_(FIELD_W).setActive_(True)
        stepper = AppKit.NSStepper.alloc().init()
        stepper.setControlSize_(AppKit.NSControlSizeSmall)
        stepper.setIncrement_(settings_page.TYPING.step)
        stepper.setValueWraps_(False)
        stepper.setAutorepeat_(True)
        stepper.setTarget_(self.target)
        stepper.setAction_("stepped:")
        stepper.setAccessibilityLabel_(TYPING_LABEL)
        after = design.label(WPM, Style.CALLOUT, secondary=True)
        design.silent(after)
        self.field, self.stepper = field, stepper
        return design.horizontal([before, field, stepper, after], spacing=SPACE_XS)

    def _apps(self) -> Any:
        views: list[Any] = []
        self.app_separators: list[Any] = []
        for n in range(TOP_APPS):
            if n:
                line = design.separator()
                self.app_separators.append(line)
                views.append(line)
            row = _app_row()
            self.app_rows.append(row)
            views.append(row.view)
        stack = design.vertical(views, spacing=0.0)
        stack.setDetachesHiddenViews_(True)
        stack.setEdgeInsets_(AppKit.NSEdgeInsets(SPACE_XS, SPACE_L, SPACE_XS, SPACE_L))
        for view in views:
            view.setTranslatesAutoresizingMaskIntoConstraints_(False)
            view.widthAnchor().constraintEqualToAnchor_constant_(stack.widthAnchor(), -2 * SPACE_L).setActive_(True)
        return design.card_box(stack)


def _tile_row(tiles: list[design.StatTile]) -> Any:
    row = design.horizontal([t.view for t in tiles], spacing=SPACE_M)
    row.setDistribution_(AppKit.NSStackViewDistributionFillEqually)
    row.setAlignment_(AppKit.NSLayoutAttributeTop)
    for tile in tiles[1:]:  # Make every tile as tall as the tallest one.
        tile.view.heightAnchor().constraintEqualToAnchor_(tiles[0].view.heightAnchor()).setActive_(True)
    return row


def _app_row() -> AppRow:
    icon = AppKit.NSImageView.alloc().init()
    icon.setImageScaling_(AppKit.NSImageScaleProportionallyUpOrDown)
    icon.setTranslatesAutoresizingMaskIntoConstraints_(False)
    icon.widthAnchor().constraintEqualToConstant_(APP_ICON_PT).setActive_(True)
    icon.heightAnchor().constraintEqualToConstant_(APP_ICON_PT).setActive_(True)
    name = design.label("", Style.BODY)
    name.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
    name.setContentCompressionResistancePriority_forOrientation_(
        AppKit.NSLayoutPriorityDefaultLow, AppKit.NSLayoutConstraintOrientationHorizontal
    )
    bar = design.share_bar(0.0)
    bar.widthAnchor().constraintEqualToConstant_(SHARE_BAR_W).setActive_(True)
    count = design.label("", Style.CALLOUT, secondary=True)
    count.setFont_(design.digits(Style.CALLOUT))
    count.setAlignment_(AppKit.NSTextAlignmentRight)
    count.setTranslatesAutoresizingMaskIntoConstraints_(False)
    count.widthAnchor().constraintEqualToConstant_(COUNT_W).setActive_(True)
    view = design.horizontal([icon, name, design.spacer(), bar, count], spacing=SPACE_S)
    view.setCustomSpacing_afterView_(SPACE_M, bar)
    view.heightAnchor().constraintEqualToConstant_(APP_ROW_PT).setActive_(True)
    design.silent(icon, name, count)
    icon.setAccessibilityElement_(False)
    view.setAccessibilityElement_(True)  # Each app is one element, such as "Mail, 4,210 words".
    view.setAccessibilityRole_(AppKit.NSAccessibilityStaticTextRole)
    return AppRow(view, icon, name, bar, count)
