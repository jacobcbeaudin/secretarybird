"""`secretarybird app`: the Dock app around the same dictation loop as the terminal tool."""

from __future__ import annotations

import faulthandler
import functools
import os
import queue
import threading
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import IO, TYPE_CHECKING, Any, Protocol

import AppKit
import Foundation

from secretarybird import (
    audio_devices,
    dbkey,
    dictionary,
    engine,
    history,
    logs,
    model_files,
    paste,
    sounds,
    startup,
    state,
    store,
    tomlfile,
)
from secretarybird.dbkey import Outcome, Started
from secretarybird.dictation import EXIT_HUNG, Entry, Outside, clock_ns, record, summary
from secretarybird.engine import ModelError
from secretarybird.indicator import NoticeKind
from secretarybird.interrupts import Interrupts
from secretarybird.keys import name_of
from secretarybird.logs import log
from secretarybird.loop import tell_request
from secretarybird.macos import auth, desktop, grants, hotkeys, keychain, login_item, runloop, timers
from secretarybird.macos.auth import Asked
from secretarybird.macos.grants import Grant
from secretarybird.microphone import NS_PER_S, Microphone
from secretarybird.model_files import Got, Progress, gb
from secretarybird.requests import Request, RequestKind, Via
from secretarybird.settings import Live, Settings, SettingsError, SettingsFile
from secretarybird.stamp import Mode
from secretarybird.ui import dictionary as dictionary_page
from secretarybird.ui import history as history_page
from secretarybird.ui import home as home_page
from secretarybird.ui import menubar, onboarding, permissions, recovery, shell
from secretarybird.ui import settings as settings_page
from secretarybird.ui.onboarding import Opening, Opens, Screen
from secretarybird.ui.shell import DICTIONARY, HISTORY, HOME, PERMISSIONS, SETTINGS, Banner, Status

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from secretarybird.indicator import Indicator
    from secretarybird.stamp import Stamp
    from secretarybird.ui.permissions import Read


EXIT_LOOP_ENDED = 1  # the loop ended by itself, which it never should
# held for the app's life, so App Nap never slows the key's answer
ACTIVITY = Foundation.NSActivityUserInitiatedAllowingIdleSystemSleep | Foundation.NSActivityLatencyCritical
ACTIVITY_REASON = "dictation: a held key must be heard at once"
HOW_TO_STOP = "quit from the Dock or the menu bar stops it"
SHOW_KEY_REASON = "show the recovery key for your history"
SHOW_KEY_ALERT = ("Show the recovery key?", "Anyone who sees it can open your history.", "Show")
ROTATE_ALERT = (
    "Make a new encryption key?",
    (
        "Secretarybird relaunches, re-encrypts your history and shows a new recovery key. Your current recovery "
        "key stops working for this history. Older backups, such as Time Machine, still open only with the "
        "current one."
    ),
    "Make Key and Relaunch",
)
COMMIT_CHARS = 7
START_OVER_ALERT = (
    "Start over with an empty history?",
    (
        "Your history is moved aside, into a folder named \u201cset aside\u201d and the time, in Secretarybird's "
        "folder. It is not deleted, and it opens again only with its own recovery key."
    ),
    "Start Over",
)
MODEL_NEEDED = "The speech model is not on this Mac yet."
MODEL_ONCE = "Download it once from Hugging Face ({size}); after that, Secretarybird works offline."
DOWNLOAD_STOPPED = "The speech model's download stopped: {why}."
DOWNLOAD_RESUMES = "Check the connection, then Try Again: it goes on from where it stopped."
DOWNLOAD, TRY_AGAIN = "Download", "Try Again"
SET_ASIDE_TIME = "%Y-%m-%d %H.%M.%S"  # no colons, for Finder
GRANT_WATCH_S = 5.0
MICROPHONE_EVERY = 12  # grant watch ticks per fresh read: each starts a process
WAITING_FOR_HISTORY = "Waiting for the history to open."
COULD_NOT_RELAUNCH = "Secretarybird could not relaunch."
RELAUNCH, REVEAL_SETTINGS, QUIT = "Relaunch", "Show Settings File", "Quit"
GRANT_STEPS = frozenset({startup.Step.GRANTS, startup.Step.TAP})  # Input Monitoring missing


class Phase(StrEnum):
    LOADING = "loading"
    STOPPED = "stopped"  # a setup step stopped the start; the app stays up
    READY = "ready"


@dataclass(frozen=True)
class Running:
    """What `Parts.begin` started: the loop's Outside, how to stop it all, how to wake the loop."""

    out: Outside
    close: Callable[[], None]
    wake: Callable[[], None]


def last_dictations(folder: Path, key: dbkey.Key) -> history.Recent:
    """The last-N store, read from the history; empty when the read fails."""
    recent = history.Recent()
    recent.seed(history.Reader(folder, key))  # its problem is the History page's to show
    return recent


def loop_clock_s() -> float:
    return clock_ns() / NS_PER_S


class Window(Protocol):
    """What the session asks of the main window. Main thread only."""

    def show(self, name: str | None = None, *, activate: bool = True) -> None: ...
    def show_automatically(self, name: str) -> None: ...
    def set_status(self, status: Status, detail: str = "") -> None: ...
    def show_banner(self, banner: Banner) -> None: ...
    def hide_banner(self) -> None: ...
    def remake(self, *names: str) -> None: ...
    @property
    def shown_page(self) -> str | None: ...


@dataclass(frozen=True)
class Parts:
    """Everything the session touches outside its own logic, as functions; tests pass stand-ins."""

    responsible_app: Callable[[], str]
    read_grants: Callable[[], dict[Grant, Read]]
    microphone: Callable[[], bool | None]
    take_lock: Callable[[], IO[str]]
    open_history: Callable[[], Started]
    restore: Callable[[str], dbkey.Restore]
    load_model: Callable[[Settings, Callable[[], None]], engine.Engine]
    read_stamp: Callable[[Settings], Stamp]
    begin: Callable[[Settings, engine.Engine, Session], Running]  # main thread; raises SetupError when the tap fails
    on_main: Callable[[Callable[[], None]], None]
    hide: Callable[[], None]
    quit_later: Callable[[Callable[[], bool], Callable[[bool], None]], int]
    relaunch: Callable[..., str | None]  # None when arranged, else why not
    desktop: paste.Desktop
    settings: SettingsFile
    exit_now: Callable[[int], object] = os._exit
    folder: Path = store.DATA_FOLDER
    state_file: Path = state.DEFAULT_FILE
    recovery_window: Callable[[recovery.RecoveryModel, Callable[[], None]], Any] = lambda _model, _closed: None
    onboarding_window: Callable[[onboarding.Flow, Callable[[], None]], Any] = lambda _flow, _closed: None
    # grants are asked for only from an onboarding or Permissions button
    request: Callable[[Grant, Callable[[bool], None]], object] = lambda _grant, _answered: None
    open_settings: Callable[[Grant], object] = lambda _grant: None
    open_textedit: Callable[[], object] = lambda: None
    voiceover: Callable[[], bool] = lambda: False
    app_path: Path | None = None
    bundle_id: str | None = None
    on_writer: Callable[[Callable[[], object]], None] = lambda job: (job(), None)[1]
    restore_window: Callable[[recovery.RestoreModel], Any] = lambda _model: None
    authenticate: Callable[[str, Callable[[Asked], None]], None] = lambda _reason, answer: answer(Asked.DENIED)
    confirm: Callable[[tuple[str, str, str]], bool] = lambda _alert: False
    last_dictations: Callable[[Path, dbkey.Key], history.Recent] = last_dictations
    close_extras: Callable[[], None] = lambda: None
    refresh_menu: Callable[[], None] = lambda: None
    accessibility: Callable[[], bool] = grants.accessibility_granted
    secure_input: Callable[[], bool] = hotkeys.secure_input_on
    save_microphone: Callable[[str], None] = lambda _uid: None
    background: Callable[[Callable[[], object], Callable[[object], None]], None] = lambda job, done: done(job())
    after: Callable[[float, Callable[[], None]], object] = lambda _delay_s, _work: None
    reveal: Callable[[Path], object] = lambda _path: None
    model_present: Callable[[], bool] = lambda: True
    download_started: Callable[[], bool] = lambda: False
    download_model: Callable[[Callable[[int, int], None], Callable[[object], None]], None] = lambda _progress, done: (
        done(None)
    )
    set_aside: Callable[[Path], Path] = lambda folder: store.set_aside(
        folder, datetime.now().astimezone().strftime(SET_ASIDE_TIME)
    )


@dataclass
class Session:
    """The app's one run: the setup, the loop, and what the delegate, the window and a signal ask of them."""

    parts: Parts
    window: Window = field(init=False)
    phase: Phase = Phase.LOADING
    window_opened: bool = False  # then the app does not hide when ready
    off_at_start: set[Grant] = field(default_factory=set)
    app_name: str = ""
    reads: dict[Grant, Read] = field(default_factory=dict)
    opening: Opening | None = None
    flow: onboarding.Flow | None = None
    onboarding: Any = None
    interrupts: Interrupts = field(init=False)
    before_loop: startup.PreLoop = field(init=False)  # the clipboard's owner while no loop runs
    stamp: Stamp | None = None
    lock: IO[str] | None = None
    running: Running | None = None
    loop: startup.Loop | None = None
    entries: list[Entry] = field(default_factory=list)
    current: Entry | None = None
    started: Started | None = None
    confirmed_fingerprint: str = ""  # kept in step with state.json, so Settings never reads the file on a redraw
    microphone_name: str = ""  # the same
    saver: store.Saver | None = None
    windows: list[Any] = field(default_factory=list)  # the restore window, while it asks
    recovery: Any = None
    login_start: bool = False
    asking: bool = False  # a Touch ID sheet is up
    requests: queue.SimpleQueue[Request] = field(default_factory=queue.SimpleQueue)
    recent: history.Recent = field(default_factory=history.Recent)
    quitting: bool = False
    wound_down: bool = False
    started_ns: int = field(default_factory=clock_ns)
    paused: bool = False
    settings_shown: Live[bool] = field(default_factory=lambda: Live(False))  # a key-down then is a key test
    dictated: dict[str, Callable[[history.Dictation], None]] = field(default_factory=dict)
    menu_shown: bool = False
    accessibility: bool = True
    secure_input: bool = False
    microphone_on: bool = True  # a read that fails counts as on
    reading_microphone: bool = False
    grant_ticks: int = 0
    model: Progress = field(default_factory=Progress)
    waiting: bool = False  # the start goes on once the download ends

    def __post_init__(self) -> None:
        self.interrupts = Interrupts(wake=self.wake)
        self.before_loop = startup.PreLoop.on(self.parts.desktop)

    @property
    def microphone(self) -> tuple[str, str]:
        """The chosen input's UID and name; "" for the system default."""
        return self.parts.settings.current().microphone, self.microphone_name

    def commit(self) -> str | None:
        """The short commit for the About panel, once the stamp is read."""
        commit = self.stamp.version.commit if self.stamp is not None else None
        return commit[:COMMIT_CHARS] if commit is not None else None

    def wake(self) -> None:
        if self.running is not None:
            self.running.wake()

    # setup thread

    def start_setup(self) -> threading.Thread:
        thread = threading.Thread(target=self.prepare, name="setup", daemon=True)
        thread.start()
        return thread

    def prepare(self) -> None:
        self.guarded(self.open_history)

    def guarded(self, steps: Callable[[], None]) -> None:
        """Run setup steps; one that stops the start says why in the window, and the app stays up."""
        try:
            steps()
        except startup.SetupError as error:
            self.fail(error.step, list(error.lines))
        except SettingsError as error:
            self.fail(startup.Step.SETTINGS, [f"settings: {error}"])
        except ModelError as error:
            self.fail(startup.Step.MODEL, [f"the model could not be loaded: {error}"])
        except Exception as error:
            self.fail(startup.Step.STARTUP, [f"the start-up failed: {type(error).__name__}: {error}"])

    def open_history(self) -> None:
        """Check the place, grants, settings and lock, then open the history."""
        if lines := startup.misplaced(self.parts.app_path):
            raise startup.SetupError(startup.Step.PLACE, *lines)
        self.app_name = self.parts.responsible_app()
        self.reads = reads = self.parts.read_grants()
        self.parts.settings.load()
        if self.interrupts.stopping.is_set():
            return
        self.lock = self.parts.take_lock()
        left = take_left(self.parts.state_file)  # state.json is the lock holder's
        if left.return_page:
            self.parts.on_main(lambda: self.reopen_page(left.return_page))
        if left.paused:
            self.parts.on_main(lambda: self.pause(True))
        self.parts.on_main(lambda: self.warn(reads))
        self.opened()

    def opened(self) -> None:
        """Open the history, or ask for the recovery key."""
        self.parts.on_main(lambda: self.status(Status.KEYCHAIN))  # a locked keychain asks for its password
        started = self.parts.open_history()
        if started.outcome is Outcome.CANNOT_OPEN:
            raise startup.SetupError(startup.Step.STORE, started.reason)
        if started.outcome is Outcome.ASK:
            self.parts.on_main(self.ask_for_key)
            return
        self.load(started)

    def load(self, started: Started) -> None:
        """The history is open: keep its key, open what the start's rule says, then load the model."""
        key = started.key
        if key is None:
            raise startup.SetupError(startup.Step.STORE, "the history opened with no key")
        self.started, self.saver = started, store.Saver(self.parts.folder, key)
        self.read_recent(key)
        present = self.parts.model_present()
        self.model = Progress() if present else Progress(Got.NEEDED)
        opening = self.decide(started)
        self.parts.on_main(lambda: self.welcome(started, opening))
        self.parts.on_main(lambda: self.window.remake(HOME.name, HISTORY.name, DICTIONARY.name, SETTINGS.name))
        if opening.stops:  # Input Monitoring off: no key can be heard
            raise startup.SetupError(startup.Step.GRANTS, *startup.missing_grant(Grant.INPUT_MONITORING, self.app_name))
        if not present:  # `downloaded` goes on from here
            self.waiting = True
            self.parts.on_main(self.need_model)
            return
        self.start_model()

    def start_model(self) -> None:
        settings = self.parts.settings.launched
        self.parts.on_main(lambda: self.status(Status.LOADING))
        model = self.parts.load_model(settings, self.load_hung)
        self.stamp = self.parts.read_stamp(settings)
        self.parts.on_main(lambda: self.begin(model))

    def status(self, status: Status, detail: str = "") -> None:
        if self.phase is Phase.LOADING:
            self.window.set_status(status, detail)

    def need_model(self) -> None:
        """Resume a download already started, or offer one in the banner."""
        if self.parts.download_started():
            self.download()
            return
        self.status(Status.MODEL_NEEDED)
        self.window.show_banner(
            Banner(MODEL_NEEDED, MODEL_ONCE.format(size=gb(self.model.total)), DOWNLOAD, self.download)
        )

    def download(self) -> None:
        """Download and Try Again: the model's files on their worker."""
        if self.model.got in {Got.DOWNLOADING, Got.DONE}:
            return
        self.model = Progress(Got.DOWNLOADING, self.model.done)
        if self.phase is Phase.LOADING:
            self.window.hide_banner()  # a stopped start's banner is the stop's own
        self.status(Status.DOWNLOADING, self.model.words())
        self.redraw_onboarding()
        told = lambda done, total: self.parts.on_main(lambda: self.downloading(done, total))
        self.parts.download_model(told, self.downloaded)

    def downloading(self, done: int, total: int) -> None:
        if self.model.got is Got.DOWNLOADING:
            self.model = Progress(Got.DOWNLOADING, done, total)
            self.status(Status.DOWNLOADING, self.model.words())
            self.redraw_onboarding()

    def downloaded(self, result: object) -> None:
        """The download's end: Try Again with why, or go on to load the model."""
        if isinstance(result, BaseException):
            self.model = replace(self.model, got=Got.FAILED, why=model_files.failed(result))
            self.status(Status.MODEL_NEEDED)
            if self.phase is Phase.LOADING:
                self.window.show_banner(
                    Banner(DOWNLOAD_STOPPED.format(why=self.model.why), DOWNLOAD_RESUMES, TRY_AGAIN, self.download)
                )
            self.redraw_onboarding()
            return
        self.model = Progress(Got.DONE, self.model.total, self.model.total)
        self.redraw_onboarding()
        if self.waiting:
            self.waiting = False
            threading.Thread(target=self.guarded, args=(self.start_model,), daemon=True).start()

    def ask_for_key(self) -> None:
        """No Keychain key opens the history: show the restore window."""
        self.status(Status.RECOVERY)
        model = recovery.RestoreModel(
            recovery.RestoreActions(
                restore=self.parts.restore,
                restored=self.restored,
                quit=lambda: AppKit.NSApp().terminate_(None),
                start_over=self.start_over,
            )
        )
        self.windows.append(self.parts.restore_window(model))
        self.window.remake(HOME.name)

    def restored(self, key: dbkey.Key) -> None:
        """A typed recovery key opened the history: confirmed, so go on."""
        try:
            self.confirm_key(dbkey.fingerprint(key))
        except Exception as error:
            logs.report_error("recovery.confirm", error)
        for window in self.windows:
            window.close()
        self.windows.clear()
        started = Started(Outcome.OPEN, key, since=datetime.now(UTC))
        threading.Thread(target=self.guarded, args=(lambda: self.load(started),), daemon=True).start()

    def start_over(self) -> str:
        """Set the history aside, never deleted, and start again; why not, or ""."""
        if not self.parts.confirm(START_OVER_ALERT):
            return ""
        try:
            self.parts.set_aside(self.parts.folder)
        except OSError as error:
            logs.report_error("recovery.start_over", error)
            return recovery.NOT_SET_ASIDE.format(error=type(error).__name__)
        for window in self.windows:
            window.close()
        self.windows.clear()
        threading.Thread(target=self.guarded, args=(self.opened,), daemon=True).start()
        return ""

    def decide(self, started: Started) -> Opening:
        now = state.load(self.parts.state_file)
        self.confirmed_fingerprint, self.microphone_name = now.confirmed_fingerprint, now.microphone_name
        found = onboarding.Found(
            self.reads,
            started.outcome,
            recovery=dbkey.show_recovery(started, now.confirmed_fingerprint, login_start=self.login_start),
            practiced=now.onboarding.done or self.recent.last() is not None,
            skipped_accessibility=onboarding.SKIPPED_ACCESSIBILITY in now.onboarding.skipped,
            login_start=self.login_start,
            model_missing=self.model.got is not Got.DONE,
        )
        self.opening = onboarding.at_start(found)
        return self.opening

    def welcome(self, started: Started, opening: Opening) -> None:
        """Open the onboarding screens or Permissions, as the start's rule says."""
        if opening.opens is Opens.PERMISSIONS and not opening.stops:
            self.open_at_start(PERMISSIONS.name)
        elif opening.opens is Opens.ONBOARDING and started.key is not None:
            self.window_opened = True
            self.flow = self.make_flow(opening.screens)
            if opening.screens[0] is Screen.RECOVERY:
                count = len(opening.screens)
                progress = f"1 of {count}" if count > 1 else ""
                rotated = started.changed and started.outcome is Outcome.OPEN
                self.show_recovery(started.key, rotated=rotated, progress=progress, then=self.show_flow)
            else:
                self.show_flow()

    def show_recovery(
        self,
        key: dbkey.Key,
        *,
        rotated: bool = False,
        confirmed: bool = False,
        progress: str = "",
        then: Callable[[], None] = lambda: None,
    ) -> None:
        """The recovery window; `then` runs once it closes."""
        if self.recovery is not None and self.recovery.shown:
            return
        actions = recovery.RecoveryActions(
            copy=self.copy_secret,
            confirmed=self.confirm_key,
            close=lambda: self.recovery.close() if self.recovery is not None else None,
        )
        model = recovery.RecoveryModel(key, actions, confirmed, rotated, progress)
        self.recovery = self.parts.recovery_window(model, then)

    def make_flow(self, screens: tuple[Screen, ...]) -> onboarding.Flow:
        seen_on = state.load(self.parts.state_file).onboarding.seen_on
        model = permissions.GrantModel(
            self.grant_actions(),
            seen_on=permissions.seen_from_keys(seen_on),
            off_at_start=frozenset(self.off_at_start),
            app_path=self.parts.app_path,
            bundle_id=self.parts.bundle_id,
        )
        model.apply(self.reads)
        actions = onboarding.Actions(
            relaunch=self.relaunch,
            open_textedit=self.parts.open_textedit,
            practiced=lambda: self.change_onboarding(done=True),
            skipped=lambda: self.change_onboarding(skipped=(onboarding.SKIPPED_ACCESSIBILITY,)),
            download=self.download,
            open_app=self.open_window,
        )
        key = name_of(self.parts.settings.launched.dictation_key).symbol
        ready = lambda: self.phase is Phase.READY
        return onboarding.Flow(
            screens, model, actions, key=key, ready=ready, voiceover=self.parts.voiceover, model=lambda: self.model
        )

    def grant_actions(self, *, set_up: Callable[[Grant], object] | None = None) -> permissions.Actions:
        return permissions.Actions(
            request=self.parts.request,
            open_settings=self.parts.open_settings,
            relaunch=self.relaunch,
            copy=self.copy_text,
            remember=self.remember_seen,
            set_up=set_up,
        )

    def show_flow(self) -> None:
        flow = self.flow
        if flow is not None and not flow.finished:
            self.onboarding = self.parts.onboarding_window(flow, self.onboarding_closed)

    def onboarding_closed(self) -> None:
        self.onboarding = None

    def set_up(self, grant: Grant) -> None:
        """Permissions' Set Up...: that grant's onboarding screen."""
        if self.onboarding is not None:
            self.onboarding.front()
            return
        screens = (onboarding.SCREEN_OF[grant],) + ((Screen.RELAUNCH,) if grant is Grant.INPUT_MONITORING else ())
        self.flow = self.make_flow(screens)
        self.show_flow()

    def redraw_onboarding(self) -> None:
        if self.onboarding is not None:
            self.onboarding.redraw()

    def change_onboarding(self, *, done: bool = False, skipped: tuple[str, ...] = ()) -> None:

        def change(now: state.State) -> state.State:
            kept = now.onboarding
            skips = tuple(sorted({*kept.skipped, *skipped}))
            return replace(now, onboarding=replace(kept, done=kept.done or done, skipped=skips))

        self.parts.on_writer(lambda: state.update(self.parts.state_file, change))

    def remember_seen(self, seen: tuple[str, ...]) -> None:

        def change(now: state.State) -> state.State:
            return replace(now, onboarding=replace(now.onboarding, seen_on=seen))

        self.parts.on_writer(lambda: state.update(self.parts.state_file, change))

    def recording_started(self) -> None:
        if self.flow is not None:
            self.flow.started_recording()
            self.redraw_onboarding()

    def practice(self, outcome: str) -> None:
        """A dictation's outcome, never its text, for Try it."""
        if self.flow is not None:
            self.flow.dictated(outcome)
            self.redraw_onboarding()

    def copy_secret(self, text: str, done: Callable[[bool], None]) -> None:
        """The recovery window's concealed Copy; the answer comes back on main, later."""
        answer = lambda copied: self.parts.on_main(lambda: done(copied))
        if self.loop is None or self.loop.finished():
            if copied := self.before_loop.copy_secret(text):
                self.parts.after(paste.CONCEALED_CLEAR_S, self.settle_copy)
            answer(copied)
            return
        self.requests.put(Request(RequestKind.COPY_SECRET, None, loop_clock_s(), Via.MENU, secret=text, done=answer))

    def next_request(self) -> Request | None:
        try:
            return self.requests.get_nowait()
        except queue.Empty:
            return None

    def find_recent(self, dictation_id: str | None) -> history.RecentEntry | None:
        return self.recent.last() if dictation_id is None else self.recent.find(dictation_id)

    def remember(self, kept: dict[str, Any]) -> None:
        """Tell the last-N store and the pages of a record just kept. The loop's thread."""
        outcome = str(kept.get("outcome", ""))
        self.parts.on_main(lambda: self.practice(outcome))
        found = history.Dictation.from_record(kept)
        if found is not None:
            self.recent.add(history.recent_entry(found))
            self.parts.on_main(lambda: self.tell_dictated(found))

    def copy_text(self, text: str) -> None:
        """A window's Copy: by the loop between dictations, or at once with no loop."""
        if self.loop is None or self.loop.finished():
            self.before_loop.copy(text)
            return
        self.requests.put(Request(RequestKind.COPY_TEXT, None, loop_clock_s(), Via.MENU, secret=text))

    def settle_copy(self) -> None:
        """The concealed clear once due; checked again, since a sleep can wake the timer early."""
        if (left := self.before_loop.settle()) is not None:
            self.parts.after(left, self.settle_copy)

    def gated(self) -> bool:
        """Whether a first run's recovery window is showing, so presses wait."""
        started, shown = self.started, bool(getattr(self.recovery, "shown", False))
        return started is not None and started.outcome is Outcome.FIRST_RUN and shown

    def show_recovery_key(self) -> None:
        """Show Recovery Key...: Touch ID or the login password, then the window."""
        key = self.started.key if self.started is not None else None
        if key is None or self.asking:
            return
        self.asking = True

        def answered(asked: Asked) -> None:
            self.asking = False
            if asked is Asked.UNAVAILABLE and self.parts.confirm(SHOW_KEY_ALERT):
                asked = Asked.PASSED
            log.info("dbkey.shown", result=str(asked))
            if asked is Asked.PASSED:
                self.show_recovery(key, confirmed=self.confirmed_fingerprint == dbkey.fingerprint(key))

        self.parts.authenticate(SHOW_KEY_REASON, answered)

    def rotate_key(self) -> None:
        """Make New Key…: the alert, the flag, then the relaunch."""
        if not self.parts.confirm(ROTATE_ALERT):
            return
        state.change(self.parts.state_file, rotate_key=True)  # written before the relaunch, never after
        if refused := self.relaunch():  # never rotate at a later start the user did not ask for
            state.change(self.parts.state_file, rotate_key=False)
            self.window.show_banner(Banner(COULD_NOT_RELAUNCH, refused))

    def read_recent(self, key: dbkey.Key) -> None:
        """Read the last-N store; a failure leaves it empty."""
        try:
            self.recent = self.parts.last_dictations(self.parts.folder, key)
        except Exception as error:
            log.error("app.error", where="last_dictations", error_type=type(error).__name__)

    def fail(self, step: startup.Step, lines: list[str]) -> None:
        """A setup step stopped the start: say so in the log and the banner. Any thread."""
        startup.stopped(step, lines)

        def show() -> None:
            self.phase = Phase.STOPPED
            self.window.set_status(Status.NOT_RUNNING)
            self.window.show_banner(self.banner(step, lines))
            self.parts.refresh_menu()
            if step in GRANT_STEPS:
                self.off_at_start.add(Grant.INPUT_MONITORING)
            shows_it = self.opening is not None and Screen.INPUT_MONITORING in self.opening.screens
            if not (step is startup.Step.GRANTS and shows_it):
                self.open_at_start(PERMISSIONS.name if step in GRANT_STEPS else SETTINGS.name)

        self.parts.on_main(show)

    def banner(self, step: startup.Step, lines: list[str]) -> Banner:
        """The stopped start's lines, as the terminal prints them, and a fix button."""
        cause, remedy = lines[0], " ".join(lines[1:])
        if step is startup.Step.SETTINGS:
            return Banner(cause, remedy, REVEAL_SETTINGS, lambda: self.parts.reveal(self.parts.settings.path))
        if step is startup.Step.PLACE:  # a relaunch would open the same copy
            return Banner(cause, remedy, QUIT, lambda: AppKit.NSApp().terminate_(None))
        return Banner(cause, remedy, RELAUNCH, self.relaunch_from_banner)

    def relaunch_from_banner(self) -> None:
        if refused := self.relaunch():
            self.window.show_banner(Banner(COULD_NOT_RELAUNCH, refused))

    def warn(self, reads: dict[Grant, Read]) -> None:
        """Note the grants the start found off; log each but Input Monitoring, which `fail` logs."""
        for grant in permissions.ROWS:
            if reads.get(grant) in onboarding.MISSING:
                self.off_at_start.add(grant)
                if grant is not Grant.INPUT_MONITORING:
                    lines = startup.missing_grant(grant, self.app_name)
                    log.warning("setup.warning", grant=grant.lower(), lines=lines)

    def open_at_start(self, page: str) -> None:
        """Open the window on the page that fixes the cause, without taking focus."""
        self.window_opened = True
        self.window.show_automatically(page)

    def load_hung(self) -> None:
        """Loading the model hung: log, relaunch, exit."""
        try:
            log.error("model.load_hung", limit_s=startup.LOAD_LIMIT_S)
            with suppress(Exception):
                faulthandler.dump_traceback(all_threads=True)
        finally:
            self.hang_exit(EXIT_HUNG)

    def hang_exit(self, code: int) -> None:
        """Arrange a relaunch unless a stop was asked, keeping Pause, then exit at once whatever fails. Any thread."""
        try:
            self.before_loop.restore_now()  # the loop's `hung` clears its own
            if not self.interrupts.stopping.is_set() and self.parts.relaunch() is None and self.paused:
                state.change(self.parts.state_file, paused=True)
        finally:
            self.parts.exit_now(code)

    # main thread

    def begin(self, model: engine.Engine) -> None:
        """Start the tap, the pill and the loop; say Ready; hide if the window was not shown."""
        if self.interrupts.stopping.is_set() or self.quitting:
            return
        settings = self.parts.settings.launched
        try:
            running = self.parts.begin(settings, model, self)
        except startup.SetupError as error:
            self.fail(error.step, list(error.lines))
            return
        saver, started = self.saver, self.started
        if saver is None or started is None:
            return
        out = replace(
            running.out,
            exit_now=self.hang_exit,
            track=self.track,
            stamp=self.stamp,
            save=saver.save,
            gated=self.gated,
            next_request=self.next_request,
            recent=self.find_recent,
            recorded=self.remember,
            paused=lambda: self.paused,
            settings_shown=self.settings_shown.get,
            menu_open=lambda: self.menu_shown,
        )
        self.running = replace(running, out=out)
        self.before_loop.hand_over(out)
        while (early := self.next_request()) is not None:  # a hot key while loading would be late now
            tell_request(early, dictation="", seconds=None, outcome="dropped", copied_why="")
        self.loop = startup.start_loop(out, settings, self.entries)
        if started.card is not None:
            out.indicator.notice(*started.card, NoticeKind.TROUBLE)
        self.phase = Phase.READY
        self.window.set_status(Status.PAUSED if self.paused else Status.READY)
        self.parts.refresh_menu()
        self.redraw_onboarding()
        startup.say_ready(settings, self.started_ns, HOW_TO_STOP, self.stamp)
        if not self.window_opened:
            self.parts.hide()

    def track(self, entry: Entry | None) -> None:
        """The dictation in flight. The loop's thread."""
        self.current = entry
        if entry is not None:
            self.parts.on_main(self.recording_started)

    def menu_status(self) -> menubar.Status:
        key = self.parts.settings.launched.dictation_key
        entry, phase = self.current, menubar.Phase
        found = (
            (self.phase is Phase.LOADING, phase.LOADING),
            (self.phase is Phase.STOPPED, phase.NOT_RUNNING),
            (entry is not None and entry.held_ns > 0, phase.TRANSCRIBING),
            (entry is not None, phase.RECORDING),
            (self.paused, phase.PAUSED),
            (self.secure_input, phase.SECURE_INPUT),
            (not self.microphone_on, phase.NEEDS_MICROPHONE),
            (not self.accessibility, phase.NEEDS_ACCESSIBILITY),
        )
        return menubar.Status(next((shown for holds, shown in found if holds), phase.READY), key, self.paused)

    def pause(self, on: bool) -> None:
        self.paused = on
        if self.phase is Phase.READY:
            self.window.set_status(Status.PAUSED if on else Status.READY)
        self.parts.refresh_menu()

    def watch_grants(self) -> bool:
        """Read the grants again for the menu bar's icon; a repeat that never ends."""
        seen = (self.parts.accessibility(), self.parts.secure_input())
        if seen != (self.accessibility, self.secure_input):
            self.accessibility, self.secure_input = seen
            self.parts.refresh_menu()
        if self.grant_ticks % MICROPHONE_EVERY == 0:
            self.read_microphone()
        self.grant_ticks += 1
        return False

    def read_microphone(self) -> None:
        if not self.reading_microphone:
            self.reading_microphone = True
            self.parts.background(self.parts.microphone, self.microphone_read)  # it starts a process

    def menu_opened(self, is_open: bool) -> None:
        self.menu_shown = is_open
        if is_open:
            self.read_microphone()

    def microphone_read(self, result: object) -> None:
        self.reading_microphone = False
        on = result is not False
        if on != self.microphone_on:
            self.microphone_on = on
            self.parts.refresh_menu()

    def choose_microphone(self, uid: str, name: str) -> None:
        self.parts.save_microphone(uid)
        self.name_microphone(name)

    def name_microphone(self, name: str) -> None:
        self.microphone_name = name
        self.parts.on_writer(lambda: state.change(self.parts.state_file, microphone_name=name))

    def tell_dictated(self, found: history.Dictation) -> None:
        for tell in list(self.dictated.values()):
            tell(found)

    def confirm_key(self, fingerprint: str) -> None:
        """Keep the confirmed key's fingerprint in state.json and the session."""
        state.change(self.parts.state_file, confirmed_fingerprint=fingerprint)
        self.confirmed_fingerprint = fingerprint

    def asking_for_key(self) -> bool:
        return bool(self.windows)

    def show_restore_window(self) -> None:
        for window in self.windows:
            window.show()

    def open_window(self, page: str | None = None) -> None:
        """The user's own open: the page, or Home, with focus."""
        self.window_opened = True
        self.window.show(page)

    def reopen_page(self, page: str) -> None:
        """After a clicked relaunch: the page it was clicked from, without focus."""
        self.window_opened = True
        self.window.show(page, activate=False)

    def reopen(self) -> None:
        """A Dock click: the onboarding screen left by Later, else Home."""
        flow = self.flow
        if flow is not None and flow.left and self.onboarding is None:
            flow.resume()
            self.show_flow()
            return
        self.open_window()

    def window_closed(self) -> None:
        self.parts.hide()

    def done(self) -> bool:
        """Whether the main run loop should end."""
        if self.loop is not None:
            return self.loop.finished()
        return self.interrupts.stopping.is_set()

    def should_terminate(self) -> int:
        """Quit at once before the loop runs; else stop it and reply once it has finished."""
        if self.quitting:  # the first quit's reply ends the app
            return int(AppKit.NSTerminateLater)
        self.quitting = True
        if self.loop is None:
            self.wind_down(late=False)
            return int(AppKit.NSTerminateNow)
        self.interrupts.stop()
        return self.parts.quit_later(self.loop.finished, self.wind_down)

    def wind_down(self, late: bool) -> None:
        """Stop the tap and the pill, save, summarize, unlock; once. `late` saves an unfinished dictation."""
        if self.wound_down:
            return
        self.wound_down = True
        if self.running is not None:
            with suppress(Exception):
                self.running.close()
        with suppress(Exception):
            self.parts.close_extras()
        self.before_loop.restore_now()
        entry, saver = self.current, self.saver
        if late and entry is not None and entry.is_dictation and saver is not None:
            entry.fail(f"the app quit before this dictation finished, after {runloop.QUIT_LIMIT_S:.0f} s")
            if (error := saver.save(record(entry), entry.flac)) is not None:
                log.bind(dictation=entry.id).error(
                    "history.write_failed", error_type=type(error).__name__, error_name=store.error_name(error)
                )
        if saver is not None:
            saver.close()
        if self.loop is not None:
            log.info("run.summary", **summary(self.entries))
        if self.lock is not None:
            self.lock.close()

    def relaunch(self) -> str:
        """Arrange a relaunch onto this page, then quit; why not, when refused."""
        refused = self.parts.relaunch(counted=False)  # only a hang counts toward the limit
        if refused is not None:
            return refused
        page = self.window.shown_page or ""
        self.parts.on_writer(lambda: state.change(self.parts.state_file, return_page=page))
        AppKit.NSApp().terminate_(None)
        return ""

    def run(self) -> int:
        """The main thread until a signal's stop; a quit exits inside the run loop."""
        self.interrupts.install()
        self.interrupts.hand_off()  # a signal asks the workers to stop
        self.start_setup()
        try:
            runloop.run_main_loop(self.done)
        finally:
            self.wind_down(late=False)
        if self.loop is not None:
            try:
                self.loop.result()
            except KeyboardInterrupt:
                pass
            except Exception:
                log.exception("app.error", where="loop")
                return EXIT_LOOP_ENDED
            else:
                if not self.interrupts.stopping.is_set():
                    return EXIT_LOOP_ENDED
        return 0


class SBAppDelegate(AppKit.NSObject):
    """The app's delegate; an error never reaches AppKit, where it would end the run loop."""

    session: Session

    def applicationWillFinishLaunching_(self, _note: object) -> None:
        try:
            self.session.login_start = runloop.launched_at_login()
        except Exception:
            log.exception("app.error", where="launch")

    def applicationShouldHandleReopen_hasVisibleWindows_(self, _app: object, _visible: bool) -> bool:
        try:
            self.session.reopen()
        except Exception:
            log.exception("app.error", where="reopen")
        return False  # AppKit opens no window of its own

    def applicationShouldTerminate_(self, _app: object) -> int:
        try:
            return self.session.should_terminate()
        except Exception:
            log.exception("app.error", where="terminate")
            return int(AppKit.NSTerminateNow)


def real_begin(
    settings: Settings,
    model: engine.Engine,
    session: Session,
    *,
    microphone: Microphone | None = None,
    player: sounds.SystemSounds | None = None,
) -> Running:
    """The key tap, the pill and the loop's Outside. Main thread only."""
    keys = startup.KeyQueue(settings.dictation_key)
    tap = startup.start_tap(keys, grants.responsible_app())
    pill, close_indicator = startup.make_indicator(settings, accessory=False)  # never set the activation policy
    indicator = with_cues(pill, session.parts.settings.live, player)
    out = startup.outside(model, keys, session.interrupts, indicator, microphone=microphone)
    out = replace(out, dictionary=dictionary.Current().read)

    def close() -> None:
        tap.stop()
        close_indicator()

    return Running(out, close, keys.wake)


def with_cues(inner: Indicator, live: Live[Settings], player: sounds.SystemSounds | None = None) -> Indicator:
    """The sound cues around the pill, loaded even while off so the switch needs no load. Main thread only."""
    player = player or sounds.SystemSounds()
    try:
        player.load()
        player.warm()
    except Exception as error:
        player.close()
        log.warning("sounds.failed", error_type=type(error).__name__)
        return inner
    return sounds.Cues(
        inner,
        player,
        enabled=lambda: live.get().sounds,
        release_tail_s=live.get().release_tail_s,
        on_main=runloop.on_main_queue,
        after=timers.after,
        speakers=sounds.effects_on_speakers,
    )


def microphone_saver(settings: SettingsFile, microphone: Microphone) -> Callable[[str], None]:
    """Save a chosen microphone; the next dictation takes it once written."""

    def written(result: object) -> None:
        if isinstance(result, Exception):
            logs.report_error("menu.microphone_write", result)

    def save(uid: str) -> None:
        microphone.failed.discard(uid)
        settings.save({"microphone": uid}, written)

    return save


def menu_bar(
    session: Session,
    requests: queue.SimpleQueue[Request],
    watch: audio_devices.Watch,
    microphone: Microphone,
    keys: hotkeys.HotKeys,
) -> menubar.MenuBar:

    def failed() -> str:
        uid = session.microphone[0]
        return uid if uid in microphone.failed else ""

    sources = menubar.Sources(
        status=session.menu_status,
        recent=lambda: session.recent.newest(menubar.RECENT_COUNT),
        previews=lambda: session.parts.settings.current().menu_previews,
        devices=watch.devices,
        default_uid=watch.default_uid,
        microphone=lambda: session.microphone,
        failed=failed,
        unavailable=lambda: keys.unavailable,
    )
    actions = menu_actions(session, requests)
    return menubar.MenuBar(menubar.MenuBarMenu(sources, actions), autosave_name=shell.APP_NAME)


def menu_actions(session: Session, requests: queue.SimpleQueue[Request]) -> menubar.Actions:
    return menubar.Actions(
        post=requests.put,
        frontmost=desktop.frontmost,
        pause=session.pause,
        choose_microphone=session.choose_microphone,
        open_app=session.open_window,
        open_settings=lambda: session.open_window(SETTINGS.name),
        open_history=lambda: session.open_window(HISTORY.name),
        set_up=lambda: session.open_window(PERMISSIONS.name),
        quit=lambda: AppKit.NSApp().terminate_(None),
        menu_open=session.menu_opened,
        now=loop_clock_s,
    )


@dataclass(frozen=True)
class Files:
    """The files the pages read and write beside the history, and the one writer."""

    writer: tomlfile.Writer
    dictionary_file: Path = dictionary.DEFAULT_FILE
    player: sounds.Player | None = None
    unavailable: Callable[[], frozenset[str]] = frozenset  # shortcuts another app holds


def main_window(session: Session, files: Files) -> shell.Shell:
    """The main window and its pages, each made at its first show and remade once the history opens."""
    background = runloop.background

    def numbers(made: shell.Shell) -> shell.Page:
        started = session.started
        key = started.key if started is not None else None
        parts = home_page.Parts(
            reader=history.Reader(session.parts.folder, key) if key is not None else None,
            run=background(home_page.READ_THREAD),
            settings=session.parts.settings,
            key=name_of(session.parts.settings.launched.dictation_key),
            locked=key is None and session.asking_for_key(),
            enter_key=session.show_restore_window,
        )
        page = home_page.HomePage(parts, made)
        session.dictated[HOME.name] = page.dictated
        return page

    def dictations(made: shell.Shell) -> shell.Page:
        started = session.started
        if started is None or started.key is None:
            return shell.Placeholder(HISTORY, WAITING_FOR_HISTORY)
        parts = history_page.Parts(
            reader=history.Reader(session.parts.folder, started.key),
            store=dictionary.DictionaryFile(files.dictionary_file),
            writer=files.writer.submit,
            run=background(history_page.READ_THREAD),
            copy=session.copy_text,
            key=name_of(session.parts.settings.launched.dictation_key),
            recent=session.recent,
            saver=session.saver,
        )
        page = history_page.HistoryPage(parts, made)
        session.dictated[HISTORY.name] = page.dictated
        return page

    def terms(made: shell.Shell) -> shell.Page:
        started = session.started
        if started is None or started.key is None:
            return shell.Placeholder(DICTIONARY, WAITING_FOR_HISTORY)
        reader = history.Reader(session.parts.folder, started.key)
        return dictionary_page.factory(dictionary.DictionaryFile(files.dictionary_file), reader, files.writer)(made)

    def preferences(made: shell.Shell) -> shell.Page:
        parts = settings_page.Parts(
            settings=session.parts.settings,
            login=login_item.LoginItem(),
            worker=background(settings_page.WORKER_THREAD),
            player=files.player or sounds.SystemSounds(),
            keys=settings_page.LocalFlags(),
            reveal=runloop.reveal,
            open_url=login_item.open_url_now,
            page_shown=session.settings_shown,
            data_folder=session.parts.folder,
            security=security(session),
            unavailable=files.unavailable,
            microphone_name=lambda: session.microphone_name,
            name_microphone=session.name_microphone,
        )
        return settings_page.page_factory(parts)(made)

    def grant_page(made: shell.Shell) -> shell.Page:
        return permissions.page_factory(
            session.grant_actions(set_up=session.set_up),
            seen_on=state.load(session.parts.state_file).onboarding.seen_on,
            off_at_start=frozenset(session.off_at_start),
            app_path=session.parts.app_path,
            bundle_id=session.parts.bundle_id,
            key=name_of(session.parts.settings.launched.dictation_key).symbol,
        )(made)

    factories = {HOME.name: numbers, HISTORY.name: dictations, DICTIONARY.name: terms, SETTINGS.name: preferences}
    factories[PERMISSIONS.name] = grant_page
    actions = shell.Actions(
        relaunch=session.relaunch,
        open_log=runloop.open_log,
        show_log=runloop.show_log,
        closed=session.window_closed,
        about=lambda: runloop.show_about(session.commit()),
    )
    return shell.Shell(factories, actions, autosave_name=shell.APP_NAME)


def security(session: Session) -> settings_page.Security | None:
    """The Settings page's Security box, once the history is open."""
    started = session.started
    key = started.key if started is not None else None
    if started is None or key is None:
        return None
    fingerprint = dbkey.fingerprint(key)
    return settings_page.Security(
        confirmed=lambda: session.confirmed_fingerprint == fingerprint,
        since=lambda: started.since,
        show_key=session.show_recovery_key,
        rotate=session.rotate_key,
    )


def take_left(path: Path) -> state.State:
    """What the last run left for this start (return page, Pause), cleared once read."""
    left = state.load(path)
    if left.return_page or left.paused:
        with suppress(OSError):  # a full disk must not stop dictation
            state.change(path, return_page="", paused=False)
    page = left.return_page if left.return_page in {slot.name for slot in shell.PAGES} else ""
    return replace(left, return_page=page)


def state_writer(writer: tomlfile.Writer) -> Callable[[Callable[[], object]], None]:

    def done(result: object) -> None:
        if isinstance(result, Exception):
            logs.report_error("app.state_write", result)

    return lambda job: writer.submit(job, done)


def read_grants() -> dict[Grant, Read]:
    """The three grants, read without asking; never on the main thread, as the microphone's starts a process."""
    return permissions.read_all(permissions.Reads(), microphone=True)


def open_history() -> Started:
    """dbkey.start for the app, rotating when the last run asked."""
    asked = state.load(state.DEFAULT_FILE).rotate_key
    rotate = (lambda: state.change(state.DEFAULT_FILE, rotate_key=False)) if asked else None
    return dbkey.start(store.DATA_FOLDER, keychain, app=True, rotate=rotate)


def recovery_window(model: recovery.RecoveryModel, closed: Callable[[], None]) -> recovery.RecoveryWindow:
    window = recovery.RecoveryWindow(model, on_closed=closed)
    window.show()
    return window


def onboarding_window(flow: onboarding.Flow, closed: Callable[[], None]) -> onboarding.OnboardingWindow:
    window = onboarding.OnboardingWindow(flow, on_finished=closed)
    window.show()
    return window


TEXTEDIT = "/System/Applications/TextEdit.app"


def open_textedit() -> None:
    """Open TextEdit with no file, so nothing said there is saved."""
    AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.fileURLWithPath_(TEXTEDIT))


def voiceover_on() -> bool:
    return bool(AppKit.NSWorkspace.sharedWorkspace().isVoiceOverEnabled())


def restore_window(model: recovery.RestoreModel) -> recovery.RestoreWindow:
    window = recovery.RestoreWindow(model)
    window.show()
    return window


def confirm(alert: tuple[str, str, str]) -> bool:
    """A modal alert with Cancel; whether the user chose the action. Main thread only."""
    title, text, button = alert
    shown = AppKit.NSAlert.alloc().init()
    shown.setMessageText_(title)
    shown.setInformativeText_(text)
    shown.addButtonWithTitle_(button)
    shown.addButtonWithTitle_("Cancel")
    return int(shown.runModal()) == AppKit.NSAlertFirstButtonReturn


def main(settings_file: Path) -> int:
    """Run the app until a quit (AppKit exits the process) or a signal (this returns)."""
    AppKit.NSApplication.sharedApplication()  # before the status item and the common-mode timers
    bar: list[menubar.MenuBar] = []  # made once the session exists
    requests: queue.SimpleQueue[Request] = queue.SimpleQueue()
    keys = hotkeys.HotKeys(requests.put, frontmost=desktop.frontmost, now=loop_clock_s)
    writer = tomlfile.Writer(runloop.on_main_queue)
    settings = SettingsFile(settings_file, writer.submit)
    watch = audio_devices.Watch()
    watch.start()
    microphone = Microphone(clock_ns, watch, chosen=lambda: session.microphone[0])
    player = sounds.SystemSounds()

    def close_extras() -> None:
        keys.stop()
        writer.close()  # finishes the pending writes

    def refresh_menu() -> None:
        bar[0].refresh()

    parts = Parts(
        responsible_app=grants.responsible_app,
        read_grants=read_grants,
        microphone=grants.microphone_granted,
        take_lock=lambda: startup.take_lock(store.DATA_FOLDER, Mode.APP),
        open_history=open_history,
        restore=lambda typed: dbkey.restore(store.DATA_FOLDER, keychain, typed),
        load_model=startup.load_model,
        read_stamp=lambda settings: startup.read_stamp(Mode.APP, settings),
        begin=functools.partial(real_begin, microphone=microphone, player=player),
        on_main=runloop.on_main_queue,
        hide=lambda: AppKit.NSApp().hide_(None),
        quit_later=runloop.quit_later,
        relaunch=runloop.relaunch,
        recovery_window=recovery_window,
        onboarding_window=onboarding_window,
        request=permissions.request,
        open_settings=grants.open_settings,
        open_textedit=open_textedit,
        voiceover=voiceover_on,
        app_path=runloop.own_app_path(),
        bundle_id=runloop.own_bundle_id(),
        on_writer=state_writer(writer),
        restore_window=restore_window,
        authenticate=lambda reason, answer: auth.ask(reason, answer, runloop.on_main_queue),
        confirm=confirm,
        close_extras=close_extras,
        refresh_menu=refresh_menu,
        save_microphone=microphone_saver(settings, microphone),
        background=runloop.background("grant-watch"),
        desktop=startup.mac_desktop(),
        after=timers.after,
        reveal=runloop.reveal,
        settings=settings,
        model_present=engine.present,
        download_started=lambda: model_files.started(model_files.folder()),
        download_model=lambda progress, done: runloop.background("model-download")(
            lambda: model_files.download(model_files.folder(), progress), done
        ),
    )
    session = Session(parts, requests=requests)
    window = main_window(session, Files(writer, player=player, unavailable=lambda: keys.unavailable))
    session.window = window
    window.install_menu()
    keys.start()  # no grant: a registered key is consumed, and the app in front never sees it
    bar.append(menu_bar(session, requests, watch, microphone, keys))
    session.watch_grants()
    timers.repeat(GRANT_WATCH_S, session.watch_grants)
    return run_app(session)


def run_app(session: Session) -> int:
    """Give the session the app's delegate, hold off App Nap, and run it."""
    app = AppKit.NSApplication.sharedApplication()
    delegate = SBAppDelegate.alloc().init()
    delegate.session = session
    app.setDelegate_(delegate)  # before finishLaunching
    activity = Foundation.NSProcessInfo.processInfo().beginActivityWithOptions_reason_(ACTIVITY, ACTIVITY_REASON)
    try:
        return session.run()  # `delegate` stays referenced until here: NSApp holds its delegate weakly
    finally:
        Foundation.NSProcessInfo.processInfo().endActivity_(activity)
