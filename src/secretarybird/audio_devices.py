"""List input devices from Core Audio (read only, through ctypes) and match them to PortAudio's list."""

from __future__ import annotations

import ctypes
import functools
import struct
import threading
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from secretarybird.logs import log

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

SYSTEM_DEFAULT = "System Default"
CORE_AUDIO = "/System/Library/Frameworks/CoreAudio.framework/CoreAudio"
CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
SYSTEM_OBJECT = 1  # kAudioObjectSystemObject
UTF8 = 0x08000100  # kCFStringEncodingUTF8
NAME_BUFFER = 1024
U32 = 4  # sizeof(UInt32)
DEVICES = "dev#"  # kAudioHardwarePropertyDevices
DEFAULT_INPUT = "dIn "  # kAudioHardwarePropertyDefaultInputDevice
NAME = "lnam"  # kAudioObjectPropertyName
UID = "uid "  # kAudioDevicePropertyDeviceUID
TRANSPORT = "tran"  # kAudioDevicePropertyTransportType
STREAM_CONFIGURATION = "slay"  # kAudioDevicePropertyStreamConfiguration
GLOBAL = "glob"  # kAudioObjectPropertyScopeGlobal
INPUT = "inpt"  # kAudioObjectPropertyScopeInput
WATCH_THREAD = "audio devices"
WATCHED = (DEVICES, DEFAULT_INPUT)
# An AudioBufferList holds a UInt32 count, then 16-byte AudioBuffers from byte 8. Each AudioBuffer starts with its
# channel count.
BUFFERS_OFFSET = 8
BUFFER_SIZE = 16


class DeviceKind(StrEnum):
    """Describe a device in logs without giving its name."""

    BUILT_IN = "built_in"
    BLUETOOTH = "bluetooth"
    USB = "usb"
    OTHER = "other"


TRANSPORT_KINDS = {
    "bltn": DeviceKind.BUILT_IN,
    "blue": DeviceKind.BLUETOOTH,
    "blea": DeviceKind.BLUETOOTH,
    "usb ": DeviceKind.USB,
}  # kAudioDeviceTransportType*


def four(code: str) -> int:
    return struct.unpack(">I", code.encode())[0]


def code_of(value: int) -> str:
    return struct.pack(">I", value).decode(errors="replace")


@dataclass(frozen=True)
class Device:
    uid: str
    name: str
    transport: str  # A four-character code such as "bltn" or "blue".
    input_channels: int

    @property
    def kind(self) -> DeviceKind:
        return TRANSPORT_KINDS.get(self.transport, DeviceKind.OTHER)


class Source(Protocol):
    """Answer the questions that a device read asks Core Audio."""

    def device_ids(self) -> list[int]: ...
    def string(self, device: int, selector: str) -> str | None: ...
    def u32(self, device: int, selector: str) -> int | None: ...
    def input_channels(self, device: int) -> int: ...


class _Address(ctypes.Structure):
    _fields_ = (("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32))


# AudioObjectPropertyListenerProc
LISTENER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.c_void_p)


def _address(selector: str, scope: str = GLOBAL) -> _Address:
    return _Address(four(selector), four(scope), 0)


class CoreAudio:
    """Call Core Audio through ctypes. Each call returns None or an empty value when Core Audio returns an error."""

    def __init__(self) -> None:
        audio, cf = _libraries()
        self._get, self._size = audio.AudioObjectGetPropertyData, audio.AudioObjectGetPropertyDataSize
        self._cstring, self._release = cf.CFStringGetCString, cf.CFRelease

    def device_ids(self) -> list[int]:
        where, size = _address(DEVICES), ctypes.c_uint32(0)
        if self._size(SYSTEM_OBJECT, ctypes.byref(where), 0, None, ctypes.byref(size)) or not size.value:
            return []
        ids = (ctypes.c_uint32 * (size.value // U32))()
        if self._get(SYSTEM_OBJECT, ctypes.byref(where), 0, None, ctypes.byref(size), ids):
            return []
        return list(ids)

    def string(self, device: int, selector: str) -> str | None:
        ref, where = ctypes.c_void_p(), _address(selector)
        size = ctypes.c_uint32(ctypes.sizeof(ref))
        if self._get(device, ctypes.byref(where), 0, None, ctypes.byref(size), ctypes.byref(ref)) or ref.value is None:
            return None
        try:
            buffer = ctypes.create_string_buffer(NAME_BUFFER)
            ok = self._cstring(ref, buffer, NAME_BUFFER, UTF8)
        finally:
            self._release(ref)
        return bytes(buffer.value).decode() if ok else None

    def u32(self, device: int, selector: str) -> int | None:
        value, size, where = ctypes.c_uint32(0), ctypes.c_uint32(U32), _address(selector)
        status = self._get(device, ctypes.byref(where), 0, None, ctypes.byref(size), ctypes.byref(value))
        return None if status else value.value

    def input_channels(self, device: int) -> int:
        where, size = _address(STREAM_CONFIGURATION, INPUT), ctypes.c_uint32(0)
        if self._size(device, ctypes.byref(where), 0, None, ctypes.byref(size)) or size.value == 0:
            return 0
        buffer = ctypes.create_string_buffer(size.value)
        if self._get(device, ctypes.byref(where), 0, None, ctypes.byref(size), buffer):
            return 0
        count = struct.unpack_from("I", buffer, 0)[0]
        return sum(struct.unpack_from("I", buffer, BUFFERS_OFFSET + BUFFER_SIZE * i)[0] for i in range(count))


@functools.cache
def _libraries() -> tuple[ctypes.CDLL, ctypes.CDLL]:
    audio, cf = ctypes.CDLL(CORE_AUDIO), ctypes.CDLL(CORE_FOUNDATION)
    for name in ("AudioObjectAddPropertyListener", "AudioObjectRemovePropertyListener"):
        function = getattr(audio, name)
        function.argtypes = (ctypes.c_uint32, ctypes.POINTER(_Address), LISTENER, ctypes.c_void_p)
        function.restype = ctypes.c_int32
    pointer, u32p = ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
    audio.AudioObjectGetPropertyData.argtypes = (
        ctypes.c_uint32,
        ctypes.POINTER(_Address),
        ctypes.c_uint32,
        pointer,
        u32p,
        pointer,
    )
    audio.AudioObjectGetPropertyData.restype = ctypes.c_int32
    audio.AudioObjectGetPropertyDataSize.argtypes = (
        ctypes.c_uint32,
        ctypes.POINTER(_Address),
        ctypes.c_uint32,
        pointer,
        u32p,
    )
    audio.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
    cf.CFStringGetCString.argtypes = (pointer, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32)
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFRelease.argtypes = (pointer,)
    return audio, cf


def input_devices(source: Source | None = None) -> list[Device]:
    """Return every readable device that has input channels, in Core Audio's order."""
    core = source or CoreAudio()
    devices = []
    for device in core.device_ids():
        channels = core.input_channels(device)
        uid, name = core.string(device, UID), core.string(device, NAME)
        if channels <= 0 or uid is None or not uid or name is None:
            continue
        transport = core.u32(device, TRANSPORT)
        code = code_of(transport) if transport is not None and transport != 0 else ""
        devices.append(Device(uid, name, code, channels))
    return devices


def default_input_uid(source: Source | None = None) -> str | None:
    core = source or CoreAudio()
    device = core.u32(SYSTEM_OBJECT, DEFAULT_INPUT)
    return core.string(device, UID) if device is not None and device != 0 else None


def portaudio_index(name: str, portaudio_names: Sequence[str]) -> int | None:
    # Match exactly, because names can contain a curly apostrophe.
    return next((index for index, candidate in enumerate(portaudio_names) if candidate == name), None)


def find(devices: Sequence[Device], uid: str) -> Device | None:
    """Return the device with this UID, or None when it is absent or the UID is "" (the system default)."""
    return next((d for d in devices if uid and d.uid == uid), None)


class Listener(Protocol):
    """Call `changed`, from any thread, when a watched property changes."""

    def start(self, changed: Callable[[], None]) -> bool: ...
    def stop(self) -> None: ...


class CoreAudioListener:
    def __init__(self) -> None:
        self._proc: object = None  # Keep a reference, because Core Audio holds a raw pointer to it.
        self._started: list[_Address] = []

    def start(self, changed: Callable[[], None]) -> bool:
        audio, _ = _libraries()

        def proc(_object: int, _count: int, _addresses: object, _data: object) -> int:
            changed()
            return 0

        self._proc = LISTENER(proc)
        for selector in WATCHED:
            where = _address(selector)
            if audio.AudioObjectAddPropertyListener(SYSTEM_OBJECT, ctypes.byref(where), self._proc, None):
                self.stop()
                return False
            self._started.append(where)
        return True

    def stop(self) -> None:
        audio, _ = _libraries()
        for where in self._started:
            audio.AudioObjectRemovePropertyListener(SYSTEM_OBJECT, ctypes.byref(where), self._proc, None)
        self._started = []


class Watch:
    """Keep the input devices and the default input, and re-read them on a worker thread after each change.

    A read takes about 27 ms.
    """

    def __init__(
        self, source: Callable[[], Source] = CoreAudio, listener: Callable[[], Listener] = CoreAudioListener
    ) -> None:
        self._source, self._make_listener = source, listener
        self._listener: Listener | None = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stopped = threading.Event()
        self._devices: list[Device] = []
        self._default: str | None = None
        self.generation = 0
        self.listening = False
        self.reads = 0  # The number of finished reads, for tests.

    def start(self) -> None:
        listener = self._make_listener()
        self.listening = listener.start(self.changed)
        self._listener = listener if self.listening else None
        self._wake.set()
        threading.Thread(target=self._work, name=WATCH_THREAD, daemon=True).start()

    def changed(self) -> None:
        with self._lock:
            self.generation += 1
        self._wake.set()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None
        self._stopped.set()
        self._wake.set()

    def devices(self) -> list[Device]:
        with self._lock:
            return list(self._devices)

    def default_uid(self) -> str | None:
        with self._lock:
            return self._default

    def _work(self) -> None:
        while self._wake.wait() and not self._stopped.is_set():
            self._wake.clear()
            try:
                source = self._source()
                found, default = input_devices(source), default_input_uid(source)
            except Exception as error:  # Keep the last list when a read fails.
                log.warning("microphone.list_failed", error_type=type(error).__name__)
                found, default = self.devices(), self.default_uid()
            with self._lock:
                self._devices, self._default = found, default
                self.reads += 1
