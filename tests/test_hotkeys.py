"""Test the hot keys with a stand-in Carbon and with the real one.

The real-Carbon tests register only an unused chord and post nothing to the system.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import AppKit
import pytest

from secretarybird import keys, logs
from secretarybird.macos import hotkeys, runloop
from secretarybird.macos.hotkeys import COPY_LAST, HOT_KEYS, PASTE_LAST, HotKey, HotKeys
from secretarybird.paste import App
from secretarybird.requests import Request, RequestKind, Via
from tests import support

if TYPE_CHECKING:
    from collections.abc import Callable

_files = support.only_tmp_files
EXISTS = -9878  # eventHotKeyExistsErr
NOTES = App("Notes", "com.apple.Notes")
# kVK_F19 with shiftKey and cmdKey as well as controlKey and optionKey. Nothing on this Mac uses that chord.
UNUSED = HotKey("test_only", 0x50, sum(hotkeys.CARBON_MODIFIERS.values()), RequestKind.PASTE)


@dataclass
class StandInCarbon:
    """Record the calls. `statuses` gives a registration's status by key name."""

    install_status: int = 0
    statuses: dict[str, int] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    hot_key: Callable[[int, bool], None] | None = None

    def install(self, hot_key: Callable[[int, bool], None]) -> tuple[int, object]:
        self.hot_key = hot_key
        self.calls.append("install")
        return self.install_status, "handler"

    def register(self, key: HotKey, ident: int) -> tuple[int, object]:
        self.calls.append(f"register {key.name} {ident}")
        return self.statuses.get(key.name, 0), f"ref {key.name}"

    def unregister(self, ref: object) -> None:
        self.calls.append(f"unregister {ref}")

    def remove(self, ref: object) -> None:
        self.calls.append(f"remove {ref}")

    def pressed(self, ident: int) -> None:
        assert self.hot_key is not None
        self.hot_key(ident, True)

    def released(self, ident: int) -> None:
        assert self.hot_key is not None
        self.hot_key(ident, False)


def stand_in(carbon: StandInCarbon, posted: list[Request]) -> HotKeys:
    return HotKeys(posted.append, frontmost=lambda: NOTES, now=lambda: 12.5, carbon=carbon)


def test_the_two_keys_are_ctrl_opt_v_and_ctrl_opt_x() -> None:
    assert HOT_KEYS == (PASTE_LAST, COPY_LAST)
    assert (PASTE_LAST.key_code, PASTE_LAST.kind) == (0x09, RequestKind.PASTE)  # kVK_ANSI_V
    assert (COPY_LAST.key_code, COPY_LAST.kind) == (0x07, RequestKind.COPY)  # kVK_ANSI_X
    assert PASTE_LAST.modifiers == COPY_LAST.modifiers == hotkeys.CONTROL_KEY | hotkeys.OPTION_KEY
    registered = [(k.name, k.key_code) for k in HOT_KEYS]
    assert registered == [(c.name, c.key_code) for c in keys.CHORDS]  # The key table is the single definition.


def test_a_press_posts_a_hot_key_request_with_the_front_app_and_the_time() -> None:
    carbon, posted, log = StandInCarbon(), [], support.Logged()
    keys = stand_in(carbon, posted)
    keys.start()
    assert carbon.calls == ["install", "register paste_last 1", "register copy_last 2"]
    carbon.pressed(1)
    carbon.pressed(2)
    carbon.pressed(7)  # An id that is not ours is ignored.
    assert posted == [
        Request(RequestKind.PASTE, NOTES, 12.5, Via.HOTKEY, None),
        Request(RequestKind.COPY, NOTES, 12.5, Via.HOTKEY, None),
    ]
    assert keys.unavailable == frozenset()
    assert log.lines == []


@dataclass
class Clock:
    at: float = 100.0

    def __call__(self) -> float:
        return self.at


def clocked() -> tuple[StandInCarbon, list[Request], Clock]:
    carbon, clock = StandInCarbon(), Clock()
    posted: list[Request] = []
    HotKeys(posted.append, frontmost=lambda: NOTES, now=clock, carbon=carbon).start()
    return carbon, posted, clock


def test_a_held_key_is_one_request_however_long_its_repeats_last() -> None:
    carbon, posted, clock = clocked()
    carbon.pressed(1)
    for _ in range(10):  # The first repeat comes after the repeat delay, the rest at the repeat rate.
        clock.at += 0.5
        carbon.pressed(1)
    carbon.released(1)
    assert [r.t for r in posted] == [100.0]


def test_two_presses_with_a_release_between_are_two_requests() -> None:
    carbon, posted, clock = clocked()
    carbon.pressed(1)
    carbon.released(1)
    clock.at += 0.1
    carbon.pressed(1)
    carbon.released(1)
    assert [r.t for r in posted] == [100.0, 100.1]


def test_a_press_after_a_lost_release_and_the_gap_is_a_new_request() -> None:
    carbon, posted, clock = clocked()
    carbon.pressed(1)  # Its release never comes.
    clock.at += hotkeys.REPEAT_GAP_S + 0.1
    carbon.pressed(1)
    assert [r.t for r in posted] == [100.0, 100.0 + hotkeys.REPEAT_GAP_S + 0.1]


def test_a_release_ends_the_repeats_and_holds_only_its_own_key() -> None:
    carbon, posted, clock = clocked()
    carbon.pressed(1)
    carbon.pressed(2)
    carbon.released(1)
    clock.at += 0.5
    carbon.pressed(2)  # Key 2 is still held, so this is a repeat.
    carbon.released(2)
    carbon.released(2)  # A second release does nothing.
    assert [r.kind for r in posted] == [RequestKind.PASTE, RequestKind.COPY]


def test_a_key_that_does_not_register_is_named_and_logged_and_the_other_still_works() -> None:
    carbon, posted, log = StandInCarbon(statuses={"paste_last": EXISTS}), [], support.Logged()
    keys = stand_in(carbon, posted)
    keys.start()
    assert keys.unavailable == {"paste_last"}
    assert log.lines == [("warning", "ui.hotkey_unavailable", {"shortcut": "paste_last", "status": EXISTS})]
    keys.stop()
    assert carbon.calls[-2:] == ["unregister ref copy_last", "remove handler"]


def test_a_handler_that_does_not_install_makes_both_keys_unavailable() -> None:
    carbon, log = StandInCarbon(install_status=-50), support.Logged()
    keys = stand_in(carbon, [])
    keys.start()
    assert carbon.calls == ["install"]
    assert keys.unavailable == {"paste_last", "copy_last"}
    assert log.events() == ["ui.hotkey_unavailable"]
    keys.stop()
    assert carbon.calls == ["install"]


def test_an_error_in_a_press_is_logged_by_its_type_and_never_reaches_carbon() -> None:
    carbon, log = StandInCarbon(), support.Logged()

    def broken() -> App | None:
        raise OSError("private words")

    keys = HotKeys(lambda _r: None, frontmost=broken, carbon=carbon)
    keys.start()
    carbon.pressed(1)
    carbon.released(1)
    assert log.lines == [("error", "ui.error", {"where": "hotkeys.pressed", "error_type": "OSError"})]


def test_stop_is_safe_before_start_and_twice() -> None:
    carbon = StandInCarbon()
    keys = stand_in(carbon, [])
    keys.stop()
    keys.start()
    keys.stop()
    keys.stop()
    assert carbon.calls.count("remove handler") == 1


def test_the_unavailable_line_names_the_key_and_the_status() -> None:
    line = logs.LINES["ui.hotkey_unavailable"]({"shortcut": "paste_last", "status": EXISTS})
    assert line == "the paste_last hot key could not be registered (status -9878): its menu item shows no key"


# The tests below use the real Carbon, in this process only.


def _carbon_event(ident: int, kind: int = hotkeys.HOT_KEY_PRESSED) -> ctypes.c_void_p:
    """Make a hot-key Carbon event of this kind for our signature and this id."""
    lib = hotkeys.carbon_library()
    lib.CreateEvent.argtypes = (
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_double,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
    )
    lib.SetEventParameter.argtypes = (
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_size_t,
        ctypes.c_void_p,
    )
    lib.GetCurrentEventTime.restype = ctypes.c_double
    event = ctypes.c_void_p()
    keyboard = hotkeys.four(hotkeys.KEYBOARD_CLASS)
    assert lib.CreateEvent(None, keyboard, kind, lib.GetCurrentEventTime(), 0, ctypes.byref(event)) == 0
    hot = hotkeys._HotKeyID(hotkeys.four(hotkeys.SIGNATURE), ident)
    param, kind_id = hotkeys.four(hotkeys.DIRECT_OBJECT), hotkeys.four(hotkeys.HOT_KEY_ID_TYPE)
    assert lib.SetEventParameter(event, param, kind_id, ctypes.sizeof(hot), ctypes.byref(hot)) == 0
    return event


@pytest.fixture
def real_keys() -> Any:
    AppKit.NSApplication.sharedApplication()  # `dispatch_events` sends events only once NSApp exists.
    posted: list[Request] = []
    log = support.Logged()
    keys = HotKeys(posted.append, frontmost=lambda: NOTES, now=lambda: 1.0, keys=(UNUSED, UNUSED))
    keys.start()
    try:
        yield keys, posted, log
    finally:
        keys.stop()


def test_real_carbon_refuses_the_second_registration_of_one_key(real_keys: Any) -> None:
    keys, _posted, log = real_keys
    assert keys.unavailable == {"test_only"}  # The first registration holds the key, so the second is refused.
    assert log.lines == [("warning", "ui.hotkey_unavailable", {"shortcut": "test_only", "status": EXISTS})]


def test_real_carbon_hands_a_queued_press_to_the_handler_through_dispatch_events(real_keys: Any) -> None:
    _keys, posted, _log = real_keys
    _dispatch(_carbon_event(1))
    assert posted == [Request(RequestKind.PASTE, NOTES, 1.0, Via.HOTKEY, None)]


def test_real_carbon_hands_a_release_to_the_handler_so_the_next_press_counts(real_keys: Any) -> None:
    _keys, posted, _log = real_keys  # The clock stands still, so only a release lets the second press through.
    for kind in (hotkeys.HOT_KEY_PRESSED, hotkeys.HOT_KEY_RELEASED, hotkeys.HOT_KEY_PRESSED):
        _dispatch(_carbon_event(1, kind))
    assert len(posted) == 2


def _dispatch(event: ctypes.c_void_p) -> None:
    lib = hotkeys.carbon_library()
    lib.PostEventToQueue.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int16)
    lib.ReleaseEvent.argtypes = (ctypes.c_void_p,)
    lib.IsEventInQueue.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    lib.IsEventInQueue.restype = ctypes.c_bool
    queue = lib.GetMainEventQueue()
    assert lib.PostEventToQueue(queue, event, 1) == 0  # kEventPriorityStandard
    # Earlier events in the queue go first, so keep dispatching until this one has left it.
    try:
        assert support.wait_until(
            lambda: not lib.IsEventInQueue(queue, event), 2.0, run=lambda _s: runloop.dispatch_events()
        )
    finally:
        lib.ReleaseEvent(event)
