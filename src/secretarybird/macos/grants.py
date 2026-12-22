"""Check and request the three grants. Probes never prompt, and requests come only from app mode's buttons."""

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
    """List the grants in the order the Permissions page shows them."""

    MICROPHONE = "Microphone"
    ACCESSIBILITY = "Accessibility"
    INPUT_MONITORING = "Input Monitoring"
    SYSTEM_AUDIO = "System Audio Recording"  # Needed only while pausing media is on.


SETTINGS_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_"
SETTINGS_ANCHOR = {
    Grant.MICROPHONE: "Microphone",
    Grant.ACCESSIBILITY: "Accessibility",
    Grant.INPUT_MONITORING: "ListenEvent",
    Grant.SYSTEM_AUDIO: "AudioCapture",
}


def settings_url(grant: Grant) -> str:
    return SETTINGS_PANE + SETTINGS_ANCHOR[grant]


def open_settings(grant: Grant) -> bool:
    url = AppKit.NSURL.URLWithString_(settings_url(grant))
    return bool(AppKit.NSWorkspace.sharedWorkspace().openURL_(url))


def request_accessibility(*, settings: Callable[[Grant], object] = open_settings) -> bool:
    """Ask for Accessibility, and also open its pane when not trusted, because macOS prompts only once."""
    options = {ApplicationServices.kAXTrustedCheckOptionPrompt: True}
    if ApplicationServices.AXIsProcessTrustedWithOptions(options):
        return True
    settings(Grant.ACCESSIBILITY)
    return False


def request_input_monitoring(*, settings: Callable[[Grant], object] = open_settings) -> bool:
    """Ask for Input Monitoring, and open its pane if it is not granted.

    A grant takes effect only after a relaunch.
    """
    if Quartz.CGRequestListenEventAccess():
        return True
    settings(Grant.INPUT_MONITORING)
    return False


TCC_BUNDLE = "/System/Library/PrivateFrameworks/TCC.framework"
AUDIO_CAPTURE = "kTCCServiceAudioCapture"  # The System Audio Recording grant, which process taps need.
REQUEST_SYSTEM_AUDIO = (
    "TCCAccessRequest",
    b"v@@@?",
    "",
    {"arguments": {2: {"callable": {"retval": {"type": b"v"}, "arguments": {0: {"type": b"^v"}, 1: {"type": b"Z"}}}}}},
)  # void TCCAccessRequest(service, options, void (^completion)(BOOL granted)): private, but it is what prompts.


class SystemAudioAccess(IntEnum):
    """TCCAccessPreflight's answer for System Audio Recording."""

    GRANTED = 0
    DENIED = 1
    NOT_ASKED = 2


@functools.cache
def _tcc() -> dict[str, Any]:
    """Load the private TCC calls, or return none of them. Any failure leaves them out."""
    found: dict[str, Any] = {}
    try:
        bundle = objc.loadBundle("TCC", {}, bundle_path=TCC_BUNDLE, scan_classes=False)
        objc.loadBundleFunctions(bundle, found, [("TCCAccessPreflight", b"i@@"), REQUEST_SYSTEM_AUDIO])
    except Exception:
        found.clear()
    return found


def system_audio_access() -> SystemAudioAccess | None:
    """Read the System Audio Recording grant without asking. None when it cannot be read."""
    try:
        read = _tcc().get("TCCAccessPreflight")
        return None if read is None else SystemAudioAccess(int(read(AUDIO_CAPTURE, None)))
    except Exception:
        return None


def tcc_request() -> Any:
    """Return the private TCCAccessRequest, or None. Calling it is what makes macOS prompt."""
    return _tcc().get("TCCAccessRequest")


def system_audio_off() -> bool:
    """Return whether System Audio Recording is denied, or was never asked for, so a tap would hear silence.

    Unknown counts as on: the tap is made and a failure is logged as it happens.
    """
    return system_audio_access() in {SystemAudioAccess.DENIED, SystemAudioAccess.NOT_ASKED}


def say_system_audio_answer(granted: bool) -> None:
    (log.info if granted else log.warning)("system_audio.answered", granted=granted)


def request_system_audio(
    *,
    access: Callable[[], SystemAudioAccess | None] = system_audio_access,
    ask: Callable[[], Any] = lambda: tcc_request(),
    on_main: Callable[[Callable[[], None]], None] = runloop.on_main_queue,
    answered: Callable[[bool], None] = say_system_audio_answer,
    settings: Callable[[Grant], object] = open_settings,
) -> bool:
    """Return True if System Audio Recording is granted already.

    Otherwise ask for it with the private TCCAccessRequest, which is the only call that makes macOS prompt for it: a
    tap does not. If it was denied, or the call is missing or fails, open the pane instead. A grant takes effect after
    a relaunch.
    """
    now = access()
    if now is SystemAudioAccess.GRANTED:
        return True
    if now is SystemAudioAccess.DENIED:
        settings(Grant.SYSTEM_AUDIO)
        return False

    def handler(granted: bool) -> None:
        on_main(lambda: answered(bool(granted)))

    try:
        request = ask()
        if request is None:
            settings(Grant.SYSTEM_AUDIO)
        else:
            request(AUDIO_CAPTURE, None, handler)
    except Exception as error:
        log.error("app.error", where="system_audio_request", error_type=type(error).__name__)
        settings(Grant.SYSTEM_AUDIO)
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
)  # Read the status in a new process, because a new process has no cached answer.
FRESH_READ_LIMIT_S = 2.0  # The read takes about 40 ms.


class MicrophoneAccess(IntEnum):
    """AVAuthorizationStatus for audio."""

    NOT_ASKED = 0
    RESTRICTED = 1
    DENIED = 2
    GRANTED = 3


REQUEST_ACCESS = b"requestAccessForMediaType:completionHandler:"
REQUEST_ACCESS_BLOCK = {
    "arguments": {
        3: {  # Argument 0 is the class, 1 is the selector and 2 is the media type.
            "callable": {"retval": {"type": b"v"}, "arguments": {0: {"type": b"^v"}, 1: {"type": b"Z"}}},
        },
    },
}  # Describes the block void (^)(BOOL granted), which objc.loadBundle does not know.


@functools.cache
def capture_device() -> Any:
    """Load AVCaptureDevice with objc.loadBundle, because there is no PyObjC AVFoundation package."""
    objc.registerMetaDataForSelector(b"AVCaptureDevice", REQUEST_ACCESS, REQUEST_ACCESS_BLOCK)
    found: dict[str, Any] = {}
    objc.loadBundle("AVFoundation", found, bundle_path=AV_FOUNDATION, scan_classes=True)
    return found.get("AVCaptureDevice")


def microphone_access_here() -> MicrophoneAccess | None:
    """Read the microphone access in this process, where TCC caches the first answer."""
    try:
        device = capture_device()
        return None if device is None else MicrophoneAccess(int(device.authorizationStatusForMediaType_(AUDIO_MEDIA)))
    except Exception:
        return None


Run = Callable[..., subprocess.CompletedProcess[str]]  # Matches subprocess.run.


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
    """Return the microphone access.

    Any answer but GRANTED in this process may be stale, so it is then read fresh in a new process.
    """
    now = here()
    if now is MicrophoneAccess.GRANTED:
        return now
    again = fresh()
    return now if again is None else again


def microphone_now() -> MicrophoneAccess | None:
    """Read the microphone access fresh first, so a revoke shows. Don't call this on the main thread."""
    fresh = microphone_access_fresh()
    return fresh if fresh is not None else microphone_access_here()


def microphone_granted() -> bool | None:
    """Return whether the microphone is granted, or None if unknown. Don't call this on the main thread."""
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
    """Return True if access is granted already.

    Otherwise ask for access, or open the pane instead if access was denied or the request fails.
    """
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
    """Return the name of the app that macOS holds this process's permissions against."""
    # This is a private libSystem call, so any failure falls back to a general name.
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
