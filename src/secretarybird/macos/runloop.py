"""The main run loop, the quit, the relaunch and the bundle."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

import AppKit
import Quartz

from secretarybird import tomlfile
from secretarybird.logs import console, log, report_error
from secretarybird.macos import timers

if TYPE_CHECKING:
    from collections.abc import Callable

MAIN_SLICE_S = 0.05  # return to Python this often, so signals are handled
QUIT_LIMIT_S = 10.0
QUIT_POLL_S = 0.05
RELAUNCH_LIMIT = 3  # hang relaunches per RELAUNCH_WINDOW_S
RELAUNCH_WINDOW_S = 600.0
RELAUNCHES = Path.home() / "Library" / "Application Support" / "Secretarybird" / "relaunches"  # epoch times
RELAUNCH_POLL_S = 0.1
OPEN = "/usr/bin/open"
SHORT_VERSION_KEY = "CFBundleShortVersionString"
CREDITS_PAGE = Path("Contents") / "Resources" / "Credits.html"  # from packaging/release/notices.py
COMMIT_KEY = "SBSourceCommit"  # set by packaging/release/build_release.sh
LOG_KEY = "SBLogPath"  # set in packaging/Info.plist.in


def run_main_loop(done: Callable[[], bool]) -> None:
    """Main thread only."""
    reported: set[type[Exception]] = set()
    while not done():
        try:
            ran = Quartz.CFRunLoopRunInMode(Quartz.kCFRunLoopDefaultMode, MAIN_SLICE_S, False)
            if ran == Quartz.kCFRunLoopRunFinished:  # no sources yet: it returned at once
                time.sleep(MAIN_SLICE_S)
            dispatch_events()
        except Exception as error:  # one failed callback must not end the app
            if type(error) not in reported:  # once per type: a failing draw fails every redraw
                reported.add(type(error))
                report_error("main_loop", error)


_launch = {"finished": False}


def dispatch_events() -> None:
    """What NSApplication.run would do."""
    app = AppKit.NSApp()
    if app is None:
        return
    if not _launch["finished"]:
        _launch["finished"] = True
        app.finishLaunching()  # after the delegate is set, so Apple events reach it
    past = AppKit.NSDate.distantPast()
    while (
        event := app.nextEventMatchingMask_untilDate_inMode_dequeue_(
            AppKit.NSEventMaskAny,
            past,
            AppKit.NSDefaultRunLoopMode,
            True,
        )
    ) is not None:
        app.sendEvent_(event)


def quit_later(
    finished: Callable[[], bool],
    cleanup: Callable[[bool], None],
    *,
    clock: Callable[[], float] = time.monotonic,
    repeat: Callable[[float, Callable[[], bool]], object] = timers.repeat,
    reply: Callable[[], None] | None = None,
) -> int:
    """Answer applicationShouldTerminate_ once the stop finishes or times out."""
    # a common-mode timer, because AppKit's quit modal loop runs no slice of run_main_loop
    deadline = clock() + QUIT_LIMIT_S
    replied = [False]

    def tick() -> bool:
        if replied[0]:
            return True
        late = clock() >= deadline
        if not late and not finished():
            return False
        replied[0] = True
        try:
            cleanup(late)
        except Exception as error:  # still reply, or the app never quits
            log.error("quit.cleanup_failed", error_type=type(error).__name__)
        finally:
            for stream in (sys.stdout, sys.stderr):
                with suppress(OSError, ValueError):
                    stream.flush()
            (reply or _reply_terminate)()  # AppKit exits right after: nothing in Python runs later
        return True

    repeat(QUIT_POLL_S, tick)
    return int(AppKit.NSTerminateLater)


def _reply_terminate() -> None:
    AppKit.NSApp().replyToApplicationShouldTerminate_(True)


def own_app_path() -> Path | None:
    path = Path(str(AppKit.NSBundle.mainBundle().bundlePath()))
    return path if path.suffix == ".app" else None


def bundle_version() -> str | None:
    if own_app_path() is None:
        return None
    found = AppKit.NSBundle.mainBundle().objectForInfoDictionaryKey_(SHORT_VERSION_KEY)
    return None if found is None else str(found)


def bundle_commit() -> str | None:
    if own_app_path() is None:
        return None
    found = AppKit.NSBundle.mainBundle().objectForInfoDictionaryKey_(COMMIT_KEY)
    return None if found is None else str(found)


def credits_text(page: Path) -> Any:
    """In the label colour, for Dark Mode."""
    if not page.is_file():
        return None
    options = {AppKit.NSDocumentTypeDocumentOption: AppKit.NSHTMLTextDocumentType}
    url = AppKit.NSURL.fileURLWithPath_(str(page))
    made, _attributes, _error = AppKit.NSAttributedString.alloc().initWithURL_options_documentAttributes_error_(
        url, options, None, None
    )
    if made is None:
        return None
    text = made.mutableCopy()
    label = AppKit.NSColor.labelColor()
    text.addAttribute_value_range_(AppKit.NSForegroundColorAttributeName, label, (0, text.length()))
    return text


def show_about(commit: str | None) -> None:
    AppKit.NSApp().activateIgnoringOtherApps_(True)
    options: dict[str, Any] = {AppKit.NSAboutPanelOptionVersion: commit} if commit is not None else {}
    app = own_app_path()
    page = credits_text(app / CREDITS_PAGE) if app is not None else None
    if page is not None:
        options[AppKit.NSAboutPanelOptionCredits] = page
    AppKit.NSApp().orderFrontStandardAboutPanelWithOptions_(options)


def log_path() -> Path | None:
    value = AppKit.NSBundle.mainBundle().objectForInfoDictionaryKey_(LOG_KEY)
    return None if value is None else Path(str(value)).expanduser()


def open_log() -> str:
    """What went wrong, or ""."""
    path = log_path()
    if path is None:
        return "no log: not running as the app, so the lines go to the terminal"
    if not path.exists():
        return f"no log yet at {path}"
    if not AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.fileURLWithPath_(str(path))):
        return f"the log could not be opened: {path}"
    return ""


def show_log() -> str:
    """What went wrong, or ""."""
    path = log_path()
    if path is None:
        return "no log: not running as the app, so the lines go to the terminal"
    if not reveal(path):
        return f"no log yet at {path}"
    return ""


def reveal(path: Path) -> bool:
    if not path.exists():
        return False
    AppKit.NSWorkspace.sharedWorkspace().activateFileViewerSelectingURLs_([AppKit.NSURL.fileURLWithPath_(str(path))])
    return True


def recent_relaunches(counter: Path = RELAUNCHES, clock: Callable[[], float] = time.time) -> list[float]:
    try:
        words = counter.read_text().split()
    except FileNotFoundError:
        return []
    now, times = clock(), []
    for word in words:
        with suppress(ValueError):
            times.append(float(word))
    return sorted(t for t in times if 0 <= now - t < RELAUNCH_WINDOW_S)


def waiter(pid: int, app: Path) -> list[str]:
    script = (
        f"while kill -0 {pid} 2>/dev/null; do /bin/sleep {RELAUNCH_POLL_S}; done; "
        f"exec {OPEN} -g {shlex.quote(str(app))}"
    )
    return ["/bin/sh", "-c", script]


def spawn_detached(argv: list[str]) -> None:
    subprocess.Popen(  # a fixed line from `waiter`, its path quoted
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def relaunch(
    *,
    app: Path | None = None,
    counter: Path = RELAUNCHES,
    spawn: Callable[[list[str]], None] = spawn_detached,
    clock: Callable[[], float] = time.time,
    counted: bool = True,
) -> str | None:
    """None if arranged, else the refusal line. App mode only."""
    app = app or own_app_path()
    if app is None:
        return refuse(why="not_an_app")
    recent = recent_relaunches(counter, clock)
    if counted and len(recent) >= RELAUNCH_LIMIT:
        return refuse(why="limit", recent=len(recent), limit=RELAUNCH_LIMIT, window_s=RELAUNCH_WINDOW_S)
    times = [*recent, clock()][-RELAUNCH_LIMIT:] if counted else recent
    if counted:
        # written before the spawn, so a relaunch that crashes still counts
        tomlfile.atomic_write(counter, "".join(f"{t:.3f}\n" for t in times).encode())
    spawn(waiter(os.getpid(), app))
    log.info("relaunch.arranged", app=app.name, count=len(times), limit=RELAUNCH_LIMIT, window_s=RELAUNCH_WINDOW_S)
    return None


def refuse(**fields: object) -> str:
    log.warning("relaunch.refused", **fields)
    return console("relaunch.refused", **fields)


def use_accessory_policy() -> None:
    """Terminal mode: the pill shows over full-screen Spaces, with no Dock icon."""
    AppKit.NSApplication.sharedApplication().setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)


def on_main_queue(work: Callable[[], None]) -> None:
    """Any thread."""

    def guarded() -> None:
        try:
            work()
        except Exception as error:  # must not reach AppKit
            log.error("app.error", where="main_queue", error_type=type(error).__name__)

    AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(guarded)


# run a job off the main thread; `done` gets its result or exception on the main thread
type Submit = Callable[[Callable[[], object], Callable[[object], None]], None]


def background(name: str, on_main: Callable[[Callable[[], None]], None] = on_main_queue) -> Submit:
    """One daemon thread per job, so a hung job never holds the quit."""

    def run(work: Callable[[], object], done: Callable[[object], None]) -> None:
        def body() -> None:
            try:
                result = work()
            except Exception as error:
                result = error
            on_main(lambda: done(result))

        threading.Thread(target=body, name=name, daemon=True).start()

    return run


def own_bundle_id() -> str | None:
    found = AppKit.NSBundle.mainBundle().bundleIdentifier()
    return None if found is None else str(found)


LOGIN_ITEM_CODE = int.from_bytes(b"lgit")  # keyAELaunchedAsLogInItem
PROPERTY_DATA_CODE = int.from_bytes(b"prdt")  # keyAEPropData


def launched_at_login() -> bool:
    """Whether macOS launched this as a login item. Call in applicationWillFinishLaunching_."""
    # unknown reads as False, so the recovery window may open at login but never stays shut
    event = AppKit.NSAppleEventManager.sharedAppleEventManager().currentAppleEvent()
    found = event.paramDescriptorForKeyword_(PROPERTY_DATA_CODE) if event is not None else None
    return found is not None and int(found.enumCodeValue()) == LOGIN_ITEM_CODE
