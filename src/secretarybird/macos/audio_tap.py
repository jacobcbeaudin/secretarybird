"""Measure the sound that other processes send to the output, through a Core Audio process tap (macOS 14.2+).

A tap hands over the samples a process plays, before the output's volume, so it hears what a paused player does not
play even when the player keeps its output stream open. It needs the System Audio Recording grant.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import math
import struct
import time
from typing import TYPE_CHECKING

import Foundation
import numpy as np
import objc

from secretarybird.audio_devices import CORE_AUDIO

if TYPE_CHECKING:
    from collections.abc import Callable

CHUNK_S = 0.02  # Each peak covers this much sound.
TAP_DESCRIPTION = "CATapDescription"
WARM_S = 0.03  # The first buffers of a new aggregate device are zeros, so they are not counted as silence.
FIRST_BUFFER_LIMIT_S = 0.1
AGGREGATE_NAME = "Secretarybird tap"
AGGREGATE_UID = "com.secretarybird.tap"
BUFFER_LIST_HEADER = 8  # AudioBufferList: a count, then padding up to the first AudioBuffer.
BUFFER = struct.Struct("IIQ")  # AudioBuffer: channels, byte size, data pointer.

_Callback = ctypes.CFUNCTYPE(
    ctypes.c_int32, *([ctypes.c_uint32] + [ctypes.c_void_p] * 6)
)  # AudioDeviceIOProc: device, now, input, input time, output, output time, client data.


@functools.cache
def _library() -> ctypes.CDLL:
    audio = ctypes.CDLL(CORE_AUDIO)
    pointer, u32, u32p = ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)
    for name, args in (
        ("AudioHardwareCreateProcessTap", (pointer, u32p)),
        ("AudioHardwareDestroyProcessTap", (u32,)),
        ("AudioHardwareCreateAggregateDevice", (pointer, u32p)),
        ("AudioHardwareDestroyAggregateDevice", (u32,)),
        ("AudioDeviceCreateIOProcID", (u32, _Callback, pointer, ctypes.POINTER(pointer))),
        ("AudioDeviceDestroyIOProcID", (u32, pointer)),
        ("AudioDeviceStart", (u32, pointer)),
        ("AudioDeviceStop", (u32, pointer)),
    ):
        function = getattr(audio, name)
        function.argtypes, function.restype = args, ctypes.c_int32
    return audio


def available() -> bool:
    """Return whether this macOS has process taps."""
    try:
        objc.lookUpClass(TAP_DESCRIPTION)
        return hasattr(_library(), "AudioHardwareCreateProcessTap")
    except (objc.nosuchclass_error, AttributeError, OSError):
        return False


def _check(status: int, what: str) -> None:
    if status:
        raise OSError(f"Core Audio refused to {what} ({status})")


def warm_wait(first: float | None, now: float) -> float:
    """Return how long to wait before the buffers can be believed: until WARM_S after the first one."""
    return 0.0 if first is None else max(0.0, first + WARM_S - now)


def chunks(samples: list[tuple[float, float]], began: float, seconds: float) -> list[float]:
    """Return the loudest sample of each CHUNK_S from `began`, over the buffers that came at or after it."""
    found = [0.0] * max(1, math.ceil(seconds / CHUNK_S))
    for when, loudest in samples:
        if when >= began:
            index = min(len(found) - 1, int((when - began) / CHUNK_S))
            found[index] = max(found[index], loudest)
    return found


class Tap:
    """Listen to the sound that processes other than `excluded` play, from `__enter__` to `__exit__`.

    Making a tap takes about 70 ms, so one tap serves every `listen` of a pause. The tap, the aggregate device and the
    IO proc are torn down on every path, an error included.
    """

    def __init__(self, output_uid: str, excluded: list[int]) -> None:
        self._audio = _library()
        self._uid, self._excluded = output_uid, excluded
        self._samples: list[tuple[float, float]] = []  # The time and the loudest sample of each buffer.
        self._first: float | None = None  # When the first buffer came.
        self._callback = _Callback(self._on_audio)
        self._tap, self._aggregate = ctypes.c_uint32(0), ctypes.c_uint32(0)
        self._proc = ctypes.c_void_p()
        self._started = False

    def _on_audio(self, _device: int, _now: int, data: int, *_rest: int) -> int:
        try:
            now, loudest = time.monotonic(), 0.0
            if self._first is None:
                self._first = now
            for number in range(ctypes.c_uint32.from_address(data).value):
                _channels, size, address = BUFFER.unpack_from(
                    (ctypes.c_char * BUFFER.size).from_address(data + BUFFER_LIST_HEADER + BUFFER.size * number)
                )
                if size and address:
                    samples = np.ctypeslib.as_array((ctypes.c_float * (size // 4)).from_address(address))
                    loudest = max(loudest, float(np.abs(samples).max()))
            self._samples.append((now, loudest))
        except Exception:
            return 0  # Raising into Core Audio's thread would end the process.
        return 0

    def __enter__(self) -> Tap:
        try:
            self._make()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _make(self) -> None:
        audio = self._audio
        description = (
            objc.lookUpClass(TAP_DESCRIPTION)
            .alloc()
            .initStereoGlobalTapButExcludeProcesses_(
                [Foundation.NSNumber.numberWithUnsignedInt_(obj) for obj in self._excluded]
            )
        )
        description.setPrivate_(True)
        _check(
            audio.AudioHardwareCreateProcessTap(objc.pyobjc_id(description), ctypes.byref(self._tap)), "create a tap"
        )
        tap_uid = str(description.UUID().UUIDString())
        spec = {
            "master": self._uid,
            "subdevices": [{"uid": self._uid}],
            "name": AGGREGATE_NAME,
            "uid": f"{AGGREGATE_UID}.{tap_uid}",
            "private": 1,
            "taps": [{"uid": tap_uid, "drift": 1}],
        }
        _check(
            audio.AudioHardwareCreateAggregateDevice(
                objc.pyobjc_id(Foundation.NSDictionary.dictionaryWithDictionary_(spec)), ctypes.byref(self._aggregate)
            ),
            "create an aggregate device",
        )
        _check(
            audio.AudioDeviceCreateIOProcID(self._aggregate.value, self._callback, None, ctypes.byref(self._proc)),
            "create an IO proc",
        )
        self._started = True
        _check(audio.AudioDeviceStart(self._aggregate.value, self._proc), "start the tap")
        deadline = time.monotonic() + FIRST_BUFFER_LIMIT_S
        while self._first is None and time.monotonic() < deadline:
            time.sleep(0.002)
        if self._first is None:
            raise OSError("the tap delivered no sound")

    def listen(self, seconds: float) -> list[float]:
        """Return the loudest sample of each CHUNK_S of the next `seconds` of sound, once the tap has warmed up."""
        wait = warm_wait(self._first, time.monotonic())
        time.sleep(wait)
        began = time.monotonic()
        time.sleep(seconds)
        found = chunks(list(self._samples), began, seconds)
        self._samples.clear()
        return found

    def __exit__(self, *_exc: object) -> None:
        """Undo whatever was made, each step on its own, so that a refused one does not leave the rest behind."""
        audio, aggregate, proc = self._audio, self._aggregate.value, self._proc
        steps: list[Callable[[], object]] = []
        if aggregate and self._started:
            steps.append(lambda: audio.AudioDeviceStop(aggregate, proc))
        if aggregate and proc.value is not None:
            steps.append(lambda: audio.AudioDeviceDestroyIOProcID(aggregate, proc))
        if aggregate:
            steps.append(lambda: audio.AudioHardwareDestroyAggregateDevice(aggregate))
        if self._tap.value:
            steps.append(lambda: audio.AudioHardwareDestroyProcessTap(self._tap.value))
        self._started = False
        for step in steps:
            with contextlib.suppress(Exception):
                step()
