from __future__ import annotations

import pytest

from secretarybird import startup
from secretarybird.indicator import NullIndicator
from secretarybird.keys import DICTATION_KEYS, FLAGS_CHANGED, HID_SYSTEM_STATE, OPTION, KeyKind
from secretarybird.pill import view
from secretarybird.settings import Settings
from tests import support

RIGHT_OPTION = DICTATION_KEYS["right_option"]


def test_the_key_queue_queues_what_the_tap_means_and_tells_each_key_down() -> None:
    keys = startup.KeyQueue("right_option")
    downs: list[str] = []
    keys.on_down = lambda: downs.append("down")
    keys.on_key(FLAGS_CHANGED, RIGHT_OPTION.keycode, OPTION | RIGHT_OPTION.mask, HID_SYSTEM_STATE)
    # This event was posted, not sent by the keyboard.
    keys.on_key(FLAGS_CHANGED, RIGHT_OPTION.keycode, OPTION | RIGHT_OPTION.mask, 0)
    keys.on_key(FLAGS_CHANGED, RIGHT_OPTION.keycode, 0, HID_SYSTEM_STATE)
    assert downs == ["down"]
    queued = [keys.next_key(0), keys.next_key(0), keys.next_key(0)]
    assert [event.kind if event else None for event in queued] == [KeyKind.DOWN, KeyKind.UP, None]


def test_a_pill_that_cannot_start_leaves_the_tool_running_with_no_pill(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(**_kwargs: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(view, "Pill", broken)
    log = support.Logged()
    indicator, close = startup.make_indicator(Settings(pill=True), accessory=False)
    assert isinstance(indicator, NullIndicator)
    close()
    assert log.lines[-1] == ("warning", "pill.start_failed", {"error_type": "RuntimeError"})
