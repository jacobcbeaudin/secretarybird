"""Play sound cues when recording starts, when it stops, and when a result was not pasted. Cues are off by default."""

from __future__ import annotations

import ctypes
import functools
import threading
import time
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from secretarybird import ASSETS, audio_devices
from secretarybird.indicator import Indicator, NoticeKind, State
from secretarybird.logs import log

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

STOP_CUE_MARGIN_S = 0.05  # Play the stop cue after the release tail, so it is never recorded.
DROPPED_NOTICE_S = 10.0  # Play at most one dropped-press cue in this many seconds.
CUES = ASSETS / "cues"  # scripts/make_cues.py makes these files.
PROBLEM_STATES = frozenset({State.COPIED, State.TROUBLE})
NOTHING_HEARD = NoticeKind.NOTHING_HEARD
DROPPED = NoticeKind.DROPPED


class Cue(StrEnum):
    """List the sound cues. Each value is the cue's file name without `.caf`."""

    START = "start"
    STOP = "stop"
    PROBLEM = "problem"


WARM = "warm"  # A silent cue, played once at launch.


class Player(Protocol):
    def play(self, cue: Cue) -> None: ...


class Cues:
    """Wrap an `Indicator` and play the cue that each change calls for. All state lives on the main thread."""

    def __init__(
        self,
        inner: Indicator,
        player: Player,
        *,
        enabled: Callable[[], bool],
        release_tail_s: float,
        on_main: Callable[[Callable[[], None]], None],
        after: Callable[[float, Callable[[], None]], object],
        speakers: Callable[[], bool | None],
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner = inner
        self._player = player
        self._enabled = enabled
        self._stop_delay_s = release_tail_s + STOP_CUE_MARGIN_S
        self._on_main = on_main
        self._after = after
        self._speakers = speakers
        self._now = now
        self._off = threading.Event()
        self._failing = threading.Lock()
        self._armed = True  # The next RECORDING starts a new dictation.
        self._problem_shown = False
        self._dropped_at: float | None = None

    @property
    def off(self) -> bool:
        return self._off.is_set()

    def show(self, state: State) -> None:
        self._inner.show(state)
        self._later(lambda: self._shown(state))

    def level(self, value: float) -> None:
        self._inner.level(value)

    def microphone(self, name: str) -> None:
        self._inner.microphone(name)

    def notice(self, title: str, detail: str, kind: NoticeKind = NoticeKind.TROUBLE) -> None:
        self._inner.notice(title, detail, kind)
        if kind in {DROPPED, NOTHING_HEARD}:
            self._later(lambda: self._noticed(kind))

    def _later(self, work: Callable[[], None]) -> None:
        if self._off.is_set() or not self._enabled():
            return
        self._guard(lambda: self._on_main(lambda: self._guard(work)))

    def _shown(self, state: State) -> None:
        self._problem_shown = state in PROBLEM_STATES
        if state is State.RECORDING:
            # The mic would record a cue played from the built-in speakers, and an unknown device counts as speakers.
            if self._armed and self._speakers() is False:
                self._play(Cue.START)
            self._armed = False
            return
        self._armed = True
        if state is State.TRANSCRIBING:
            self._after(self._stop_delay_s, lambda: self._guard(lambda: self._play(Cue.STOP)))
        elif state in PROBLEM_STATES:
            self._play(Cue.PROBLEM)

    def _noticed(self, kind: NoticeKind) -> None:
        if kind == NOTHING_HEARD:
            if not self._problem_shown:
                self._play(Cue.PROBLEM)
            self._problem_shown = True
            return
        now = self._now()
        if self._dropped_at is None or now - self._dropped_at >= DROPPED_NOTICE_S:
            self._dropped_at = now
            self._play(Cue.PROBLEM)

    def _play(self, cue: Cue) -> None:
        if not self._off.is_set() and self._enabled():
            self._player.play(cue)

    def _guard(self, work: Callable[[], None]) -> None:
        if self._off.is_set():
            return
        try:
            work()
        except Exception as error:  # A failing cue turns cues off and does nothing else.
            with self._failing:  # Cues can fail on the audio and main threads at once.
                first = not self._off.is_set()
                self._off.set()
            if first:
                log.warning("sounds.failed", error_type=type(error).__name__)


class SoundError(Exception):
    """Raised when a cue could not be loaded."""


IS_UI_SOUND = audio_devices.four("isui")  # kAudioServicesPropertyIsUISound
SYSTEM_OUTPUT = "sOut"  # kAudioHardwarePropertyDefaultSystemOutputDevice
BUILT_IN = audio_devices.four("bltn")  # kAudioDeviceTransportTypeBuiltIn
UNKNOWN_OBJECT = 0  # kAudioObjectUnknown


@functools.cache
def _toolbox() -> ctypes.CDLL:
    toolbox = ctypes.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")
    toolbox.AudioServicesCreateSystemSoundID.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))
    toolbox.AudioServicesPlaySystemSound.argtypes = (ctypes.c_uint32,)
    toolbox.AudioServicesDisposeSystemSoundID.argtypes = (ctypes.c_uint32,)
    for name in ("AudioServicesSetProperty", "AudioServicesGetProperty"):
        getattr(toolbox, name).restype = ctypes.c_int32
    return toolbox


@functools.cache
def _core_foundation() -> ctypes.CDLL:
    core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    core.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
    core.CFURLCreateFromFileSystemRepresentation.argtypes = (
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_long,
        ctypes.c_bool,
    )
    core.CFRelease.argtypes = (ctypes.c_void_p,)
    return core


def effects_on_speakers() -> bool | None:
    """Return whether the sound-effects device is the built-in speakers, or None when that is unknown."""
    audio = audio_devices.CoreAudio()
    device = audio.u32(audio_devices.SYSTEM_OBJECT, SYSTEM_OUTPUT)
    transport = None if device in {None, UNKNOWN_OBJECT} else audio.u32(device, audio_devices.TRANSPORT)
    return None if transport is None else transport == BUILT_IN


class SystemSounds:
    """Play cues as system sounds, so the system sound-effects switch and volume apply to them."""

    def __init__(self, folder: Path = CUES) -> None:
        self._folder = folder
        self._ids: dict[str, int] = {}

    def load(self) -> None:
        for name in (*Cue, WARM):
            self._ids[name] = self._create(self._folder / f"{name}.caf")

    def warm(self) -> None:
        """Pay the first-use cost, about 24 ms for Core Audio, before the first real cue."""
        _toolbox().AudioServicesPlaySystemSound(self._ids[WARM])
        effects_on_speakers()

    def play(self, cue: Cue) -> None:
        _toolbox().AudioServicesPlaySystemSound(self._ids[cue])

    def close(self) -> None:
        for sound in self._ids.values():
            _toolbox().AudioServicesDisposeSystemSoundID(sound)
        self._ids.clear()

    @staticmethod
    def _create(path: Path) -> int:
        if not path.is_file():
            raise SoundError(f"no cue file {path.name}")
        toolbox, raw = _toolbox(), str(path).encode()
        url = _core_foundation().CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), False)
        sound = ctypes.c_uint32(0)
        try:
            status = toolbox.AudioServicesCreateSystemSoundID(url, ctypes.byref(sound))
        finally:
            _core_foundation().CFRelease(url)
        if status != 0:
            raise SoundError(f"{path.name}: AudioServicesCreateSystemSoundID status {status}")
        spec, one = ctypes.c_uint32(sound.value), ctypes.c_uint32(1)
        toolbox.AudioServicesSetProperty(
            IS_UI_SOUND, audio_devices.U32, ctypes.byref(spec), audio_devices.U32, ctypes.byref(one)
        )
        value, size = ctypes.c_uint32(0), ctypes.c_uint32(audio_devices.U32)
        status = toolbox.AudioServicesGetProperty(
            IS_UI_SOUND, audio_devices.U32, ctypes.byref(spec), ctypes.byref(size), ctypes.byref(value)
        )
        if status != 0 or value.value != 1:  # Never keep a sound that ignores the sound-effects switch.
            toolbox.AudioServicesDisposeSystemSoundID(sound.value)
            raise SoundError(f"{path.name}: isui is {value.value} (status {status}), not 1")
        return sound.value
