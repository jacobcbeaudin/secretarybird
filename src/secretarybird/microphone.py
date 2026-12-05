"""Record from the microphone, which is open only from the key-down until the release tail ends.

Samples are mono float32 at the device rate.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

import numpy as np
import sounddevice as sd

from secretarybird import audio_devices
from secretarybird.indicator import Indicator, NoticeKind, NullIndicator, State
from secretarybird.logs import log

if TYPE_CHECKING:
    from collections.abc import Callable

NS_PER_S = 1_000_000_000
BLOCK_FRAMES = 256  # Frames per callback, about 5 ms at 48 kHz.
FIRST_FRAME_LIMIT_S = 3.0  # Opening a Bluetooth input takes 1-2 s.
STALL_LIMIT_S = 1.0
CLIP_LEVEL = 0.999
VOICE_FLOOR_DBFS = -50.0  # Level 0 is a quiet room on the built-in microphone.
VOICE_FULL_DBFS = -15.0  # Level 1 is close, loud speech.
REFRESH_RETRY_S = 1.0  # Retry a failed PortAudio restart at most this often.


class MicrophoneError(RuntimeError):
    """Raised when the input stream could not be opened."""


class Phase(StrEnum):
    """List the recording phases. The phase changes only under the lock so that indicator updates stay in order."""

    HELD = "held"  # Keep blocks and update the level meter.
    TAIL = "tail"  # The key is released. Keep blocks but stop updating the level.
    CLOSING = "closing"  # Drop blocks while the stream closes.


@dataclass
class Recording:
    """Hold one capture's blocks and record what went wrong with its stream."""

    device: str
    rate: int
    opened_ns: int
    still_default: Callable[[], bool]
    close_stream: Callable[[], None]
    blocks: list[np.ndarray] = field(default_factory=list)
    first_frame_ns: int | None = None
    last_frame_ns: int | None = None
    overflows: int = 0
    lost: str = ""
    timed_out: bool = False  # No first frame arrived within FIRST_FRAME_LIMIT_S.
    closed: bool = False
    indicator: Indicator = field(default_factory=NullIndicator)
    phase: Phase = Phase.HELD
    voiced_ns: int | None = None  # The start of the last held block above the voice floor.
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def feed(self, block: np.ndarray, t: int, *, overflow: bool) -> None:
        """Take each block. The audio thread calls this."""
        level = voice_level(block)
        with self._lock:
            if self.phase is Phase.CLOSING:
                return
            held = self.phase is Phase.HELD
            if self.first_frame_ns is None:
                self.first_frame_ns = t
                if held:
                    self.indicator.show(State.RECORDING)
            self.last_frame_ns = t
            self.overflows += overflow
            self.blocks.append(block)
            if held:
                if level > 0:
                    self.voiced_ns = t
                self.indicator.level(level)

    def release(self, then: Callable[[], None] | None = None) -> None:
        """Switch to TAIL. If audio arrived, run `then` under the lock so that no later RECORDING can follow it."""
        with self._lock:
            self.phase = Phase.TAIL
            if then is not None and self.first_frame_ns is not None:
                then()

    def stop_taking(self) -> None:
        """Switch to CLOSING so that later blocks are dropped."""
        with self._lock:
            self.phase = Phase.CLOSING

    def problem(self, now: int) -> str:
        """Return why this capture cannot go on, or "" while it is healthy."""
        if self.lost:
            return self.lost
        if self.first_frame_ns is None or self.last_frame_ns is None:
            late = self.timed_out = now - self.opened_ns > FIRST_FRAME_LIMIT_S * NS_PER_S
            return f"the microphone delivered no audio within {FIRST_FRAME_LIMIT_S:g} s" if late else ""
        if now - self.last_frame_ns > STALL_LIMIT_S * NS_PER_S:
            return f"the microphone stopped delivering audio for {STALL_LIMIT_S:g} s (device lost or system asleep)"
        if not self.still_default():
            return "the input device changed during the recording"
        return ""

    def quiet_since(self) -> int | None:
        """Return when the current quiet started, which is the last voice or else the first frame."""
        return self.voiced_ns if self.voiced_ns is not None else self.first_frame_ns

    def close(self) -> None:
        """Close the stream. It is safe to call twice.

        Every path out of a dictation calls it, so no stream stays open.
        """
        if not self.closed:
            self.closed = True
            self.close_stream()

    def samples(self) -> np.ndarray:
        return np.concatenate(self.blocks) if self.blocks else np.zeros(0, dtype=np.float32)


@dataclass
class Microphone:
    """Open the chosen input, or the default.

    PortAudio reads its devices only when it starts, so `refresh` restarts it.
    """

    now: Callable[[], int]
    watch: audio_devices.Watch | None = None
    chosen: Callable[[], str] = lambda: ""
    failed: set[str] = field(default_factory=set)
    _generation: int = 0
    _default: str | None = field(default_factory=lambda: audio_devices.default_input_uid())
    _last: Recording | None = None
    _last_uid: str = ""
    _retry_at: int = 0
    _failing: str = ""

    def refresh(self) -> float | None:
        """Restart PortAudio if its device list is stale. Return the ms it took, or None if it did not restart."""
        if self.watch is not None and self.watch.listening:
            stale, generation, default = self.watch.generation != self._generation, self.watch.generation, None
        else:
            default = audio_devices.default_input_uid()
            stale, generation = default != self._default, self._generation
        started = self.now()
        if not stale or started < self._retry_at:
            return None
        try:
            if sd._initialized:
                sd._terminate()
            sd._initialize()
        except sd.PortAudioError as error:
            self._retry_at = started + round(REFRESH_RETRY_S * NS_PER_S)
            if self._failing != type(error).__name__:
                self._failing = type(error).__name__
                log.warning("microphone.refresh_failed", error_type=self._failing)
            return None
        self._failing = ""
        self._generation = generation
        self._default = default if default is not None else audio_devices.default_input_uid()
        return round((self.now() - started) / 1e6, 1)

    def open(self, indicator: Indicator) -> Recording:
        """Open the chosen input, falling back to the default. Raise MicrophoneError when even the default fails."""
        self._note_silent_last()
        uid = self.chosen()
        device = self._chosen_device(uid)
        if device is not None:
            try:
                return self._open(indicator, device[0], uid)
            except MicrophoneError:
                self._fail(uid, device[1], indicator)
        return self._open(indicator, None, "")

    def _chosen_device(self, uid: str) -> tuple[int, str] | None:
        """Return the chosen device's PortAudio index and name, or None to use the default."""
        if not uid or uid in self.failed or self.watch is None:
            return None
        found = audio_devices.find(self.watch.devices(), uid)
        if found is None:
            return None
        try:
            names = [str(d["name"]) for d in sd.query_devices()]
        except (sd.PortAudioError, ValueError, KeyError, TypeError):
            return None
        index = audio_devices.portaudio_index(found.name, names)
        return None if index is None else (index, found.name)

    def _note_silent_last(self) -> None:
        """Mark the chosen device failed if its last recording never delivered a frame. A short tap does not count."""
        last, self._last = self._last, None
        silent = last is not None and last.first_frame_ns is None and (last.timed_out or bool(last.lost))
        if silent and self._last_uid:
            self.failed.add(self._last_uid)

    def _fail(self, uid: str, name: str, indicator: Indicator) -> None:
        self.failed.add(uid)
        default = audio_devices.find(self.watch.devices(), self._default or "") if self.watch is not None else None
        using = f"Using {default.name}." if default is not None else "Using the system default."
        indicator.notice(f"{name} did not start", using, NoticeKind.INFO)

    def _open(self, indicator: Indicator, device: int | None, uid: str) -> Recording:
        started = self.now()
        try:
            info = sd.query_devices(device, kind="input") if device is not None else sd.query_devices(kind="input")
            rate = round(float(info["default_samplerate"]))
            name = str(info["name"])
        except (sd.PortAudioError, ValueError, KeyError, TypeError) as error:
            # PortAudio's message can name the device, so the reason gives the error's type only.
            raise MicrophoneError(f"no input device ({type(error).__name__})") from error
        opened_on = audio_devices.default_input_uid() if device is None else None

        # A chosen device is used whatever the default is, and losing it shows up as a stall.
        def still_default() -> bool:
            return device is not None or audio_devices.default_input_uid() == opened_on

        recording = Recording(name, rate, started, still_default, lambda: None, indicator=indicator)

        def callback(indata: np.ndarray, frames: int, _time: object, status: sd.CallbackFlags) -> None:
            # The first sample was captured about one block before the callback.
            first = self.now() - frames * NS_PER_S // rate
            recording.feed(indata[:, 0].copy(), first, overflow=bool(status.input_overflow))

        def finished() -> None:
            if not recording.closed:
                recording.lost = "the input stream ended (device lost or in error)"

        try:
            stream = sd.InputStream(
                device=device,
                samplerate=rate,
                channels=1,
                dtype="float32",
                blocksize=BLOCK_FRAMES,
                callback=callback,
                finished_callback=finished,
            )
        except (sd.PortAudioError, ValueError) as error:
            raise MicrophoneError(f"the input stream could not be made ({type(error).__name__})") from error
        recording.close_stream = stream.close
        try:
            stream.start()
        except sd.PortAudioError as error:
            recording.close()
            raise MicrophoneError(f"the input stream did not start ({type(error).__name__})") from error
        self._last, self._last_uid = recording, uid
        return recording


@dataclass(frozen=True)
class Levels:
    peak: float
    rms_dbfs: float | None  # None for digital silence.
    clipped: int


def levels(samples: np.ndarray) -> Levels:
    """Return the linear sample peak, the RMS in dB and the clipped sample count.

    A full-scale square wave reads 0 dB. AES17 would read 3.01 dB higher.
    """
    if not len(samples):
        return Levels(0.0, None, 0)
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    return Levels(
        round(float(np.max(np.abs(samples))), 4),
        round(20 * math.log10(rms), 1) if rms > 0 else None,
        int(np.count_nonzero(np.abs(samples) >= CLIP_LEVEL)),
    )


def voice_level(block: np.ndarray) -> float:
    """Return a block's loudness for the indicator, from 0 at the voice floor to 1 at full."""
    rms = float(np.sqrt(np.mean(np.square(block, dtype=np.float64)))) if len(block) else 0.0
    if rms <= 0:
        return 0.0
    placed = (20 * math.log10(rms) - VOICE_FLOOR_DBFS) / (VOICE_FULL_DBFS - VOICE_FLOOR_DBFS)
    return min(1.0, max(0.0, placed))
