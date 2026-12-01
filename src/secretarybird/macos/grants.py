"""The three grants: probes never prompt, requests come only from app mode's buttons."""

from __future__ import annotations

import ctypes
import functools
import os
import subprocess
from collections.abc import Callable
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Any

import AppKit
import ApplicationServices
import objc
import Quartz

from secretarybird.logs import log
from secretarybird.macos import runloop


def input_monitoring_granted() -> bool:
    return bool(Quartz.CGPreflightListenEventAccess())


def accessibility_granted() -> bool:
    return bool(ApplicationServices.AXIsProcessTrusted())


class Grant(StrEnum):
    """In the order the Permissions page lists them."""

    MICROPHONE = "Microphone"
    ACCESSIBILITY = "Accessibility"
    INPUT_MONITORING = "Input Monitoring"


SETTINGS_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_"
SETTINGS_ANCHOR = {
    Grant.MICROPHONE: "Microphone",
    Grant.ACCESSIBILITY: "Accessibility",
    Grant.INPUT_MONITORING: "ListenEvent",
}


def settings_url(grant: Grant) -> str:
    return SETTINGS_PANE + SETTINGS_ANCHOR[grant]


def open_settings(grant: Grant) -> bool:
    url = AppKit.NSURL.URLWithString_(settings_url(grant))
    return bool(AppKit.NSWorkspace.sharedWorkspace().openURL_(url))


def request_accessibility(*, settings: Callable[[Grant], object] = open_settings) -> bool:
    """Also open the pane when not trusted: macOS prompts only once."""
    options = {ApplicationServices.kAXTrustedCheckOptionPrompt: True}
    if ApplicationServices.AXIsProcessTrustedWithOptions(options):
        return True
    settings(Grant.ACCESSIBILITY)
    return False


def request_input_monitoring(*, settings: Callable[[Grant], object] = open_settings) -> bool:
    """A grant takes effect only after a relaunch."""
    if Quartz.CGRequestListenEventAccess():
        return True
    settings(Grant.INPUT_MONITORING)
    return False


AV_FOUNDATION = "/System/Library/Frameworks/AVFoundation.framework"
AUDIO_MEDIA = "soun"  # AVMediaTypeAudio
FRESH_READ = (
    "/usr/bin/osascript",
    "-l",
    "JavaScript",
    "-e",
    (
        f'$.NSBundle.bundleWithPath("{AV_FOUNDATION}").load; '
        f'$.NSClassFromString("AVCaptureDevice").authorizationStatusForMediaType("{AUDIO_MEDIA}")'
    ),
)  # a new process has no cached answer
FRESH_READ_LIMIT_S = 2.0  # the read takes about 40 ms


class MicrophoneAccess(IntEnum):
    """AVAuthorizationStatus for audio."""

    NOT_ASKED = 0
    RESTRICTED = 1
    DENIED = 2
    GRANTED = 3


REQUEST_ACCESS = b"requestAccessForMediaType:completionHandler:"
REQUEST_ACCESS_BLOCK = {
    "arguments": {
        3: {  # 0 is the class and 1 the selector; 2 is the media type
            "callable": {"retval": {"type": b"v"}, "arguments": {0: {"type": b"^v"}, 1: {"type": b"Z"}}},
        },
    },
}  # void (^)(BOOL granted), which objc.loadBundle does not know


@functools.cache
def capture_device() -> Any:
    """Through objc.loadBundle: no PyObjC AVFoundation package."""
    objc.registerMetaDataForSelector(b"AVCaptureDevice", REQUEST_ACCESS, REQUEST_ACCESS_BLOCK)
    found: dict[str, Any] = {}
    objc.loadBundle("AVFoundation", found, bundle_path=AV_FOUNDATION, scan_classes=True)
    return found.get("AVCaptureDevice")


def microphone_access_here() -> MicrophoneAccess | None:
    """TCC caches the first answer in this process."""
    try:
        device = capture_device()
        return None if device is None else MicrophoneAccess(int(device.authorizationStatusForMediaType_(AUDIO_MEDIA)))
    except Exception:
        return None


Run = Callable[..., subprocess.CompletedProcess[str]]  # subprocess.run


def microphone_access_fresh(run: Run = subprocess.run) -> MicrophoneAccess | None:
    try:
        done = run(FRESH_READ, capture_output=True, text=True, timeout=FRESH_READ_LIMIT_S, check=False)
        return MicrophoneAccess(int(done.stdout.strip())) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def microphone_access(
    here: Callable[[], MicrophoneAccess | None] = microphone_access_here,
    fresh: Callable[[], MicrophoneAccess | None] = microphone_access_fresh,
) -> MicrophoneAccess | None:
    """Anything but GRANTED here may be stale, so it is read fresh."""
    now = here()
    if now is MicrophoneAccess.GRANTED:
        return now
    again = fresh()
    return now if again is None else again


def microphone_now() -> MicrophoneAccess | None:
    """Fresh first, so a revoke shows. Not on the main thread."""
    fresh = microphone_access_fresh()
    return fresh if fresh is not None else microphone_access_here()


def microphone_granted() -> bool | None:
    """Not on the main thread."""
    access = microphone_now()
    return None if access is None else access is MicrophoneAccess.GRANTED


def say_microphone_answer(granted: bool) -> None:
    (log.info if granted else log.warning)("microphone.answered", granted=granted)


def request_microphone(
    *,
    access: Callable[[], MicrophoneAccess | None] = microphone_access,
    device: Callable[[], Any] = capture_device,
    on_main: Callable[[Callable[[], None]], None] = runloop.on_main_queue,
    answered: Callable[[bool], None] = say_microphone_answer,
    settings: Callable[[Grant], object] = open_settings,
) -> bool:
    """True when granted already; denied or failed opens the pane instead."""
    now = access()
    if now is MicrophoneAccess.GRANTED:
        return True
    if now in {MicrophoneAccess.DENIED, MicrophoneAccess.RESTRICTED}:
        settings(Grant.MICROPHONE)
        return False

    def handler(granted: bool) -> None:
        on_main(lambda: answered(bool(granted)))

    try:
        found = device()
        if found is not None:
            found.requestAccessForMediaType_completionHandler_(AUDIO_MEDIA, handler)
    except Exception as error:
        log.error("app.error", where="microphone_request", error_type=type(error).__name__)
        found = None
    if found is None:
        settings(Grant.MICROPHONE)
    return False


def responsible_app() -> str:
    """The app macOS holds this process's permissions against."""
    # private libSystem call: any failure falls back to a general name
    try:
        find = ctypes.CDLL(None).responsibility_get_pid_responsible_for_pid
        find.restype, find.argtypes = ctypes.c_int, [ctypes.c_int]
        pid = int(find(os.getpid()))
    except (AttributeError, OSError):
        return "your terminal app"
    app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is not None and app.localizedName():
        return str(app.localizedName())
    buffer = ctypes.create_string_buffer(4096)  # PROC_PIDPATHINFO_MAXSIZE
    if ctypes.CDLL(None).proc_pidpath(pid, buffer, len(buffer)) > 0:
        path = buffer.value.decode()
        if ".app/" in path:
            return Path(path[: path.index(".app/") + len(".app")]).stem
    return "your terminal app"
