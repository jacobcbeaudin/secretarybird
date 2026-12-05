"""Run onboarding: decide what opens at the start, model the set-up screens in plain Python, and draw their window."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

import AppKit

from secretarybird import keys, logs
from secretarybird.dbkey import Outcome
from secretarybird.logs import log
from secretarybird.macos import runloop
from secretarybird.macos.grants import Grant
from secretarybird.model_files import Got, Progress, gb
from secretarybird.ui import design
from secretarybird.ui.design import MARGIN, SPACE_L, SPACE_M, SPACE_S, SPACE_XL, Style, announce
from secretarybird.ui.permissions import (
    ROWS,
    SYMBOL,
    Do,
    GrantModel,
    GrantState,
    Poll,
    Read,
    Reader,
    Reads,
    Recovery,
    add_step_view,
    badge_tint,
    fill_recovery,
    start_thread,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Any

ADVANCE_DELAY_S = 0.4  # A grant's tick shows this long before the next screen.
ADVANCE_DELAY_VO_S = 1.5  # Long enough for VoiceOver to say "Accessibility is on".
RECOVERY_AFTER_S = 20.0  # After this long without the grant, the recovery lines show.
SKIPPED_ACCESSIBILITY = "accessibility"  # The value stored in state.json's onboarding.skipped.


class Screen(StrEnum):
    RECOVERY = "recovery"
    MICROPHONE = "microphone"
    ACCESSIBILITY = "accessibility"
    INPUT_MONITORING = "input_monitoring"
    RELAUNCH = "relaunch"
    MODEL = "model"
    TRY_IT = "try_it"


GRANT_OF = {
    Screen.MICROPHONE: Grant.MICROPHONE,
    Screen.ACCESSIBILITY: Grant.ACCESSIBILITY,
    Screen.INPUT_MONITORING: Grant.INPUT_MONITORING,
}
SCREEN_OF = {grant: screen for screen, grant in GRANT_OF.items()}
MISSING = frozenset({Read.OFF, Read.DENIED})  # An unreadable grant is left to the Permissions page.


class Opens(StrEnum):
    NOTHING = "nothing"
    RESTORE = "restore"  # No key opens the history.
    SETTINGS = "settings"  # The history cannot open, so the start stops.
    PERMISSIONS = "permissions"  # A grant is missing after onboarding. The page opens without focus.
    ONBOARDING = "onboarding"


@dataclass(frozen=True)
class Found:
    """Hold what the start found, for `at_start`."""

    reads: Mapping[Grant, Read]
    outcome: Outcome
    recovery: bool = False  # dbkey.show_recovery
    practiced: bool = False  # True after Try it or Skip Practice, or when the history holds a dictation.
    skipped_accessibility: bool = False
    login_start: bool = False
    model_missing: bool = False


@dataclass(frozen=True)
class Opening:
    opens: Opens
    screens: tuple[Screen, ...] = ()
    stops: bool = False  # The start stops before the model because Input Monitoring is off or the history cannot open.


def at_start(found: Found) -> Opening:
    """Decide what opens at this start.

    No step is stored, so a later start resumes from wherever the grants stand.
    """
    if found.outcome is Outcome.CANNOT_OPEN:
        return Opening(Opens.SETTINGS, stops=True)
    if found.outcome is Outcome.ASK:
        return Opening(Opens.RESTORE)
    missing = tuple(
        g
        for g in ROWS
        if found.reads.get(g, Read.UNKNOWN) in MISSING
        and not (g is Grant.ACCESSIBILITY and found.skipped_accessibility)
    )
    stops = found.reads.get(Grant.INPUT_MONITORING, Read.UNKNOWN) in MISSING
    grant_screens = tuple(SCREEN_OF[g] for g in missing) + ((Screen.RELAUNCH,) if stops else ())
    model = (Screen.MODEL,) if found.model_missing else ()  # The model screen can show at any start.
    screens: tuple[Screen, ...] = (Screen.RECOVERY,) if found.recovery else ()
    if found.practiced or found.login_start:
        up = found.recovery or found.model_missing  # The window opens anyway, so the grant screens come too.
        screens += (grant_screens if up else ()) + model
    else:
        screens += (*grant_screens, *model, Screen.TRY_IT)
    if screens:
        return Opening(Opens.ONBOARDING, screens, stops)
    if missing:
        return Opening(Opens.PERMISSIONS, stops=stops)
    return Opening(Opens.NOTHING)


TITLE = {
    Screen.MICROPHONE: "Let Secretarybird hear you",
    Screen.ACCESSIBILITY: "Let Secretarybird type for you",
    Screen.INPUT_MONITORING: "Let Secretarybird notice the key",
    Screen.RELAUNCH: "Relaunch Secretarybird",
    Screen.MODEL: "Download the speech model",
    Screen.TRY_IT: "Try a dictation",
}
WHY = {
    Screen.MICROPHONE: (
        "It listens while you hold the key, and a moment after so the last word is not cut. Each dictation, its "
        "text and its audio, is kept in your history on this Mac, encrypted."
    ),
    Screen.ACCESSIBILITY: (
        f'It pastes your words where the cursor is, with {keys.PASTE}. macOS calls this "control this computer"; '
        "Secretarybird uses it only for that paste."
    ),
    Screen.INPUT_MONITORING: (
        "It watches the keyboard for the dictation key while another app is in front. "
        "It never records, stores or changes what you type."
    ),
    Screen.RELAUNCH: "macOS lets Secretarybird notice the key only after it opens again.",
    Screen.MODEL: (
        "Secretarybird turns speech into text on this Mac with Parakeet, a speech model by NVIDIA. It downloads "
        "once from Hugging Face; after that, Secretarybird works offline."
    ),
    Screen.TRY_IT: "Dictate once in another app, so you know it works.",
}
MIC_ASK = ("Click Allow Microphone.", "In the box macOS shows, click Allow.")
MIC_SETTINGS = ("Click Open Microphone Settings.", "In the list, turn on the switch beside Secretarybird.")
CLICK_OPEN = "Click Open {grant} Settings. If macOS shows a box first, click Open System Settings in it."
TURN_ON = "In the {grant} list, turn on the switch beside Secretarybird, then confirm with Touch ID or your password."
NOT_LISTED = "Not in the list? Drag the icon below into it."
QUIT_AND_REOPEN = "If macOS asks to Quit & Reopen, click Quit & Reopen: setup continues when Secretarybird opens again."
RELAUNCH_STEP = "Click Relaunch Now. Secretarybird quits, opens again, and setup continues."
MODEL_CLICK = "Click Download. The model is {size}."
MODEL_WAIT = "Wait while it downloads: {progress}. If it stops, it goes on from there."
MODEL_FAILED = "The download stopped: {why}. Check the connection, then click Try Again."
TRY_CLICK = "Click Open TextEdit, then click into its page. Any text field in another app works too."
TRY_HOLD = "Hold {key} and say a sentence."
TRY_WAIT = "Wait while the model loads (the menu bar's bird is dimmed), then hold {key} and say a sentence."
TRY_LET_GO = "Let go. Your words appear where you clicked."
SKIP_LINE = f"Skip it, and your words are copied: you paste them with {keys.PASTE}."
TRY_DONE = "Done. Hold {key} anywhere to dictate."
TRY_DONE_LINES = (
    f"Paste your last dictation again: {keys.PASTE_LAST.text}. Copy it: {keys.COPY_LAST.text}.",
    "The bird in the menu bar has your recent dictations.",
    "In History, select a misheard word and choose Add to Dictionary.",
)
OPEN_APP = "Open Secretarybird"
TRY_COPIED = "That went to the clipboard, because Secretarybird was in front. Click into another app first."
TRY_NOT_PASTED = "Nothing was pasted. Hold the key while you speak, then let go."
SETTINGS_BUTTON = "Open {grant} Settings"
PRIMARY = {Screen.RELAUNCH: "Relaunch Now", Screen.MODEL: "Download", Screen.TRY_IT: "Open TextEdit"}
TRY_AGAIN = "Try Again"
MODEL_ANNOUNCED = "The speech model is downloaded"


class Leave(StrEnum):
    """Name the way out of a screen, which is its secondary button or Cmd-Period."""

    LATER = "Later"  # The screen comes back at the next start, a Dock click or Set Up.
    SKIP = "Skip"  # Only for Accessibility. Words are then copied, not pasted.
    SKIP_PRACTICE = "Skip Practice"
    CLOSE = "Close"  # Shown on Try it after a paste.


LEAVE = {Screen.ACCESSIBILITY: Leave.SKIP, Screen.TRY_IT: Leave.SKIP_PRACTICE}


@dataclass(frozen=True)
class Step:
    text: str
    done: bool

    def label(self, number: int) -> str:
        """Return the step's VoiceOver label."""
        return f"Step {number}, {self.text}, {'done' if self.done else 'not done'}"


@dataclass(frozen=True)
class Shown:
    """Describe one screen as the window draws it."""

    screen: Screen
    progress: str  # "2 of 4", or "" when there is only one screen.
    title: str
    why: str
    steps: tuple[Step, ...]
    primary: str  # "" hides the button.
    leave: Leave
    footnote: str = ""
    add_path: str = ""  # "" shows no add step.
    recovery: Recovery | None = None
    note: str = ""


@dataclass(frozen=True)
class Actions:
    relaunch: Callable[[], str]  # Returns why it could not relaunch, or "".
    open_textedit: Callable[[], object]
    practiced: Callable[[], object]  # Writes state.json's onboarding.done.
    skipped: Callable[[], object]  # Adds Accessibility to onboarding.skipped.
    download: Callable[[], object] = lambda: None  # Progress comes back through Flow.model.
    open_app: Callable[[], object] = lambda: None  # Opens the main window on Home.


@dataclass
class Flow:
    """Track one showing of the onboarding screens. Use it on the main thread only."""

    screens: tuple[Screen, ...]
    grants: GrantModel
    actions: Actions
    key: str = "Right ⌥"
    ready: Callable[[], bool] = lambda: True  # True when the loop runs, so Try it can work.
    voiceover: Callable[[], bool] = lambda: False
    model: Callable[[], Progress] = Progress  # Reports the model's download.
    clock: Callable[[], float] = time.monotonic
    at: int = 0
    finished: bool = False  # True when every screen is done, or the user left with Later.
    announcement: str = ""  # The window posts it once, then clears it.
    note: str = ""
    clicked: set[Screen] = field(default_factory=set)
    recording: bool = False
    pasted: bool = False
    advance_at: float | None = None
    began: float = field(default=0.0, init=False)
    entered: float = field(default=0.0, init=False)

    def __post_init__(self) -> None:
        self.began = self.entered = self.clock()
        self._settle()  # The recovery window shows the recovery screen before this flow starts.

    @property
    def screen(self) -> Screen | None:
        return self.screens[self.at] if self.at < len(self.screens) else None

    def satisfied(self, screen: Screen) -> bool:
        """Return whether a screen has nothing left to do."""
        grant = GRANT_OF.get(screen)
        if grant is not None:
            return self.grants.state(grant) is GrantState.ON
        if screen is Screen.RELAUNCH:
            return not self.grants.needs_relaunch(Grant.INPUT_MONITORING)
        if screen is Screen.MODEL:
            return self.model().got is Got.DONE
        return screen is Screen.RECOVERY

    def _settle(self) -> None:
        """Skip the screens with nothing left to do."""
        while (screen := self.screen) is not None and self.satisfied(screen):
            self.at += 1
        if self.screen is None:
            self.finished = True

    def apply(self, found: Mapping[Grant, Read]) -> bool:
        """Take the worker's reads. Return True when what the window shows changed."""
        changed = self.grants.apply(found)
        screen = self.screen
        if screen in GRANT_OF and self.advance_at is None and self.satisfied(screen):
            self.advance_at = self.clock() + (ADVANCE_DELAY_VO_S if self.voiceover() else ADVANCE_DELAY_S)
            self.announcement = f"{GRANT_OF[screen]} is on"
            changed = True
        return changed

    def tick(self) -> bool:
        """Handle the poll timer. Return True when what the window shows changed."""
        changed = self.grants.tick()
        now, screen = self.clock(), self.screen
        if (
            screen in GRANT_OF
            and self.grants.focus is None
            and not self.satisfied(screen)
            and now - self.entered >= RECOVERY_AFTER_S
        ):
            self.grants.focus = GRANT_OF[screen]
            changed = True
        if screen is Screen.MODEL and self.advance_at is None and self.satisfied(screen):
            self.advance_at, self.announcement = now + ADVANCE_DELAY_S, MODEL_ANNOUNCED
            changed = True
        if self.advance_at is not None and now >= self.advance_at:
            self.next_screen("done")
            changed = True
        return changed

    def became_active(self) -> None:
        self.grants.became_active()

    def primary(self) -> None:
        screen = self.screen
        if screen is None:
            return
        self.note = ""
        self.clicked.add(screen)
        grant = GRANT_OF.get(screen)
        if grant is not None:
            self.grants.click(grant)
        elif screen is Screen.RELAUNCH:
            self.note = self.actions.relaunch()
        elif screen is Screen.MODEL:
            self.actions.download()
        elif screen is Screen.TRY_IT and self.pasted:
            self.actions.open_app()
            self.next_screen("opened")
        elif screen is Screen.TRY_IT:
            self.actions.open_textedit()

    def leave(self) -> None:
        """Handle the secondary button, which is Skip, Skip Practice, Close or Later."""
        screen = self.screen
        if screen is None:
            return
        how = self.leave_kind(screen)
        if how is Leave.CLOSE:
            self.next_screen("closed")
        elif how is Leave.SKIP:
            self.actions.skipped()
            self.next_screen("skipped")
        elif how is Leave.SKIP_PRACTICE:
            self.actions.practiced()
            self.next_screen("skipped")
            self._done("skipped")
        else:
            self.later()

    def leave_kind(self, screen: Screen) -> Leave:
        if screen is Screen.TRY_IT and self.pasted:
            return Leave.CLOSE
        return LEAVE.get(screen, Leave.LATER)

    def later(self) -> None:
        """Handle Later, Cmd-W or the close button."""
        if not self.finished:
            self._log_step("later")
            self.finished = True

    @property
    def left(self) -> bool:
        """Return whether the user left with Later while a screen was still to do."""
        return self.finished and self.screen is not None

    def resume(self) -> None:
        """Show the screen the user left again."""
        if self.left:
            self.finished, self.entered, self.advance_at = False, self.clock(), None
            self._settle()

    def copy_path(self) -> None:
        self.grants.copy_path()
        self.note = self.grants.note

    def copy_command(self) -> None:
        self.grants.copy_command()
        self.note = self.grants.note

    def started_recording(self) -> None:
        if self.screen is Screen.TRY_IT:
            self.recording = True

    def dictated(self, outcome: str) -> None:
        """Take a dictation's outcome, never its text, while Try it shows."""
        if self.screen is not Screen.TRY_IT or self.pasted:
            return
        if outcome == "pasted":
            self.pasted = True
            self.note = "\n".join((TRY_DONE.format(key=self.key), *TRY_DONE_LINES))
            self.actions.practiced()
            self._done("practiced")  # The screen stays to teach the rest and offer Open Secretarybird.
        else:
            self.recording = False
            self.note = TRY_COPIED if outcome == "copied" else TRY_NOT_PASTED

    def next_screen(self, how: str) -> None:
        self._log_step(how)
        self.at += 1
        self.entered, self.advance_at, self.note, self.grants.focus = self.clock(), None, "", None
        self._settle()

    def _log_step(self, how: str) -> None:
        screen = self.screen
        if screen is not None:
            seconds = round(self.clock() - self.entered, 1)
            recovery = self.grants.recovery() is not None
            log.info("ui.onboarding_step", screen=str(screen), how=how, seconds=seconds, recovery=recovery)

    def _done(self, how: str) -> None:
        log.info("ui.onboarding_done", how=how, seconds=round(self.clock() - self.began, 1))

    def shown(self) -> Shown | None:
        screen = self.screen
        if screen is None:
            return None
        total = len(self.screens)
        progress = f"{self.at + 1} of {total}" if total > 1 else ""
        leave = self.leave_kind(screen)
        grant = GRANT_OF.get(screen)
        if screen is Screen.MODEL:
            return self._model_shown(progress, leave)
        if grant is None:
            steps = self._other_steps(screen)
            primary = OPEN_APP if self.pasted else "" if self.advance_at is not None else PRIMARY[screen]
            return Shown(screen, progress, TITLE[screen], WHY[screen], steps, primary, leave, note=self.note)
        on = self.satisfied(screen)
        clicked = screen in self.clicked or self.grants.asked_at.get(grant) is not None or on
        if grant is Grant.MICROPHONE:
            words = MIC_SETTINGS if self.grants.state(grant) is GrantState.DENIED else MIC_ASK
            steps = (Step(words[0], clicked), Step(words[1], on))
        else:
            name = str(grant)
            steps = (Step(CLICK_OPEN.format(grant=name), clicked), Step(TURN_ON.format(grant=name), on))
            steps += (Step(NOT_LISTED, on),)
            if grant is Grant.INPUT_MONITORING:
                steps += (Step(QUIT_AND_REOPEN, done=False),)  # macOS shows its box after the grant.
        return Shown(
            screen,
            progress,
            TITLE[screen],
            WHY[screen],
            steps,
            "" if on else self._grant_button(grant),
            leave,
            footnote=SKIP_LINE if leave is Leave.SKIP else "",
            add_path=self.grants.add_step().path if grant is not Grant.MICROPHONE else "",
            recovery=self.grants.recovery(),
            note=self.note,
        )

    def _grant_button(self, grant: Grant) -> str:
        """Return the primary button's title, taken from the grant's Permissions row."""
        do = self.grants.row(grant).button
        if do is None:
            return ""  # Waiting for macOS's answer.
        if do is Do.ASK_AGAIN:
            return "Ask Again"
        if do is Do.SET_UP and grant is Grant.MICROPHONE and grant not in self.grants.asked_at:
            return "Allow Microphone"
        return SETTINGS_BUTTON.format(grant=grant)

    def _model_shown(self, progress: str, leave: Leave) -> Shown:
        now = self.model()
        under_way = now.got in {Got.DOWNLOADING, Got.DONE}
        steps = (
            Step(MODEL_CLICK.format(size=gb(now.total)), under_way),
            Step(MODEL_WAIT.format(progress=now.words()), now.got is Got.DONE),
        )
        primary = {Got.NEEDED: PRIMARY[Screen.MODEL], Got.FAILED: TRY_AGAIN}.get(now.got, "")
        note = MODEL_FAILED.format(why=now.why) if now.got is Got.FAILED else self.note
        model = Screen.MODEL
        return Shown(model, progress, TITLE[model], WHY[model], steps, primary, leave, note=note)

    def _other_steps(self, screen: Screen) -> tuple[Step, ...]:
        if screen is Screen.RELAUNCH:
            return (Step(RELAUNCH_STEP, done=False),)
        hold = (TRY_HOLD if self.ready() else TRY_WAIT).format(key=self.key)
        clicked = screen in self.clicked or self.recording or self.pasted
        return (Step(TRY_CLICK, clicked), Step(hold, self.recording or self.pasted), Step(TRY_LET_GO, self.pasted))


TEXT_PT = 520.0
SIDE_PT = MARGIN + SPACE_L
WIDTH_PT = TEXT_PT + 2 * SIDE_PT
PRIMARY_MIN_PT = 200.0
WINDOW_TITLE = "Set Up Secretarybird"  # The title is hidden, but VoiceOver and the Window menu read it.
LEAVE_KEY = "."  # Cmd-Period
STEP_SYMBOL = "{n}.circle"
DONE_SYMBOL = "checkmark.circle.fill"
ADD_LINE = "Drag this icon into the list, or use Copy Path with the + button."
SCREEN_BADGE_PT = 48.0


class SBOnboardingTarget(AppKit.NSObject):
    """Handle the window's buttons and its close."""

    view: OnboardingWindow

    def primary_(self, _sender: object) -> None:
        self.view.act("primary", self.view.flow.primary)

    def leave_(self, _sender: object) -> None:
        self.view.act("leave", self.view.flow.leave)

    def copyPath_(self, _sender: object) -> None:
        self.view.act("copy_path", self.view.flow.copy_path)

    def copyCommand_(self, _sender: object) -> None:
        self.view.act("copy_command", self.view.flow.copy_command)

    def windowWillClose_(self, _note: object) -> None:
        self.view.act("closed", self.view.closed)


class SBOnboardingWindow(AppKit.NSWindow):
    """Make Escape leave the screen, as Cmd-Period does."""

    def cancelOperation_(self, _sender: object) -> None:  # NSWindow does not pass Escape to the delegate.
        self.delegate().leave_(None)


def primary_button(title: str, target: Any) -> Any:
    """Make the screen's primary button: large, a prominent capsule where AppKit has one, and bound to Return."""
    made = design.button(title, target, "primary:", "\r")
    made.setControlSize_(AppKit.NSControlSizeLarge)
    made.setBezelStyle_(AppKit.NSBezelStylePush)
    design.prominent(made, tint=design.color(design.ACCENT_FILL))
    capsule = getattr(AppKit, "NSControlBorderShapeCapsule", None)
    if capsule is not None and made.respondsToSelector_(b"setBorderShape:"):
        made.setBorderShape_(capsule)
    made.setTranslatesAutoresizingMaskIntoConstraints_(False)
    made.widthAnchor().constraintGreaterThanOrEqualToConstant_(PRIMARY_MIN_PT).setActive_(True)
    return made


def button_row(shown: Shown, target: Any) -> tuple[Any, Any, Any]:
    """Return the primary button, the way out, and the row that holds them at the trailing edge."""
    primary = primary_button(shown.primary, target)
    leave = design.button(str(shown.leave), target, "leave:", LEAVE_KEY)
    leave.setKeyEquivalentModifierMask_(AppKit.NSEventModifierFlagCommand)
    leave.setToolTip_(f"{shown.leave} ({keys.chord(('command',), LEAVE_KEY)} or Esc)")
    return primary, leave, design.horizontal([design.spacer(), leave, primary], spacing=SPACE_M)


def screen_badge(screen: Screen, display: design.Display) -> Any:
    """Return a grant screen's badge, as on its Permissions card, or None for other screens."""
    grant = GRANT_OF.get(screen)
    if grant is None:
        return None
    return design.identity_badge(SYMBOL[grant], badge_tint(grant, display), str(grant), SCREEN_BADGE_PT)


class OnboardingWindow:
    """Draw a thin view over `Flow`, and poll the grants while it shows."""

    def __init__(
        self,
        flow: Flow,
        reads: Reads | None = None,
        *,
        on_main: Callable[[Callable[[], None]], None] = runloop.on_main_queue,
        start: Callable[[Callable[[], None]], None] = start_thread,
        on_finished: Callable[[], None] = lambda: None,
    ) -> None:
        self.flow, self.on_finished = flow, on_finished
        self.reader = Reader(reads or Reads(), on_main, self.delivered, clock=flow.clock, start=start)
        # The poll skips its reads while the window is not visible.
        self.visible: Callable[[], bool] = lambda: bool(self.window.isVisible())
        self.announced: list[str] = []
        self.target: Any = SBOnboardingTarget.alloc().init()
        self.target.view = self
        self.window = self._make_window()
        self.column: Any = None
        self.steps: list[tuple[Any, Any, Any]] = []  # One (row, glyph, words) per step.
        self.parts: dict[str, Any] = {}
        self._drawn: Shown | None = None
        self.polling = Poll(lambda: self.act("timer", self.poll), lambda: self.act("became_active", self.became_active))
        self._closed = False
        self.redraw()

    def _make_window(self) -> Any:
        window = SBOnboardingWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (WIDTH_PT, 10.0)),
            AppKit.NSWindowStyleMaskTitled
            | AppKit.NSWindowStyleMaskClosable
            | AppKit.NSWindowStyleMaskFullSizeContentView,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        window.setTitle_(WINDOW_TITLE)
        window.setTitleVisibility_(AppKit.NSWindowTitleHidden)
        window.setTitlebarAppearsTransparent_(True)
        window.setRestorable_(False)
        window.setReleasedWhenClosed_(False)
        window.setDelegate_(self.target)
        return window

    def show(self) -> None:
        """Show the window in front, with focus."""
        if self.flow.finished:
            return
        self._closed = False
        self.window.center()
        self.front()
        self.reader.refresh(microphone=True)
        self.polling.start()

    def front(self) -> None:
        AppKit.NSApp().activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    @property
    def shown(self) -> bool:
        return bool(self.window.isVisible())

    def close(self) -> None:
        self.window.close()  # windowWillClose_ runs `closed` too.
        self.closed()

    def closed(self) -> None:
        """Handle the window closing by any path, once. Closing counts as Later."""
        if self._closed:
            return
        self._closed = True
        self.polling.stop()
        self.flow.later()
        self.on_finished()

    def poll(self) -> None:
        """Read the grants when the window can be seen, then tick the flow."""
        if self.visible():
            self.reader.refresh()
        at = self.flow.at
        if self.flow.tick():
            self.redraw()
            if self.flow.at != at and not self.flow.finished:
                self.front()  # This is the only focus taken without a click, after a grant the user just made.

    def became_active(self) -> None:
        self.flow.became_active()
        self.reader.refresh(microphone=True)
        self.redraw()

    def delivered(self, found: dict[Grant, Read]) -> None:
        """Take the worker's reads, on the main thread."""
        self.act("delivered", lambda: self.flow.apply(found))

    def act(self, where: str, work: Callable[[], object]) -> bool:
        """Run `work` and redraw. An error is logged by its type only."""

        def run() -> None:
            work()
            self.redraw()

        return logs.guarded(f"onboarding.{where}", run)

    def redraw(self) -> None:
        """Draw the flow by building a new screen or updating the current one."""
        if self._closed:  # Closing redraws through act, and closing again would re-enter windowWillClose_.
            return
        if self.flow.finished:
            self.close()
            return
        shown = self.flow.shown()
        if shown is None:
            return
        display = design.read_display()
        before, self._drawn = self._drawn, shown
        if before is None or before.screen is not shown.screen:
            self._build(shown, display)
        elif before != shown:
            self._update(shown, before, display)
        if self.flow.announcement:
            self.announced.append(self.flow.announcement)
            announce(self.parts["title"], self.flow.announcement)
            self.flow.announcement = ""

    def _build(self, shown: Shown, display: design.Display) -> None:
        t = self.target
        progress = design.label(shown.progress, Style.SUBHEADLINE)
        progress.setTextColor_(design.color(design.ACCENT))
        progress.setHidden_(not shown.progress)
        title = design.wrapping(design.label(shown.title, Style.LARGE_TITLE, wrapping=True))
        why = design.wrapping(design.label(shown.why, secondary=True, wrapping=True))
        self.steps = []
        rows = []
        for n, step in enumerate(shown.steps, start=1):
            glyph = AppKit.NSImageView.imageViewWithImage_(self._glyph(n, step))
            glyph.setAccessibilityElement_(False)
            words = design.wrapping(design.label(step.text, wrapping=True))
            words.setAccessibilityElement_(False)
            row = design.horizontal([glyph, words], spacing=SPACE_S)
            row.setAccessibilityElement_(True)  # Each step is one VoiceOver element.
            row.setAccessibilityRole_(AppKit.NSAccessibilityStaticTextRole)
            row.setAccessibilityLabel_(step.label(n))
            self.steps.append((row, glyph, words))
            rows.append(row)
        add = add_step_view(ADD_LINE, shown.add_path, t).view
        add.setHidden_(not shown.add_path)
        recovery = design.vertical([], spacing=SPACE_S)
        note = design.label(shown.note, Style.CALLOUT, secondary=True, wrapping=True)
        primary, leave, bottom = button_row(shown, t)
        footnote = design.wrapping(design.label(shown.footnote, Style.CALLOUT, secondary=True, wrapping=True))
        self.parts = {
            "progress": progress,
            "title": title,
            "add": add,
            "recovery": recovery,
            "note": note,
            "primary": primary,
            "footnote": footnote,
            "leave": leave,
        }
        views = [progress, title, why, design.vertical(rows, spacing=SPACE_M), add, recovery, note, footnote, bottom]
        badge = screen_badge(shown.screen, display)
        if badge is not None:
            views.insert(1, badge)
        column = design.vertical(views, spacing=SPACE_M)
        column.setEdgeInsets_(AppKit.NSEdgeInsets(MARGIN + SPACE_XL, SIDE_PT, MARGIN, SIDE_PT))
        column.setDetachesHiddenViews_(True)
        column.setCustomSpacing_afterView_(SPACE_XL, views[-2])
        inset = -2 * SIDE_PT
        for view in views:
            view.setTranslatesAutoresizingMaskIntoConstraints_(False)
            if view is badge:
                continue
            view.widthAnchor().constraintEqualToAnchor_constant_(column.widthAnchor(), inset).setActive_(True)
        column.widthAnchor().constraintEqualToConstant_(WIDTH_PT).setActive_(True)
        self.column = column
        self._fill_recovery(shown.recovery)
        self._set_texts(shown)
        column.setAlphaValue_(0.0 if not display.reduce_motion else 1.0)
        self.window.setContentView_(column)
        design.animate(display, design.FADE_S, lambda: column.animator().setAlphaValue_(1.0))
        AppKit.NSAccessibilityPostNotificationWithUserInfo(
            self.window, AppKit.NSAccessibilityLayoutChangedNotification, {AppKit.NSAccessibilityUIElementsKey: [title]}
        )

    def _glyph(self, n: int, step: Step) -> Any:

        name = DONE_SYMBOL if step.done else STEP_SYMBOL.format(n=n)
        return design.symbol(name, "done" if step.done else f"step {n}", design.font(Style.TITLE_2).pointSize())

    def _fill_recovery(self, recovery: Recovery | None) -> None:
        fill_recovery(self.parts["recovery"], recovery, self.target)

    def _set_texts(self, shown: Shown) -> None:
        primary = self.parts["primary"]
        primary.setTitle_(shown.primary)
        primary.setHidden_(not shown.primary)
        self.parts["note"].setStringValue_(shown.note)
        self.parts["note"].setHidden_(not shown.note)
        self.parts["footnote"].setHidden_(not shown.footnote)

    def _update(self, shown: Shown, before: Shown, display: design.Display) -> None:
        for n, (step, was, (row, glyph, words)) in enumerate(
            zip(shown.steps, before.steps, self.steps, strict=False), start=1
        ):
            if step.done != was.done:
                design.set_symbol(glyph, self._glyph(n, step), animate=not display.reduce_motion)
            words.setStringValue_(step.text)
            row.setAccessibilityLabel_(step.label(n))
        if shown.recovery != before.recovery:
            self._fill_recovery(shown.recovery)
        self._set_texts(shown)
