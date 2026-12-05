"""The start-up steps both modes run: lock, history, grants, model, stamp, key tap, pill."""

from __future__ import annotations

import os
import queue
import threading
from contextlib import nullcontext, suppress
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import IO, TYPE_CHECKING

from secretarybird import audio_devices, dbkey, engine, paste, state, store
from secretarybird.dictation import EXIT_HUNG, Entry, KeyPoll, Outside, Presses, clock_ns, summary
from secretarybird.indicator import DrawSlot, Guarded, Indicator, NullIndicator
from secretarybird.interrupts import Interrupts, watchdog
from secretarybird.keys import CONTROL, DICTATION_KEYS, OPTION, KeyEvent, KeyKind, Modifier, classify, name_of
from secretarybird.logs import log
from secretarybird.loop import run
from secretarybird.macos import desktop, grants, runloop
from secretarybird.microphone import Microphone
from secretarybird.saving import LOCK_FILE, hold_lock
from secretarybird.stamp import Mode, ModelStamp, Stamp, read_version

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from secretarybird.settings import Settings

TRANSLOCATED = "AppTranslocation"  # Gatekeeper's read-only copy of a quarantined app
VOLUMES = "/Volumes"
LOAD_LIMIT_S = 300.0  # a cold load takes seconds; this long means it hung
EXIT_SETUP = 2
ACCESSIBILITY = "accessibility"


class Step(StrEnum):
    """The step that stopped the start."""

    SETTINGS = "settings"
    LOCK = "lock"
    STORE = "store"
    GRANTS = "grants"
    TAP = "tap"
    MODEL = "model"
    STARTUP = "startup"
    PLACE = "place"  # running from the disk image


class SetupError(Exception):
    """A step that stops the start, with the lines that say why and what to do."""

    def __init__(self, step: Step, *lines: str) -> None:
        super().__init__(lines[0])
        self.step = step
        self.lines = lines


def stopped(step: Step, lines: list[str] | tuple[str, ...]) -> None:
    log.error("setup.stopped", step=step, lines=list(lines))


def take_lock(folder: Path, holder: Mode) -> IO[str]:
    """Take the data folder's lock and write `holder` in it, so a refused start can say who holds it."""
    lock = hold_lock(folder)
    if lock is None:
        raise SetupError(Step.LOCK, lock_refused(folder, holder))
    with suppress(OSError):  # the name only words a refusal
        lock.truncate(0)
        lock.write(f"{holder}\n")
        lock.flush()
    return lock


def lock_refused(folder: Path, holder: Mode) -> str:
    try:
        other = (folder / LOCK_FILE).read_text().strip()
    except OSError:
        other = ""
    if other == Mode.APP and holder is Mode.TERMINAL:
        return "the app is running: quit it first"
    if other == Mode.TERMINAL and holder is Mode.APP:
        return f"secretarybird is running in a terminal on {folder}: stop it with Ctrl-C, then Relaunch"
    return f"another secretarybird is already running on {folder}"


def open_history(folder: Path, keychain: dbkey.Keychain, state_file: Path) -> store.Saver:
    """The terminal's history; SetupError when it does not open."""
    started = dbkey.start(folder, keychain, app=False)  # never writes the Keychain or makes the key
    if started.outcome is not dbkey.Outcome.OPEN or started.key is None:
        raise SetupError(Step.STORE, started.reason)
    if state.load(state_file).confirmed_fingerprint != dbkey.fingerprint(started.key):
        log.warning("dbkey.unconfirmed")
    return store.Saver(folder, started.key)


def missing_grant(grant: grants.Grant, app: str) -> list[str]:
    """A missing grant's two lines: what it stops, and where to turn it on."""
    if grant is grants.Grant.INPUT_MONITORING:
        return [
            f"Input Monitoring is not granted to {app}, so the key cannot be heard.",
            f"System Settings > Privacy & Security > Input Monitoring: turn on {app}, then quit and reopen {app}.",
        ]
    if grant is grants.Grant.ACCESSIBILITY:
        return [
            f"Accessibility is not granted to {app}: each text is left on the clipboard, not pasted.",
            f"System Settings > Privacy & Security > Accessibility: turn on {app}, then quit and reopen {app}.",
        ]
    return [
        f"Microphone is not granted to {app}: each dictation would hear nothing.",
        f"System Settings > Privacy & Security > Microphone: turn on {app}.",
    ]


def misplaced(app: Path | None) -> list[str]:
    """The lines that stop a start from the disk image or a translocated copy, whose paths go away; else []."""
    if app is None:
        return []
    translocated = TRANSLOCATED in app.parts
    on_image = app.is_relative_to(VOLUMES) and not os.access(app.parent, os.W_OK)
    if not (translocated or on_image):
        return []
    return [
        "Secretarybird is running from its disk image.",
        "Quit it, drag Secretarybird to the Applications folder, then open it from there.",
    ]


def check_grants(app: str) -> list[str]:
    """SetupError without Input Monitoring; the warning lines without Accessibility."""
    if not grants.input_monitoring_granted():
        raise SetupError(Step.GRANTS, *missing_grant(grants.Grant.INPUT_MONITORING, app))
    return [] if grants.accessibility_granted() else missing_grant(grants.Grant.ACCESSIBILITY, app)


def load_model(settings: Settings, on_hang: Callable[[], None]) -> engine.Engine:
    """Build and warm the engine; `on_hang` runs if that takes LOAD_LIMIT_S."""
    with watchdog(LOAD_LIMIT_S, on_hang):
        return engine.LocalEngine.load(settings.precision)


def read_stamp(mode: Mode, settings: Settings) -> Stamp:
    """The run's stamp for every record, read once after the model loads."""
    try:
        revision: str | None = engine.snapshot().name
    except engine.ModelError:
        revision = None
    version = read_version(mode, runloop.bundle_version(), bundled=runloop.bundle_commit())
    return Stamp(mode, version, ModelStamp(engine.REPO, revision), settings.precision)


class KeyQueue:
    """The key tap's events, queued for the loop; None ends a wait at once."""

    def __init__(self, key: Modifier) -> None:
        self.key = DICTATION_KEYS[key]
        self.events: queue.Queue[KeyEvent | None] = queue.Queue()
        self.on_down: Callable[[], None] = lambda: None  # each key-down, before the loop takes it

    def wake(self) -> None:
        self.events.put(None)

    def on_key(self, event_type: int, keycode: int, flags: int, source: int) -> None:  # main run loop
        kind = classify(event_type, keycode, flags, source, self.key)
        if kind is not None:
            self.events.put(KeyEvent(kind, clock_ns()))
            if kind is KeyKind.DOWN:
                self.on_down()

    def next_key(self, timeout_s: float) -> KeyEvent | None:
        try:
            return self.events.get(timeout=timeout_s) if timeout_s > 0 else self.events.get_nowait()
        except queue.Empty:
            return None

    def is_down(self) -> bool:
        return desktop.key_is_down(self.key.poll_mask)


def start_tap(
    keys: KeyQueue,
    app: str,
    after: Callable[[float, Callable[[], None]], object],
    heard: Callable[[bool], None] = lambda _heard: None,
) -> desktop.KeyTap:
    """Start the key tap; SetupError when the system refuses it. Main thread only."""
    tap = desktop.KeyTap(keys.on_key, after, heard)
    if not tap.start():
        raise SetupError(Step.TAP, f"the key tap could not start: check Input Monitoring for {app}")
    return tap


def make_indicator(
    settings: Settings, *, accessory: bool = True, slot: DrawSlot | None = None
) -> tuple[Indicator, Callable[[], None]]:
    """The guarded pill and how to close it; nothing with pill = false. Main thread only."""
    if not settings.pill:
        return NullIndicator(), lambda: None
    from secretarybird.pill.cards import attach  # AppKit's windows only when the pill is on
    from secretarybird.pill.view import Pill

    try:
        if accessory:
            runloop.use_accessory_policy()  # terminal mode: no Dock icon
        pill = Pill(slot=slot)
        overlay = attach(pill, name_of(settings.dictation_key))
    except Exception as error:  # the pill never stops the tool
        log.warning("pill.start_failed", error_type=type(error).__name__)
        return NullIndicator(), lambda: None

    def close() -> None:
        with suppress(Exception):
            overlay.close()
            pill.close()

    return Guarded(pill), close


@dataclass
class PreLoop:
    """The clipboard while no loop runs; the app schedules `settle`, and a quit or hang calls `restore_now`."""

    clipboard: paste.Clipboard
    handed: paste.Clipboard | None = None  # the loop's, from `hand_over`

    @classmethod
    def on(cls, desk: paste.Desktop) -> PreLoop:
        return cls(paste.Clipboard(desk, clock_ns, nullcontext))

    def copy(self, text: str) -> bool:
        return self.clipboard.copy(text)

    def copy_secret(self, text: str) -> bool:
        return self.clipboard.copy_concealed(text)

    def settle(self) -> float | None:
        """Clear the key once due; the seconds left (a sleep can wake a timer early)."""
        self.clipboard.poll()
        return self.clipboard.due_in()

    def hand_over(self, out: Outside) -> None:
        out.clipboard.pending, self.clipboard.pending = self.clipboard.pending, None
        self.handed = out.clipboard

    def restore_now(self, *, with_loop: bool = False) -> None:
        """`with_loop` also settles the loop's, whose thread may be stuck: at a quit."""
        self.clipboard.restore_now()
        if with_loop and self.handed is not None:
            self.handed.restore_now(shielded=False)  # the main thread: the loop's shield would raise the quit


def mac_desktop() -> paste.Desktop:
    """The Mac's clipboard, frontmost app and paste."""
    return desktop.desktop()


def outside(
    speech: engine.Engine,
    keys: KeyQueue,
    interrupts: Interrupts,
    indicator: Indicator,
    *,
    exit_now: Callable[[int], object] = os._exit,
    stamp: Stamp | None = None,
    microphone: Microphone | None = None,
    slot: DrawSlot | None = None,
) -> Outside:
    """The real Outside for the loop; without a `microphone`, the default input with a device watch."""
    if microphone is None:
        watch = audio_devices.Watch()
        watch.start()
        microphone = Microphone(clock_ns, watch)
    presses = Presses()
    keys.on_down = presses.down
    return Outside(
        presses=presses,
        next_key=keys.next_key,
        dictation_key=KeyPoll(keys.is_down),
        open_mic=microphone.open,
        refresh_mic=microphone.refresh,
        transcribe=speech.transcribe,
        warm=speech.warm,
        free_cache=engine.free_cache,
        desktop=desktop.desktop(),
        shield=interrupts.shield,
        sleep=interrupts.sleep,
        check_stop=interrupts.check,
        indicator=indicator,
        exit_now=exit_now,
        stamp=stamp,
        modifiers_down=lambda: desktop.key_is_down(CONTROL | OPTION),
        drawn=slot or DrawSlot(),
    )


def say_ready(settings: Settings, started_ns: int, how_to_stop: str, stamp: Stamp | None) -> None:
    """The ready line, with the run's stamp."""
    run_fields = asdict(stamp) if stamp is not None else {}
    log.info(
        "run.ready",
        seconds=round((clock_ns() - started_ns) / 1e9, 1),
        dictation_key=settings.dictation_key,
        how_to_stop=how_to_stop,
        **{name: run_fields.get(name) for name in ("mode", "version", "model", "precision")},
    )


def load_hung() -> None:
    try:
        log.error("model.load_hung", limit_s=LOAD_LIMIT_S)
    finally:
        os._exit(EXIT_HUNG)


@dataclass
class Loop:
    """The dictation loop running on its worker thread, and what ended it."""

    worker: threading.Thread
    ended: list[BaseException] = field(default_factory=list)

    def finished(self) -> bool:
        return not self.worker.is_alive()

    def result(self) -> None:
        """Raise what ended the loop."""
        if self.ended:
            raise self.ended[0]


def start_loop(out: Outside, settings: Settings, entries: list[Entry]) -> Loop:
    """Start the loop on a worker thread named "dictation"."""
    ended: list[BaseException] = []

    def work() -> None:
        try:
            run(out, settings, entries)
        except BaseException as error:
            ended.append(error)

    loop = Loop(threading.Thread(target=work, name="dictation", daemon=True), ended)
    loop.worker.start()
    return loop


def run_loop(out: Outside, settings: Settings, entries: list[Entry]) -> None:
    """Run the loop on a worker while the main thread runs the run loop; raise what ended it."""
    loop = start_loop(out, settings, entries)
    runloop.run_main_loop(loop.finished)
    loop.result()


def wind_down(
    tap: desktop.KeyTap | None,
    close_indicator: Callable[[], None],
    entries: list[Entry],
    lock: IO[str],
    saver: store.Saver | None = None,
) -> None:
    """Stop the tap, close the pill and history, log the summary, release the lock."""
    if tap is not None:
        tap.stop()
    close_indicator()
    if saver is not None:
        saver.close()
    log.info("run.summary", **summary(entries))
    lock.close()
