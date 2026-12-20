from __future__ import annotations

import subprocess
import sys
import threading
from typing import TYPE_CHECKING

from secretarybird import startup
from secretarybird.indicator import DrawSlot, Guarded, Indicator, Mark, NoticeKind, NullIndicator, State
from secretarybird.settings import Settings

if TYPE_CHECKING:
    from collections.abc import Callable


class Broken:
    """Raise on every call and count the calls."""

    def __init__(self) -> None:
        self.calls = 0

    def show(self, state: State) -> None:
        self.calls += 1
        raise RuntimeError(f"cannot show {state}")

    def level(self, value: float) -> None:
        self.calls += 1
        raise RuntimeError(f"cannot show {value}")

    def notice(self, title: str, detail: str, kind: NoticeKind = NoticeKind.TROUBLE) -> None:
        self.calls += 1
        raise RuntimeError(f"cannot show {title}: {detail} ({kind})")

    def microphone(self, name: str) -> None:
        self.calls += 1
        raise RuntimeError(f"cannot show {name}")


class Log:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def show(self, state: State) -> None:
        self.calls.append(("show", state))

    def level(self, value: float) -> None:
        self.calls.append(("level", value))

    def notice(self, title: str, detail: str, kind: NoticeKind = NoticeKind.TROUBLE) -> None:
        self.calls.append(("notice", (title, detail, kind)))

    def microphone(self, name: str) -> None:
        self.calls.append(("microphone", name))


def test_the_six_states_and_the_card_kinds() -> None:
    assert [state.name for state in State] == ["REST", "STARTING", "RECORDING", "TRANSCRIBING", "COPIED", "TROUBLE"]
    assert [kind.value for kind in NoticeKind] == [
        "trouble",
        "nothing_heard",
        "dropped",
        "grant",
        "copied",
        "info",
        "waiting",
    ]


def test_the_null_indicator_does_nothing() -> None:
    indicator: Indicator = NullIndicator()
    for state in State:
        indicator.show(state)
    indicator.level(0.5)
    indicator.notice("Microphone lost", "Check the input device")
    indicator.microphone("MacBook Pro Microphone")


def test_a_guarded_indicator_passes_every_call_on() -> None:
    log = Log()
    guarded = Guarded(log)
    guarded.show(State.RECORDING)
    guarded.level(0.25)
    guarded.notice("title", "detail")
    guarded.notice("title", "detail", NoticeKind.DROPPED)
    guarded.microphone("MacBook Pro Microphone")
    assert log.calls == [
        ("show", State.RECORDING),
        ("level", 0.25),
        ("notice", ("title", "detail", NoticeKind.TROUBLE)),
        ("notice", ("title", "detail", NoticeKind.DROPPED)),
        ("microphone", "MacBook Pro Microphone"),
    ]
    assert not guarded.off


def test_the_first_error_is_logged_once_and_the_indicator_stays_off(said: Callable[[], list[str]]) -> None:
    broken = Broken()
    guarded = Guarded(broken)
    guarded.show(State.RECORDING)
    guarded.level(0.5)
    guarded.notice("title", "detail")
    guarded.show(State.REST)
    assert broken.calls == 1
    assert guarded.off
    # The line gives the error's type, not its message.
    assert said() == ["the pill failed and is off for the rest of this run: RuntimeError"]


def test_errors_on_many_threads_are_logged_once(said: Callable[[], list[str]]) -> None:
    guarded = Guarded(Broken())
    barrier = threading.Barrier(8)

    def call() -> None:
        barrier.wait()
        for _ in range(100):
            guarded.level(0.5)

    threads = [threading.Thread(target=call) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(said()) == 1


def test_the_interface_does_not_import_appkit() -> None:
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, secretarybird.indicator; print(*sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert not {name.partition(".")[0] for name in loaded} & {"AppKit", "Quartz", "objc", "Foundation"}


def test_the_draw_slot_keeps_the_first_draw_after_each_arm_and_hands_it_over_once() -> None:
    times = iter([10, 20, 30, 40])
    slot = DrawSlot(lambda: next(times))
    slot.drawn(Mark.DOWN)  # The slot is not armed, so this is a draw of some other show.
    assert slot.take(Mark.DOWN) is None
    slot.arm(Mark.DOWN)
    slot.drawn(Mark.DOWN)
    slot.drawn(Mark.DOWN)  # The slot keeps the first draw, not this later frame.
    assert slot.take(Mark.DOWN) == 10
    slot.drawn(Mark.DOWN)  # A draw after the take is left out.
    assert slot.take(Mark.DOWN) is None
    slot.arm(Mark.RELEASE)
    assert slot.take(Mark.RELEASE) is None  # Nothing was drawn by the paste, so `take` returns None.


def test_a_failing_microphone_name_is_logged_by_its_type_only(said: Callable[[], list[str]]) -> None:
    guarded = Guarded(Broken())
    guarded.microphone("Sam\u2019s AirPods Pro")
    assert guarded.off
    assert said() == ["the pill failed and is off for the rest of this run: RuntimeError"]


def test_with_the_pill_off_there_is_no_microphone_tag() -> None:
    indicator, close = startup.make_indicator(Settings(pill=False))
    assert isinstance(indicator, NullIndicator)
    indicator.microphone("MacBook Pro Microphone")
    close()
