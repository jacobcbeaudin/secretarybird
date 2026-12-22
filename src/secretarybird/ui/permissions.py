"""Show the Permissions page, with each grant's state and how to turn it on."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any, override

import AppKit
import objc

from secretarybird import keys, logs
from secretarybird.macos import grants, runloop, timers
from secretarybird.macos.grants import Grant, MicrophoneAccess, SystemAudioAccess
from secretarybird.ui import design
from secretarybird.ui.design import SPACE_L, SPACE_M, SPACE_S, SPACE_XL, SPACE_XS, Style, announce
from secretarybird.ui.shell import PERMISSIONS, Page, PageFactory, Shell

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

GRANT_POLL_S = 0.5
MIC_FRESH_POLL_S = 2.0  # Reading the microphone grant starts a process, so it is polled less often.
# If there is no answer by then and macOS still reports the grant as not asked, the app is not in the list.
MIC_ANSWER_WAIT_S = 5.0
WORKER_NAME = "grant-read"

ROWS = (Grant.MICROPHONE, Grant.ACCESSIBILITY, Grant.INPUT_MONITORING)  # In the order onboarding asks for them.
# System Audio Recording has a row only while `pause_media` is on, and has no onboarding screen.
WITH_PAUSE_MEDIA = (*ROWS, Grant.SYSTEM_AUDIO)
RELAUNCH_GRANTS = frozenset({Grant.INPUT_MONITORING, Grant.SYSTEM_AUDIO})  # These take effect only after a relaunch.

# The names used in state.json's onboarding.seen_on.
SEEN_KEYS = {
    Grant.MICROPHONE: "microphone",
    Grant.ACCESSIBILITY: "accessibility",
    Grant.INPUT_MONITORING: "input_monitoring",
    Grant.SYSTEM_AUDIO: "system_audio",
}
# tccutil adds the kTCCService prefix to these names. ListenEvent is Input Monitoring.
TCC_SERVICE = {
    Grant.MICROPHONE: "Microphone",
    Grant.ACCESSIBILITY: "Accessibility",
    Grant.INPUT_MONITORING: "ListenEvent",
    Grant.SYSTEM_AUDIO: "AudioCapture",
}

WHY = {
    Grant.MICROPHONE: "Hears you while you hold {key}, and a moment after.",
    Grant.ACCESSIBILITY: "Pastes your words where the cursor is.",
    Grant.INPUT_MONITORING: "Notices {key} in other apps. Never records your typing.",
    Grant.SYSTEM_AUDIO: "Tells whether music or video is playing, so only that is paused. Never saved. Relaunch after.",
}
SYMBOL = {
    Grant.MICROPHONE: "mic.fill",
    Grant.ACCESSIBILITY: "accessibility",
    Grant.INPUT_MONITORING: "keyboard.fill",
    Grant.SYSTEM_AUDIO: "waveform",
}
# These match the colours System Settings uses for each pane.
BADGE_TINT = {
    Grant.MICROPHONE: "systemOrangeColor",
    Grant.ACCESSIBILITY: "systemBlueColor",
    Grant.INPUT_MONITORING: "systemGrayColor",
    Grant.SYSTEM_AUDIO: "systemTealColor",
}
DEFAULT_KEY = keys.NAMES["right_option"].symbol
WAIT_S = 30.0  # If a grant was asked this long ago and is still off, stop waiting and open the help.


class GrantState(StrEnum):
    ON = "on"
    OFF = "off"
    ASKED = "asked"  # Asked in this run but not on yet.
    DENIED = "denied"  # Only for the microphone, when the app is listed but off.
    UNKNOWN = "unknown"  # Unreadable, or not read yet.


class Read(StrEnum):
    """Hold the result of one read of one grant."""

    ON = "on"
    OFF = "off"
    DENIED = "denied"
    UNKNOWN = "unknown"


def from_flag(on: bool | None) -> Read:
    if on is None:
        return Read.UNKNOWN
    return Read.ON if on else Read.OFF


def from_access(access: MicrophoneAccess | None) -> Read:
    if access is None:
        return Read.UNKNOWN
    if access is MicrophoneAccess.GRANTED:
        return Read.ON
    if access is MicrophoneAccess.NOT_ASKED:
        return Read.OFF
    return Read.DENIED  # DENIED or RESTRICTED means the app is listed but off.


@dataclass(frozen=True)
class Reads:
    """Hold the three grant reads. None of them asks macOS for the grant.

    The microphone read starts a process, so it runs on the worker only.
    """

    accessibility: Callable[[], bool | None] = grants.accessibility_granted
    input_monitoring: Callable[[], bool | None] = grants.input_monitoring_granted
    system_audio: Callable[[], SystemAudioAccess | None] = grants.system_audio_access
    microphone: Callable[[], MicrophoneAccess | None] = grants.microphone_now


def from_system_audio(access: SystemAudioAccess | None) -> Read:
    if access is None:
        return Read.UNKNOWN
    return {SystemAudioAccess.GRANTED: Read.ON, SystemAudioAccess.DENIED: Read.DENIED}.get(access, Read.OFF)


def read_all(reads: Reads, *, microphone: bool, system_audio: bool = False) -> dict[Grant, Read]:
    """Read each grant once. A read that raises counts as unknown. System Audio Recording is read only when asked."""
    found: dict[Grant, Read] = {}
    if system_audio:
        try:
            found[Grant.SYSTEM_AUDIO] = from_system_audio(reads.system_audio())
        except Exception:
            found[Grant.SYSTEM_AUDIO] = Read.UNKNOWN
    for grant, read in ((Grant.ACCESSIBILITY, reads.accessibility), (Grant.INPUT_MONITORING, reads.input_monitoring)):
        try:
            found[grant] = from_flag(read())
        except Exception:
            found[grant] = Read.UNKNOWN
    if microphone:
        try:
            found[Grant.MICROPHONE] = from_access(reads.microphone())
        except Exception:
            found[Grant.MICROPHONE] = Read.UNKNOWN
    return found


def start_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name=WORKER_NAME, daemon=True).start()


class Poll:
    """Poll the grants while a view shows, on a timer and whenever the app becomes active."""

    def __init__(self, tick: Callable[[], object], active: Callable[[], object]) -> None:
        self.tick, self.active = tick, active
        self.timer: timers.Timer | None = None
        self.observer: Any = None

    def start(self) -> None:
        if self.timer is None:
            self.timer = timers.repeat(GRANT_POLL_S, self._tick)
        if self.observer is None:
            center = AppKit.NSNotificationCenter.defaultCenter()
            self.observer = center.addObserverForName_object_queue_usingBlock_(
                AppKit.NSApplicationDidBecomeActiveNotification,
                None,
                AppKit.NSOperationQueue.mainQueue(),
                self._active,
            )

    def stop(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.observer is not None:
            AppKit.NSNotificationCenter.defaultCenter().removeObserver_(self.observer)
            self.observer = None

    def _tick(self) -> bool:
        self.tick()
        return False  # Keep repeating until `stop`.

    def _active(self, _note: object) -> None:
        self.active()


class Reader:
    """Read the grants on a short-lived worker, one read at a time, and deliver them on the main thread."""

    def __init__(
        self,
        reads: Reads,
        on_main: Callable[[Callable[[], None]], None],
        deliver: Callable[[dict[Grant, Read]], None],
        *,
        clock: Callable[[], float] = time.monotonic,
        start: Callable[[Callable[[], None]], None] = start_thread,
        system_audio: bool = False,
    ) -> None:
        self.reads, self.on_main, self.deliver, self.clock, self.start = reads, on_main, deliver, clock, start
        self.system_audio = system_audio
        self.busy = False  # Only the main thread touches this, so it needs no lock.
        self._mic_at: float | None = None
        self._mic_wanted = False

    def refresh(self, *, microphone: bool = False) -> bool:
        """Start one read. Return False when a read is already in flight."""
        self._mic_wanted = self._mic_wanted or microphone
        if self.busy:
            return False
        now = self.clock()
        with_mic = self._mic_wanted or self._mic_at is None or now - self._mic_at >= MIC_FRESH_POLL_S
        if with_mic:
            self._mic_at, self._mic_wanted = now, False
        self.busy = True
        try:
            self.start(lambda: self._work(microphone=with_mic))
        except Exception:
            self.busy = False
            raise
        return True

    def _work(self, *, microphone: bool) -> None:
        found = read_all(self.reads, microphone=microphone, system_audio=self.system_audio)
        self.on_main(lambda: self._done(found))

    def _done(self, found: dict[Grant, Read]) -> None:
        self.busy = False
        self.deliver(found)


class RowTone(StrEnum):
    OK = "ok"  # Shown as checkmark.circle.fill in SUCCESS.
    SIGNAL = "signal"  # Shown as exclamationmark.circle.fill in SIGNAL.
    NEUTRAL = "neutral"  # Shown as questionmark.circle in the secondary label colour.
    PENDING = "pending"  # On but waiting for a relaunch, shown as arrow.clockwise.circle in the secondary colour.


class Do(StrEnum):
    SET_UP = "set_up"
    OPEN_SETTINGS = "open_settings"
    ASK_AGAIN = "ask_again"
    FIX = "fix"
    RELAUNCH = "relaunch"


CHECKING = "Checking…"
ON = "On"
OFF = "Off"
RELAUNCH_TO_USE = "On. Relaunch to use it"
OUT_OF_DATE = "Off (System Settings may still show it on)"
UNREADABLE = "Check in System Settings"
ASKED = "Asked. Turn it on in System Settings"
WAITING = "Waiting for your answer"
NOT_LISTED = "Not in the list"
DENIED = "Off in System Settings"

TURN_ON = "Turn On…"
RELAUNCH = "Relaunch"
# VoiceOver labels for the buttons. The title alone does not say which card the button is in.
BUTTON_LABEL = {
    Do.SET_UP: "Turn On {grant}",
    Do.OPEN_SETTINGS: "Turn On {grant}",
    Do.ASK_AGAIN: "Turn On {grant}",
    Do.FIX: "Turn On {grant}",
    Do.RELAUNCH: "Relaunch to use {grant}",
}

ADD_STEP = (
    "Not in the list? Drag the app icon into the Accessibility or Input Monitoring list, or click +, "
    f"press {keys.GO_TO_FOLDER}, paste the path and click Open."
)
ADD_STEP_UNBUNDLED = "Not in the list? Run Secretarybird as the app; a terminal run has no app to add."
PATH_COPIED = f"Path copied. In the list, click +, press {keys.GO_TO_FOLDER} and paste it."
RUN_THEN = {True: "Run this in Terminal, then click Ask Again:", False: "Run this in Terminal, then relaunch:"}
RUN_AS_APP = "Run Secretarybird as the app to reset its entry."
COMMAND_COPIED = "Command copied. Paste it in Terminal; Secretarybird never runs it."


@dataclass(frozen=True)
class Row:
    grant: Grant
    name: str
    why: str
    symbol: str
    state: GrantState
    status: str
    kind: RowTone
    button: Do | None

    @property
    def button_label(self) -> str:
        return "" if self.button is None else BUTTON_LABEL[self.button].format(grant=self.name)


@dataclass(frozen=True)
class AddStep:
    """Describe the step for adding the app by hand, by dragging it or by clicking + and pasting its path."""

    text: str
    path: str  # This is "" when the app is unbundled.


@dataclass(frozen=True)
class Line:
    heading: str
    text: str
    bold: bool = False


@dataclass(frozen=True)
class Recovery:
    """List what to try when a grant will not come on."""

    grant: Grant
    lines: tuple[Line, ...]
    command: str  # Shown for copying and never run. This is "" when there is no bundle id.


def reset_command(grant: Grant, bundle_id: str | None) -> str:
    return "" if bundle_id is None or not bundle_id else f"tccutil reset {TCC_SERVICE[grant]} {bundle_id}"


def request(grant: Grant, answered: Callable[[bool], None]) -> None:
    """Ask macOS for a grant. Call this only from a click.

    The microphone's answer is passed to `answered` on the main thread.
    """
    if grant is Grant.MICROPHONE:

        def said(granted: bool) -> None:
            grants.say_microphone_answer(granted)
            answered(granted)

        grants.request_microphone(answered=said)
    elif grant is Grant.ACCESSIBILITY:
        grants.request_accessibility()
    elif grant is Grant.SYSTEM_AUDIO:
        grants.request_system_audio()
    else:
        grants.request_input_monitoring()


@dataclass(frozen=True)
class Actions:
    """Hold what the page's buttons do outside the model."""

    request: Callable[[Grant, Callable[[bool], None]], object]
    open_settings: Callable[[Grant], object]
    relaunch: Callable[[], str]  # Returns why it could not relaunch, or "".
    copy: Callable[[str], object]
    remember: Callable[[tuple[str, ...]], object] = lambda _seen: None  # Takes SEEN_KEYS names.
    # Opens the grant's onboarding screen. With None, the page asks for the grant and then opens Settings.
    set_up: Callable[[Grant], object] | None = None


def seen_from_keys(keys: Iterable[str]) -> set[Grant]:
    """Convert state.json's seen_on names to grants, leaving out unknown names."""
    by_key = {key: grant for grant, key in SEEN_KEYS.items()}
    return {by_key[key] for key in keys if key in by_key}


@dataclass
class GrantModel:
    """Track each grant's state and what the page says and does about it. Use it on the main thread only."""

    actions: Actions
    # Grants that were on in this or an earlier run. If one of them is off now, it is out of date.
    seen_on: set[Grant] = field(default_factory=set)
    off_at_start: frozenset[Grant] = frozenset()
    app_path: Path | None = None
    bundle_id: str | None = None
    key: str = DEFAULT_KEY  # The dictation key's symbol.
    unbundled: bool = False  # True for a terminal run, which has no app to grant.
    clock: Callable[[], float] = time.monotonic
    rows: tuple[Grant, ...] = ROWS
    reads: dict[Grant, Read] = field(default_factory=dict)
    asked_at: dict[Grant, float] = field(default_factory=dict)
    answered: set[Grant] = field(default_factory=set)
    off_in_run: set[Grant] = field(default_factory=set)
    focus: Grant | None = None  # The grant whose recovery lines are shown.
    note: str = ""  # Says what the last button did.
    _shown: tuple[list[Row], Recovery | None] | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.off_in_run |= set(self.off_at_start)

    def apply(self, found: Mapping[Grant, Read]) -> bool:
        """Take a worker's reads. Return True when what the page shows changed."""
        self.reads.update(found)
        newly_seen = {g for g, read in found.items() if read is Read.ON and g not in self.seen_on}
        self.off_in_run |= {g for g, read in found.items() if read in {Read.OFF, Read.DENIED}}
        if newly_seen:
            self.seen_on |= newly_seen
            self.actions.remember(self.seen_keys())
        if self.focus is not None and self.state(self.focus) is GrantState.ON:
            self.focus = None
        now = (self.rows_now(), self.recovery())
        changed, self._shown = now != self._shown, now
        return changed

    def tick(self) -> bool:
        """Update for the passing of time. Return True when what the page shows changed."""
        return self.apply({})

    def microphone_answered(self, granted: bool) -> None:
        """Take the answer to the microphone request and show it before the next read."""
        self.answered.add(Grant.MICROPHONE)
        self.apply({Grant.MICROPHONE: Read.ON if granted else Read.DENIED})

    def became_active(self) -> None:
        """Focus a grant that was asked for and is still off, so that its recovery lines show."""
        if self.focus is None:
            self.focus = next((g for g in self.rows if g in self.asked_at and self._off(g)), None)

    def seen_keys(self) -> tuple[str, ...]:
        return tuple(SEEN_KEYS[g] for g in WITH_PAUSE_MEDIA if g in self.seen_on)

    def _off(self, grant: Grant) -> bool:
        return self.state(grant) in {GrantState.OFF, GrantState.ASKED, GrantState.DENIED}

    def state(self, grant: Grant) -> GrantState:
        read = self.reads.get(grant, Read.UNKNOWN)
        if read is Read.ON:
            return GrantState.ON
        if read is Read.DENIED:
            return GrantState.DENIED
        if read is Read.UNKNOWN:
            return GrantState.UNKNOWN
        return GrantState.ASKED if grant in self.asked_at else GrantState.OFF

    def out_of_date(self, grant: Grant) -> bool:
        """Return whether a grant was on before and is off now.

        After a rebuild, System Settings can show a grant as on while macOS refuses it.
        """
        return grant in self.seen_on and self.state(grant) in {GrantState.OFF, GrantState.ASKED}

    def needs_relaunch(self, grant: Grant) -> bool:
        return grant in RELAUNCH_GRANTS and self.state(grant) is GrantState.ON and grant in self.off_in_run

    def not_listed(self, grant: Grant) -> bool:
        asked = self.asked_at.get(grant)
        return (
            grant is Grant.MICROPHONE
            and asked is not None
            and grant not in self.answered
            and self.state(grant) is GrantState.ASKED
            and self.clock() - asked >= MIC_ANSWER_WAIT_S
        )

    def waiting(self, grant: Grant) -> bool:
        return (
            grant is Grant.MICROPHONE
            and grant in self.asked_at
            and grant not in self.answered
            and self.state(grant) is GrantState.ASKED
            and not self.not_listed(grant)
        )

    def asked_long_ago(self, grant: Grant) -> bool:
        asked = self.asked_at.get(grant)
        return asked is not None and self._off(grant) and self.clock() - asked >= WAIT_S

    def missing(self) -> bool:
        """Return whether any row is not on or is waiting for a relaunch."""
        return any(self.state(g) is not GrantState.ON or self.needs_relaunch(g) for g in self.rows)

    def row(self, grant: Grant) -> Row:
        status, kind, button = self._status(grant)
        why = WHY[grant].format(key=self.key)
        return Row(grant, str(grant), why, SYMBOL[grant], self.state(grant), status, kind, button)

    def rows_now(self) -> list[Row]:
        return [self.row(g) for g in self.rows]

    def _status(self, grant: Grant) -> tuple[str, RowTone, Do | None]:
        """Return the status word, its tone and the button, taken from the first rule that holds."""
        state = self.state(grant)
        settings = Do.SET_UP if self._has_screen(grant) else Do.OPEN_SETTINGS
        rules: tuple[tuple[bool, tuple[str, RowTone, Do | None]], ...] = (
            (self.needs_relaunch(grant), (RELAUNCH_TO_USE, RowTone.PENDING, Do.RELAUNCH)),
            (state is GrantState.ON, (ON, RowTone.OK, None)),
            (grant not in self.reads, (CHECKING, RowTone.NEUTRAL, None)),
            (state is GrantState.UNKNOWN, (UNREADABLE, RowTone.NEUTRAL, Do.OPEN_SETTINGS)),
            (self.out_of_date(grant), (OUT_OF_DATE, RowTone.SIGNAL, Do.FIX)),
            (self.not_listed(grant), (NOT_LISTED, RowTone.SIGNAL, Do.ASK_AGAIN)),
            (self.waiting(grant), (WAITING, RowTone.NEUTRAL, None)),
            (state is GrantState.DENIED, (DENIED, RowTone.SIGNAL, settings)),
            (state is GrantState.ASKED, (ASKED, RowTone.SIGNAL, settings)),
        )
        return next((shown for holds, shown in rules if holds), (OFF, RowTone.SIGNAL, Do.SET_UP))

    def add_step(self) -> AddStep:
        if self.app_path is None:
            return AddStep(ADD_STEP_UNBUNDLED, "")
        return AddStep(ADD_STEP, str(self.app_path))

    def recovery(self) -> Recovery | None:
        """Return the focused grant's recovery lines, or else those of an out-of-date or unlisted grant."""
        grant = self.focus
        if grant is None:
            grant = next((g for g in self.rows if self.out_of_date(g) or self.not_listed(g)), None)
        if grant is None or self.state(grant) is GrantState.ON:
            return None
        command = reset_command(grant, self.bundle_id)
        run = RUN_THEN[grant is Grant.MICROPHONE] if command else RUN_AS_APP
        if grant is Grant.MICROPHONE:
            lines = (
                Line("Not in the list?", "macOS adds Secretarybird only when it asks. Click Ask Again.", bold=True),
                Line("Still nothing?", run),
            )
        else:
            stale = Line(
                "On, but not working?",
                "Select Secretarybird, click the minus button, then add it again (drag or +).",
                bold=self.out_of_date(grant),
            )
            lines = (stale, Line("Still stuck?", run))
        return Recovery(grant, lines, command)

    def click(self, grant: Grant) -> None:
        do = self.row(grant).button
        self.note = ""
        if do is None:
            return
        if do is Do.RELAUNCH:
            self.note = self.actions.relaunch()
        elif do is Do.FIX:
            self.focus = grant
            self._set_up_or(grant, self.actions.open_settings)
        elif do is Do.ASK_AGAIN:
            self.focus = grant
            self._ask(grant)
        elif do is Do.OPEN_SETTINGS:
            self.actions.open_settings(grant)
        elif (set_up := self.actions.set_up) is not None and grant in ROWS:
            set_up(grant)
        elif grant in self.asked_at:
            self.actions.open_settings(grant)
        else:
            self._ask(grant)

    def _has_screen(self, grant: Grant) -> bool:
        """Return whether Set Up opens an onboarding screen for the grant. System Audio Recording has none."""
        return self.actions.set_up is not None and grant in ROWS

    def _set_up_or(self, grant: Grant, fallback: Callable[[Grant], object]) -> None:
        set_up = self.actions.set_up
        (set_up if set_up is not None and grant in ROWS else fallback)(grant)

    def _ask(self, grant: Grant) -> None:
        self.asked_at[grant] = self.clock()
        self.answered.discard(grant)

        def answer(granted: bool) -> None:
            if grant is Grant.MICROPHONE:
                self.microphone_answered(granted)

        self.actions.request(grant, answer)

    def copy_path(self) -> None:
        path = self.add_step().path
        if path:
            self.actions.copy(path)
            self.note = PATH_COPIED

    def copy_command(self) -> None:
        found = self.recovery()
        if found is not None and found.command:
            self.actions.copy(found.command)
            self.note = COMMAND_COPIED


class CardState(StrEnum):
    ON = "on"
    OFF = "off"
    WAITING = "waiting"
    RELAUNCH = "relaunch"
    STALE = "stale"
    CHECKING = "checking"
    UNBUNDLED = "unbundled"


RELAUNCH_LINE = "On. Relaunch Secretarybird to start using it."
STALE_LINE = "Off, though System Settings may show it on. Turn it off and on again."
UNBUNDLED_LINE = "Run Secretarybird as the app to grant this."
WAITING_LINE = "Waiting for System Settings"
CHECKING_LINE = "Checking…"
MISSING_LINE = "Dictation works once every row shows a check."


@dataclass(frozen=True)
class Card:
    """Hold what one card shows."""

    grant: Grant
    name: str
    state: CardState
    line: str
    status: str = ""  # Shown beside the check or the spinner.
    button: str = ""
    button_label: str = ""
    prominent: bool = False  # True for the first card with a button.

    @property
    def signal(self) -> bool:
        return self.state is CardState.STALE


def card(model: GrantModel, row: Row) -> Card:
    """Turn a row into its card, using the first rule that holds."""
    grant, why = row.grant, row.why
    asked = grant in model.asked_at and row.state is GrantState.ASKED
    waiting = model.waiting(grant) or (asked and not model.not_listed(grant) and not model.asked_long_ago(grant))
    rules: tuple[tuple[bool, CardState, str, str], ...] = (
        (row.button is Do.RELAUNCH, CardState.RELAUNCH, RELAUNCH_LINE, ""),
        (row.state is GrantState.ON, CardState.ON, why, ON),
        (grant not in model.reads, CardState.CHECKING, why, CHECKING_LINE),
        (model.unbundled, CardState.UNBUNDLED, UNBUNDLED_LINE, ""),
        (model.out_of_date(grant), CardState.STALE, STALE_LINE, ""),
        (waiting, CardState.WAITING, why, WAITING_LINE),
    )
    state, line, status = next(((s, li, st) for holds, s, li, st in rules if holds), (CardState.OFF, why, ""))
    button = BUTTON_BUTTONS.get(state, "")
    return Card(grant, row.name, state, line, status, button, row.button_label if button else "")


BUTTON_BUTTONS = {CardState.RELAUNCH: RELAUNCH, CardState.STALE: TURN_ON, CardState.OFF: TURN_ON}


def cards(model: GrantModel) -> list[Card]:
    made = [card(model, row) for row in model.rows_now()]
    first = next((c.grant for c in made if c.button), None)
    return [replace(c, prominent=c.grant is first) for c in made]


def needing(model: GrantModel) -> int:
    """Count the cards that need the user."""
    return sum(c.state is not CardState.ON for c in cards(model))


@dataclass(frozen=True)
class Summary:
    symbol: str
    tone: RowTone
    title: str
    line: str


def summary(model: GrantModel) -> Summary:
    """Return the line above the cards, which says checking, all set, or how many need the user."""
    if any(g not in model.reads for g in model.rows):
        return Summary("ellipsis.circle", RowTone.NEUTRAL, "Checking permissions…", "This takes a moment.")
    count = needing(model)
    if not count:
        line = "Secretarybird can hear you, paste for you and notice the key."
        return Summary("checkmark.seal.fill", RowTone.OK, "All set", line)
    title = f"{count} of {len(model.rows)} " + ("needs you" if count == 1 else "need you")
    return Summary("exclamationmark.circle.fill", RowTone.SIGNAL, title, MISSING_LINE)


def fold_opens(model: GrantModel) -> bool:
    """Return whether the help opens by itself.

    It opens when there are recovery lines or a grant was asked long ago.
    """
    return model.recovery() is not None or any(model.asked_long_ago(g) for g in model.rows)


SUMMARY_SYMBOL_PT = 28.0
CHECK_PT = 20.0
ICON_PT = 48.0
COPY_PATH = "Copy Path"
COPY_COMMAND = "Copy Command"
COPY_PATH_KEY = "c"  # ⇧⌘C
COPY_COMMAND_KEY = "t"  # ⇧⌘T
FOLD_TITLE = "Still not working?"
ICON_LABEL = "Secretarybird app icon. Drag into the list, or use Copy Path and the + button."
ON_ANNOUNCEMENT = "{grant} is on"
DRAG_COPY = 1  # NSDragOperationCopy
COMMAND_RADIUS = design.RADIUS_KEYCAP


def status_color(kind: RowTone) -> Any:
    return design.status_color(ok=kind is RowTone.OK, signal=kind is RowTone.SIGNAL)


def badge_tint(grant: Grant, display: design.Display) -> Any:
    if grant is Grant.INPUT_MONITORING and display.increase_contrast:
        return AppKit.NSColor.darkGrayColor()
    return getattr(AppKit.NSColor, BADGE_TINT[grant])()


class SBPermissionsTarget(AppKit.NSObject):
    """Receive the actions of the page's buttons."""

    page: PermissionsPage

    def rowButton_(self, sender: Any) -> None:
        grant = self.page.model.rows[int(sender.tag())]
        self.page.act("button", lambda: self.page.click(grant))

    def copyPath_(self, _sender: object) -> None:
        self.page.act("copy_path", self.page.model.copy_path)

    def copyCommand_(self, _sender: object) -> None:
        self.page.act("copy_command", self.page.model.copy_command)

    def fold_(self, sender: Any) -> None:
        self.page.act("fold", lambda: self.page.set_fold(open_=bool(sender.state())))


class SBAppIcon(AppKit.NSImageView, protocols=[objc.protocolNamed("NSDraggingSource")]):
    """Show the app's icon, which drags the app's file URL so it can be dropped into a list in System Settings."""

    path: str = ""

    def mouseDown_(self, event: Any) -> None:
        if not self.path:
            return
        item = drag_item(self.path, self.bounds(), self.image())
        self.beginDraggingSessionWithItems_event_source_([item], event, self)

    def draggingSession_sourceOperationMaskForDraggingContext_(self, _session: object, _context: int) -> int:
        return DRAG_COPY


def drag_item(path: str, frame: Any, image: Any) -> Any:
    """Return an NSDraggingItem for the file URL of `path`."""
    item = AppKit.NSDraggingItem.alloc().initWithPasteboardWriter_(AppKit.NSURL.fileURLWithPath_(path))
    item.setDraggingFrame_contents_(frame, image)
    return item


class PermissionsPage(Page):
    """Show `GrantModel` as a thin page with little logic of its own, polling the grants while the page shows."""

    def __init__(
        self,
        model: GrantModel,
        reads: Reads,
        *,
        on_main: Callable[[Callable[[], None]], None],
        attention: Callable[[bool], None] = lambda _on: None,
        start: Callable[[Callable[[], None]], None] = start_thread,
    ) -> None:
        self.model, self.attention = model, attention
        self.reader = Reader(
            reads,
            on_main,
            self.delivered,
            clock=model.clock,
            start=start,
            system_audio=Grant.SYSTEM_AUDIO in model.rows,
        )
        self.visible: Callable[[], bool] = self._window_visible  # The poll skips its reads while this is False.
        self.announced: list[str] = []
        self.target: Any = SBPermissionsTarget.alloc().init()
        self.target.page = self
        self.polling = Poll(lambda: self.act("timer", self.poll), lambda: self.act("became_active", self.became_active))
        self._view: Any = None
        self.cards: dict[Grant, design.PermissionCard] = {}
        self.parts: dict[Grant, dict[str, Any]] = {}
        self._drawn: dict[Grant, Card] = {}
        self._summary_drawn: Summary | None = None
        self._recovery_drawn: Recovery | bool | None = False  # False means it was never drawn.
        self._attention_drawn: bool | None = None
        self.fold_open = False
        self._fold_wanted = False
        self._all_on = False
        self.summary_views: dict[str, Any] = {}
        self.disclosure: Any = None
        self.fold: Any = None
        self.recovery_stack: Any = None
        self.command_label: Any = None
        self.copy_command_button: Any = None
        self.add_step: Any = None
        self.icon: Any = None
        self.path_label: Any = None
        self.copy_path_button: Any = None
        self.note_label: Any = None

    @override
    def view(self) -> Any:
        if self._view is None:
            self._build()
            self.redraw()
        return self._view

    @override
    def shown(self, *, focus: bool) -> None:
        self.act("shown", self._start)

    @override
    def hidden(self) -> None:
        self.act("hidden", self.polling.stop)

    def _start(self) -> None:
        self.reader.refresh(microphone=True)
        self.polling.start()

    def poll(self) -> None:
        """Read the grants when the page can be seen, and redraw if the clock changed a row."""
        if self.visible():
            self.reader.refresh()
        if self.model.tick():
            self.redraw()

    def became_active(self) -> None:
        self.model.became_active()
        self.reader.refresh(microphone=True)
        self.redraw()

    def delivered(self, found: dict[Grant, Read]) -> None:
        """Apply the worker's reads on the main thread."""
        self.act("delivered", lambda: self.model.apply(found))

    def _window_visible(self) -> bool:
        window = None if self._view is None else self._view.window()
        return window is not None and bool(window.occlusionState() & AppKit.NSWindowOcclusionStateVisible)

    def click(self, grant: Grant) -> None:
        """Handle a card's button. For a stale grant, also open the help."""
        if self._drawn.get(grant) is not None and self._drawn[grant].state is CardState.STALE:
            self.fold_open = True
        self.model.click(grant)

    def set_fold(self, *, open_: bool) -> None:
        self.fold_open = open_

    def act(self, where: str, work: Callable[[], object]) -> bool:
        """Run `work` and redraw. An error is logged by its type only."""

        def run() -> None:
            work()
            self.redraw()

        return logs.guarded(f"permissions.{where}", run)

    def _build(self) -> None:
        display = design.read_display()
        stack_views = [self._build_summary()]
        cards = []
        for n, grant in enumerate(self.model.rows):
            badge = design.identity_badge(SYMBOL[grant], badge_tint(grant, display), str(grant))
            made = design.permission_card(badge, str(grant))
            self.cards[grant] = made
            self.parts[grant] = self._trailing(n, made)
            cards.append(made.view)
        card_stack = design.vertical(cards, spacing=SPACE_S)
        for view in cards:
            view.setTranslatesAutoresizingMaskIntoConstraints_(False)
            view.widthAnchor().constraintEqualToAnchor_(card_stack.widthAnchor()).setActive_(True)
        self.note_label = design.wrapping(design.label("", Style.CALLOUT, secondary=True, wrapping=True))
        self.disclosure = AppKit.NSButton.alloc().init()
        self.disclosure.setBezelStyle_(AppKit.NSBezelStyleDisclosure)
        self.disclosure.setButtonType_(AppKit.NSButtonTypePushOnPushOff)
        self.disclosure.setTitle_("")
        self.disclosure.setTarget_(self.target)
        self.disclosure.setAction_("fold:")
        self.disclosure.setAccessibilityLabel_(FOLD_TITLE)
        fold_row = design.horizontal([self.disclosure, design.label(FOLD_TITLE)], spacing=SPACE_XS)
        self.fold = self._build_fold()
        stack_views += [card_stack, self.note_label, fold_row, self.fold]
        stack = design.vertical(stack_views, spacing=SPACE_L)
        stack.setDetachesHiddenViews_(True)
        stack.setCustomSpacing_afterView_(SPACE_S, fold_row)
        for view in (card_stack, self.note_label, self.fold):
            view.setTranslatesAutoresizingMaskIntoConstraints_(False)
            view.widthAnchor().constraintEqualToAnchor_(stack.widthAnchor()).setActive_(True)
        self._view = design.scrolling(design.column(stack))

    def _build_summary(self) -> Any:
        image = AppKit.NSImageView.alloc().init()
        title = design.label("", Style.TITLE_3)
        line = design.label("", Style.CALLOUT, secondary=True)
        design.silent(image)
        self.summary_views = {"image": image, "title": title, "line": line}
        return design.horizontal([image, design.vertical([title, line], spacing=2.0)], spacing=SPACE_M)

    def _trailing(self, n: int, made: design.PermissionCard) -> dict[str, Any]:
        """Make a card's status words, check, spinner and button once. Each is shown or hidden by state."""
        status = design.label("", Style.CALLOUT, secondary=True)
        check = AppKit.NSImageView.imageViewWithImage_(design.symbol("checkmark.circle.fill", ON, CHECK_PT))
        check.setContentTintColor_(design.success_color())
        design.silent(check)
        spinner = AppKit.NSProgressIndicator.alloc().init()
        spinner.setStyle_(AppKit.NSProgressIndicatorStyleSpinning)
        spinner.setControlSize_(AppKit.NSControlSizeSmall)
        spinner.setDisplayedWhenStopped_(False)
        spinner.setAccessibilityElement_(False)  # The words beside it say the same.
        button = AppKit.NSButton.buttonWithTitle_target_action_("", self.target, "rowButton:")
        button.setTag_(n)
        for view in (status, check, spinner, button):
            made.trailing.addArrangedSubview_(view)
        made.trailing.setDetachesHiddenViews_(True)
        return {"status": status, "check": check, "spinner": spinner, "button": button}

    def _build_fold(self) -> Any:
        self.recovery_stack = design.vertical([], spacing=SPACE_M)
        step = self.model.add_step()
        made = add_step_view(step.text, step.path, self.target)
        self.add_step, self.icon, self.path_label, self.copy_path_button = made.view, made.icon, made.path, made.copy
        fold = design.vertical([self.recovery_stack, self.add_step], spacing=SPACE_M)
        fold.setDetachesHiddenViews_(True)
        fold.setEdgeInsets_(AppKit.NSEdgeInsets(0.0, SPACE_XL, 0.0, 0.0))
        return fold

    def redraw(self) -> None:
        """Draw the model as it is now, redrawing a card only when it changed."""
        if self._view is None:
            return
        display = design.read_display()
        for shown in cards(self.model):
            if self._drawn.get(shown.grant) != shown:
                self._draw_card(shown, display=display)
        self._draw_summary(summary(self.model))
        self._draw_fold()
        self.note_label.setStringValue_(self.model.note)
        self.note_label.setHidden_(not self.model.note)
        missing = self.model.missing()
        if missing is not self._attention_drawn:
            self._attention_drawn = missing
            self.attention(missing)

    def _draw_card(self, shown: Card, *, display: design.Display) -> None:
        made, parts, before = self.cards[shown.grant], self.parts[shown.grant], self._drawn.get(shown.grant)
        made.line.setStringValue_(shown.line)
        made.line.setTextColor_(design.color(design.SIGNAL) if shown.signal else AppKit.NSColor.secondaryLabelColor())
        parts["status"].setStringValue_(shown.status)
        parts["status"].setHidden_(not shown.status)
        parts["check"].setHidden_(shown.state is not CardState.ON)
        spinning = shown.state in {CardState.WAITING, CardState.CHECKING}
        parts["spinner"].setHidden_(not spinning)
        spinner = parts["spinner"]
        (spinner.startAnimation_ if spinning and not display.reduce_motion else spinner.stopAnimation_)(None)
        button = parts["button"]
        button.setTitle_(shown.button)
        button.setAccessibilityLabel_(shown.button_label)
        button.setToolTip_(shown.button_label)
        button.setHidden_(not shown.button)
        design.prominent(button, on=shown.prominent)
        if before is not None and before.state is not CardState.ON and shown.state is CardState.ON:
            text = ON_ANNOUNCEMENT.format(grant=shown.name)
            self.announced.append(text)
            announce(made.view, text)
        self._drawn[shown.grant] = shown

    def _draw_summary(self, shown: Summary) -> None:
        if shown == self._summary_drawn:
            return
        self._summary_drawn = shown
        views = self.summary_views
        views["image"].setImage_(design.symbol(shown.symbol, shown.title, SUMMARY_SYMBOL_PT))
        views["image"].setContentTintColor_(status_color(shown.tone))
        views["title"].setStringValue_(shown.title)
        views["line"].setStringValue_(shown.line)

    def _draw_fold(self) -> None:
        """Open the help when it is wanted, and close it when every grant comes on."""
        wanted = fold_opens(self.model)
        if wanted and not self._fold_wanted:
            self.fold_open = True
        self._fold_wanted = wanted
        all_on = not self.model.missing()
        if all_on and not self._all_on:  # Close it once as the last grant turns on, not on every poll after.
            self.fold_open = False
        self._all_on = all_on
        self.disclosure.setState_(1 if self.fold_open else 0)
        self.fold.setHidden_(not self.fold_open)
        self.add_step.setHidden_(all_on)
        self._draw_recovery(self.model.recovery())

    def _draw_recovery(self, recovery: Recovery | None) -> None:
        if recovery == self._recovery_drawn:
            return
        self._recovery_drawn = recovery
        made = fill_recovery(self.recovery_stack, recovery, self.target)
        self.command_label, self.copy_command_button = made.command, made.copy


@dataclass
class AddStepViews:
    """Hold the views of the add-by-hand step."""

    view: Any
    icon: Any
    path: Any
    copy: Any


def add_step_view(text: str, path: str, target: Any) -> AddStepViews:
    """Build the add-by-hand step for Permissions and onboarding. `target` must handle `copyPath:`."""
    icon = SBAppIcon.alloc().init()
    icon.path = path
    if path:
        image = AppKit.NSWorkspace.sharedWorkspace().iconForFile_(path)
        image.setSize_((ICON_PT, ICON_PT))
        icon.setImage_(image)
    icon.setAccessibilityLabel_(ICON_LABEL)
    icon.setToolTip_(ICON_LABEL)
    icon.setTranslatesAutoresizingMaskIntoConstraints_(False)
    for anchor in (icon.widthAnchor(), icon.heightAnchor()):
        anchor.constraintEqualToConstant_(ICON_PT).setActive_(True)
    line = design.wrapping(design.label(text, Style.CALLOUT, secondary=True, wrapping=True))
    where = design.label(path, Style.SUBHEADLINE, secondary=True)
    where.setSelectable_(True)
    where.setLineBreakMode_(AppKit.NSLineBreakByTruncatingMiddle)
    design.wrapping(where)
    copy = key_button(COPY_PATH, "copyPath:", COPY_PATH_KEY, target)
    words = design.vertical([line, where, copy], spacing=SPACE_S)
    words.setDetachesHiddenViews_(True)
    for view in (icon, where, copy):
        view.setHidden_(not path)
    return AddStepViews(design.horizontal([icon, words], spacing=SPACE_L), icon, where, copy)


@dataclass
class RecoveryViews:
    """Hold the command's label and Copy Command button, when there is a command."""

    command: Any = None
    copy: Any = None


def fill_recovery(stack: Any, recovery: Recovery | None, target: Any) -> RecoveryViews:
    """Refill `stack` with the recovery lines and command. `target` must handle `copyCommand:`."""
    for view in list(stack.arrangedSubviews()):
        stack.removeArrangedSubview_(view)
        view.removeFromSuperview()
    stack.setHidden_(recovery is None)
    if recovery is None:
        return RecoveryViews()
    grid = AppKit.NSGridView.gridViewWithNumberOfColumns_rows_(2, 0)
    grid.setColumnSpacing_(SPACE_M)
    grid.setRowSpacing_(SPACE_S)
    for line in recovery.lines:
        heading = design.label(line.heading, Style.HEADLINE if line.bold else Style.BODY)
        text = design.wrapping(design.label(line.text, wrapping=True))
        if line.bold:
            text.setFont_(AppKit.NSFont.boldSystemFontOfSize_(design.font(Style.BODY).pointSize()))
        grid.addRowWithViews_([heading, text])
    stack.addArrangedSubview_(grid)
    if not recovery.command:
        return RecoveryViews()
    command = design.label(recovery.command)
    command.setFont_(design.mono(Style.BODY))
    command.setSelectable_(True)
    box = design.card_box(design.vertical([command], spacing=0.0))
    box.setCornerRadius_(COMMAND_RADIUS)
    box.contentView().setEdgeInsets_(AppKit.NSEdgeInsets(SPACE_S, SPACE_M, SPACE_S, SPACE_M))
    copy = key_button(COPY_COMMAND, "copyCommand:", COPY_COMMAND_KEY, target)
    stack.addArrangedSubview_(box)
    stack.addArrangedSubview_(copy)
    return RecoveryViews(command, copy)


def key_button(title: str, action: str, key: str, target: Any) -> Any:
    """Return a push button with Cmd-Shift-`key` as its key equivalent."""
    button = AppKit.NSButton.buttonWithTitle_target_action_(title, target, action)
    button.setKeyEquivalent_(key)
    button.setKeyEquivalentModifierMask_(AppKit.NSEventModifierFlagCommand | AppKit.NSEventModifierFlagShift)
    button.setToolTip_(f"{title} ({keys.chord(('command', 'shift'), key)})")
    return button


def page_factory(
    actions: Actions,
    *,
    seen_on: tuple[str, ...],
    off_at_start: frozenset[Grant],
    app_path: Path | None,
    bundle_id: str | None,
    key: str = DEFAULT_KEY,
    reads: Reads | None = None,
    on_main: Callable[[Callable[[], None]], None] = runloop.on_main_queue,
    system_audio: bool = False,
) -> PageFactory:
    """Return the page's factory for the shell."""

    def make(shell: Shell) -> Page:
        model = GrantModel(
            actions,
            seen_on=seen_from_keys(seen_on),
            off_at_start=off_at_start,
            app_path=app_path,
            bundle_id=bundle_id,
            key=key,
            unbundled=app_path is None,
            rows=WITH_PAUSE_MEDIA if system_audio else ROWS,
        )
        return PermissionsPage(
            model,
            reads or Reads(),
            on_main=on_main,
            attention=lambda on: shell.set_attention(PERMISSIONS.name, on=on),
        )

    return make
