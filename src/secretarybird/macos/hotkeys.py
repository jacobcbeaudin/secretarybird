"""Register global hot keys through Carbon. A key is system-wide, so only the app or a test registers one."""

from __future__ import annotations

import ctypes
import functools
import struct
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from secretarybird import keys, logs
from secretarybird.logs import log
from secretarybird.requests import Request, RequestKind, Via

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from secretarybird.keys import Chord
    from secretarybird.paste import App

CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"
NO_ERR = 0
CONTROL_KEY = 0x1000  # controlKey
OPTION_KEY = 0x0800  # optionKey
SHIFT_KEY = 0x0200  # shiftKey
COMMAND_KEY = 0x0100  # cmdKey
CARBON_MODIFIERS = {"control": CONTROL_KEY, "option": OPTION_KEY, "shift": SHIFT_KEY, "command": COMMAND_KEY}
KEYBOARD_CLASS = "keyb"  # kEventClassKeyboard
HOT_KEY_PRESSED = 5  # kEventHotKeyPressed
HOT_KEY_RELEASED = 6  # kEventHotKeyReleased
DIRECT_OBJECT = "----"  # kEventParamDirectObject
HOT_KEY_ID_TYPE = "hkid"  # typeEventHotKeyID
SIGNATURE = "SBhk"
INSTALL_FAILED = "handler"  # Key name to log when the handler fails to install.
# Carbon repeats Pressed while a key is held. A Pressed this long after the last one for a held id counts as a
# new press, so a lost Released cannot leave a key stuck. The gap is longer than the slowest "Delay until repeat"
# setting (about 2 s).
REPEAT_GAP_S = 2.5


def four(code: str) -> int:
    return struct.unpack(">I", code.encode())[0]


@dataclass(frozen=True)
class HotKey:
    name: str
    key_code: int
    modifiers: int
    kind: RequestKind


def hot_key(chord: Chord, kind: RequestKind) -> HotKey:
    return HotKey(chord.name, chord.key_code, sum(CARBON_MODIFIERS[m] for m in chord.modifiers), kind)


PASTE_LAST = hot_key(keys.PASTE_LAST, RequestKind.PASTE)
COPY_LAST = hot_key(keys.COPY_LAST, RequestKind.COPY)
HOT_KEYS = (PASTE_LAST, COPY_LAST)  # Listed in menu order. Each key's id is its index plus one.


class _EventTypeSpec(ctypes.Structure):
    _fields_ = (("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32))


class _HotKeyID(ctypes.Structure):
    _fields_ = (("signature", ctypes.c_uint32), ("id", ctypes.c_uint32))


# EventHandlerProcPtr
HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


@functools.cache
def carbon_library() -> ctypes.CDLL:
    lib = ctypes.CDLL(CARBON)
    pointer = ctypes.c_void_p
    lib.GetApplicationEventTarget.restype = pointer
    lib.GetMainEventQueue.restype = pointer
    lib.IsSecureEventInputEnabled.restype = ctypes.c_bool
    lib.GetEventKind.argtypes = (pointer,)
    lib.GetEventKind.restype = ctypes.c_uint32
    lib.InstallEventHandler.argtypes = (
        pointer,
        HANDLER,
        ctypes.c_uint32,
        ctypes.POINTER(_EventTypeSpec),
        pointer,
        ctypes.POINTER(pointer),
    )
    lib.InstallEventHandler.restype = ctypes.c_int32
    lib.RemoveEventHandler.argtypes = (pointer,)
    lib.RemoveEventHandler.restype = ctypes.c_int32
    lib.RegisterEventHotKey.argtypes = (
        ctypes.c_uint32,
        ctypes.c_uint32,
        _HotKeyID,
        pointer,
        ctypes.c_uint32,
        ctypes.POINTER(pointer),
    )
    lib.RegisterEventHotKey.restype = ctypes.c_int32
    lib.UnregisterEventHotKey.argtypes = (pointer,)
    lib.UnregisterEventHotKey.restype = ctypes.c_int32
    lib.GetEventParameter.argtypes = (
        pointer,
        ctypes.c_uint32,
        ctypes.c_uint32,
        pointer,
        ctypes.c_size_t,
        pointer,
        pointer,
    )
    lib.GetEventParameter.restype = ctypes.c_int32
    return lib


def secure_input_on() -> bool:
    """Return whether secure input is on. Under secure input an event tap still hears modifiers, but not typed keys."""
    return bool(carbon_library().IsSecureEventInputEnabled())


class Carbon(Protocol):
    def install(self, hot_key: Callable[[int, bool], None]) -> tuple[int, object]:
        """Install the event handler and return (status, handler ref).

        `hot_key` gets each key id, and True when pressed or False when released.
        """
        ...

    def register(self, key: HotKey, ident: int) -> tuple[int, object]:
        """Register `key` under `ident` and return (status, key ref)."""
        ...

    def unregister(self, ref: object) -> None: ...
    def remove(self, ref: object) -> None: ...


class CarbonEvents:
    """Call Carbon's hot-key functions. Use it only on the main thread."""

    def __init__(self) -> None:
        self._lib = carbon_library()
        self._handler: object = None  # Keep a reference, because Carbon holds a raw pointer to it.

    def install(self, hot_key: Callable[[int, bool], None]) -> tuple[int, object]:
        lib = self._lib

        def handle(_call: int | None, event: int | None, _data: int | None) -> int:
            hot = _HotKeyID()
            status = lib.GetEventParameter(
                event,
                four(DIRECT_OBJECT),
                four(HOT_KEY_ID_TYPE),
                None,
                ctypes.sizeof(hot),
                None,
                ctypes.byref(hot),
            )
            if status == NO_ERR and hot.signature == four(SIGNATURE):
                hot_key(int(hot.id), lib.GetEventKind(event) == HOT_KEY_PRESSED)
            return NO_ERR  # Always return NO_ERR, and never raise into Carbon.

        self._handler = HANDLER(handle)
        keyboard = four(KEYBOARD_CLASS)
        spec = (_EventTypeSpec * 2)(
            _EventTypeSpec(keyboard, HOT_KEY_PRESSED), _EventTypeSpec(keyboard, HOT_KEY_RELEASED)
        )
        ref = ctypes.c_void_p()
        status = lib.InstallEventHandler(
            lib.GetApplicationEventTarget(), self._handler, len(spec), spec, None, ctypes.byref(ref)
        )
        return int(status), ref

    def register(self, key: HotKey, ident: int) -> tuple[int, object]:
        lib, ref = self._lib, ctypes.c_void_p()
        status = lib.RegisterEventHotKey(
            key.key_code,
            key.modifiers,
            _HotKeyID(four(SIGNATURE), ident),
            lib.GetApplicationEventTarget(),
            0,
            ctypes.byref(ref),
        )
        return int(status), ref

    def unregister(self, ref: object) -> None:
        self._lib.UnregisterEventHotKey(ref)

    def remove(self, ref: object) -> None:
        self._lib.RemoveEventHandler(ref)
        self._handler = None


class HotKeys:
    """Post one hot-key request for each press, however long it is held.

    Keys that fail to register are named in `unavailable`.
    """

    def __init__(
        self,
        post: Callable[[Request], None],
        *,
        frontmost: Callable[[], App | None],
        now: Callable[[], float] = time.monotonic,
        carbon: Carbon | None = None,
        keys: Sequence[HotKey] = HOT_KEYS,
    ) -> None:
        self._post, self._frontmost, self._now = post, frontmost, now
        self._carbon = carbon
        self._keys = tuple(keys)
        self._handler: object = None
        self._registered: list[object] = []
        self._unavailable: set[str] = set()
        self._held: dict[int, float] = {}  # Maps each id to the time of its last Pressed.

    @property
    def unavailable(self) -> frozenset[str]:
        return frozenset(self._unavailable)

    def start(self) -> None:
        carbon = self._carbon = self._carbon or CarbonEvents()
        status, self._handler = carbon.install(self._hot_key)
        if status != NO_ERR:
            self._handler = None
            self._unavailable = {key.name for key in self._keys}
            log.warning("ui.hotkey_unavailable", shortcut=INSTALL_FAILED, status=status)
            return
        for ident, key in enumerate(self._keys, start=1):
            status, ref = carbon.register(key, ident)
            if status == NO_ERR:
                self._registered.append(ref)
            else:
                self._unavailable.add(key.name)
                log.warning("ui.hotkey_unavailable", shortcut=key.name, status=status)

    def stop(self) -> None:
        """Unregister the keys and remove the handler. It is safe to call twice."""
        if self._carbon is None:
            return
        for ref in self._registered:
            self._carbon.unregister(ref)
        self._registered = []
        if self._handler is not None:
            self._carbon.remove(self._handler)
            self._handler = None

    def _hot_key(self, ident: int, pressed: bool) -> None:
        logs.guarded("hotkeys.pressed", lambda: self._request(ident) if pressed else self._held.pop(ident, None))

    def _request(self, ident: int) -> None:
        if not 1 <= ident <= len(self._keys):
            return
        at, last = self._now(), self._held.get(ident)
        self._held[ident] = at
        if last is not None and at - last <= REPEAT_GAP_S:
            return  # Ignore a repeat of a held key.
        key = self._keys[ident - 1]
        self._post(Request(key.kind, self._frontmost(), at, Via.HOTKEY))
