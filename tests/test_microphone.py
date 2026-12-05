from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from secretarybird import audio_devices, microphone
from secretarybird.audio_devices import Device
from secretarybird.indicator import NoticeKind, State
from secretarybird.microphone import FIRST_FRAME_LIMIT_S, NS_PER_S, Microphone, MicrophoneError

if TYPE_CHECKING:
    from collections.abc import Callable

BUILT_IN = Device("BuiltInMicrophoneDevice", "MacBook Pro Microphone", "bltn", 1)
AIRPODS = Device("AA-BB:input", "AirPods Pro", "blue", 1)
NOT_HERE = Device("gone", "Desk Mic", "usb ", 1)


@dataclass
class Watch:
    found: list[Device] = field(default_factory=lambda: [BUILT_IN, AIRPODS])
    generation: int = 0
    listening: bool = True

    def devices(self) -> list[Device]:
        return list(self.found)

    def default_uid(self) -> str | None:
        return BUILT_IN.uid


@dataclass
class PortAudio:
    """Fake the sounddevice calls that the microphone makes."""

    names: list[str] = field(default_factory=lambda: ["MacBook Pro Speakers", "MacBook Pro Microphone", "AirPods Pro"])
    refuse: set[int | None] = field(default_factory=set)
    opened: list[int | None] = field(default_factory=list)
    finished: list[Any] = field(default_factory=list)  # Each stream's finished callback.
    restarts: int = 0
    failing: int = 0  # The number of starts in a row that fail, as Pa_Initialize does just after a device change.

    def query_devices(self, device: int | None = None, kind: str | None = None) -> Any:
        if device is None and kind is None:
            return [{"name": name} for name in self.names]
        name = self.names[device] if device is not None else "MacBook Pro Microphone"
        return {"name": name, "default_samplerate": 48_000.0}

    def stream(self, *, device: int | None = None, **_given: object) -> Any:
        if device in self.refuse:
            raise microphone.sd.PortAudioError("the device did not start")
        self.opened.append(device)
        self.finished.append(_given["finished_callback"])
        return Stream()

    def terminate(self) -> None:
        if not microphone.sd._initialized:
            raise microphone.sd.PortAudioError("PortAudio not initialized")
        microphone.sd._initialized -= 1

    def restart(self) -> None:
        if self.failing:
            self.failing -= 1
            raise microphone.sd.PortAudioError("Error initializing PortAudio")
        self.restarts += 1
        microphone.sd._initialized += 1


class Stream:
    def start(self) -> None:
        pass

    def close(self) -> None:
        pass


@dataclass
class Cards:
    notices: list[tuple[str, str, NoticeKind]] = field(default_factory=list)

    def show(self, state: State) -> None:
        pass

    def level(self, value: float) -> None:
        pass

    def notice(self, title: str, detail: str, kind: NoticeKind = NoticeKind.TROUBLE) -> None:
        self.notices.append((title, detail, kind))

    def microphone(self, name: str) -> None:
        pass


@pytest.fixture
def portaudio(monkeypatch: pytest.MonkeyPatch) -> PortAudio:
    stand_in = PortAudio()
    monkeypatch.setattr(microphone.sd, "query_devices", stand_in.query_devices)
    monkeypatch.setattr(microphone.sd, "InputStream", stand_in.stream)
    monkeypatch.setattr(microphone.sd, "_initialized", 1)
    monkeypatch.setattr(microphone.sd, "_terminate", stand_in.terminate)
    monkeypatch.setattr(microphone.sd, "_initialize", stand_in.restart)
    monkeypatch.setattr(audio_devices, "default_input_uid", lambda: BUILT_IN.uid)
    return stand_in


def mic(watch: Watch | None, chosen: str = "") -> Microphone:
    return Microphone(lambda: 0, watch, lambda: chosen)  # ty: ignore[invalid-argument-type]


def test_the_default_input_is_opened_when_none_is_chosen(portaudio: PortAudio) -> None:
    mic(Watch()).open(Cards())
    assert portaudio.opened == [None]


def test_a_chosen_device_is_found_in_portaudios_list_by_its_exact_name(portaudio: PortAudio) -> None:
    recording = mic(Watch(), AIRPODS.uid).open(Cards())
    assert portaudio.opened == [2]
    assert recording.device == "AirPods Pro"


def test_a_chosen_device_not_connected_uses_the_default_quietly(portaudio: PortAudio) -> None:
    cards = Cards()
    mic(Watch(found=[BUILT_IN]), NOT_HERE.uid).open(cards)
    assert (portaudio.opened, cards.notices) == ([None], [])


def test_a_chosen_device_that_does_not_start_is_marked_failed_and_the_default_used(portaudio: PortAudio) -> None:
    portaudio.refuse = {2}
    cards = Cards()
    microphone_ = mic(Watch(), AIRPODS.uid)
    microphone_.open(cards)
    assert portaudio.opened == [None]
    assert microphone_.failed == {AIRPODS.uid}
    assert cards.notices == [("AirPods Pro did not start", "Using MacBook Pro Microphone.", NoticeKind.INFO)]
    microphone_.open(cards)  # Until the user picks it again, the default is used with no second card.
    assert (portaudio.opened, len(cards.notices)) == ([None, None], 1)


def test_a_tap_on_a_slow_chosen_device_closed_before_its_first_frame_is_not_failed(portaudio: PortAudio) -> None:
    microphone_ = mic(Watch(), AIRPODS.uid)
    microphone_.open(Cards()).close()  # A short tap closes it before Bluetooth delivers its first frame.
    microphone_.open(Cards())
    assert portaudio.opened == [2, 2]
    assert microphone_.failed == set()


def test_a_chosen_device_past_the_first_frame_limit_is_failed_at_the_next_open(portaudio: PortAudio) -> None:
    microphone_ = mic(Watch(), AIRPODS.uid)
    recording = microphone_.open(Cards())
    assert recording.problem(round((FIRST_FRAME_LIMIT_S + 1) * NS_PER_S))  # No frame arrived within the limit.
    recording.close()
    microphone_.open(Cards())
    assert portaudio.opened == [2, None]
    assert microphone_.failed == {AIRPODS.uid}


def test_a_chosen_device_whose_stream_died_before_its_first_frame_is_failed_at_the_next_open(
    portaudio: PortAudio,
) -> None:
    microphone_ = mic(Watch(), AIRPODS.uid)
    recording = microphone_.open(Cards())
    portaudio.finished[0]()  # PortAudio ends the stream because the device is lost or in error.
    recording.close()
    microphone_.open(Cards())
    assert portaudio.opened == [2, None]
    assert microphone_.failed == {AIRPODS.uid}


def test_the_default_that_refuses_raises(portaudio: PortAudio) -> None:
    portaudio.refuse = {None}
    with pytest.raises(MicrophoneError):
        mic(Watch()).open(Cards())


def test_a_refusal_names_the_cause_by_its_type_and_never_repeats_portaudios_message(
    portaudio: PortAudio, monkeypatch: pytest.MonkeyPatch
) -> None:
    portaudio.refuse = {None}
    with pytest.raises(MicrophoneError) as refused:
        mic(Watch()).open(Cards())
    assert str(refused.value) == "the input stream could not be made (PortAudioError)"

    def not_an_input(*_given: object, **_named: object) -> object:
        raise ValueError("Not an input device: 'Alex\u2019s AirPods'")  # As sounddevice words it.

    monkeypatch.setattr(microphone.sd, "query_devices", not_an_input)
    with pytest.raises(MicrophoneError) as refused:
        mic(Watch()).open(Cards())
    assert str(refused.value) == "no input device (ValueError)"


def test_a_stream_that_does_not_start_is_closed_and_named_by_its_type_only(
    portaudio: PortAudio, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[bool] = []

    class Stalled:
        def start(self) -> None:
            raise microphone.sd.PortAudioError("Internal PortAudio error on 'Alex\u2019s AirPods'")

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(microphone.sd, "InputStream", lambda **_given: Stalled())
    with pytest.raises(MicrophoneError) as refused:
        mic(Watch()).open(Cards())
    assert str(refused.value) == "the input stream did not start (PortAudioError)"
    assert closed  # The half-open stream is not left behind.


def test_portaudio_restarts_between_dictations_only_when_the_watch_saw_a_change(portaudio: PortAudio) -> None:
    watch = Watch()
    microphone_ = mic(watch)
    assert microphone_.refresh() is None
    watch.generation = 3
    took = microphone_.refresh()
    assert took is not None
    assert took >= 0
    assert portaudio.restarts == 1
    assert microphone_.refresh() is None  # It restarts only once per change.
    microphone_.open(Cards())
    assert portaudio.restarts == 1  # Opening at a key-down never restarts it.


def test_without_a_listener_portaudio_restarts_when_the_default_input_changed(
    portaudio: PortAudio, monkeypatch: pytest.MonkeyPatch
) -> None:
    microphone_ = mic(Watch(listening=False))
    assert microphone_.refresh() is None
    monkeypatch.setattr(audio_devices, "default_input_uid", lambda: AIRPODS.uid)
    assert microphone_.refresh() is not None
    assert microphone_.refresh() is None
    assert portaudio.restarts == 1


def test_a_failed_portaudio_restart_is_logged_once_and_tried_again_each_second_until_it_works(
    portaudio: PortAudio, said: Callable[[], list[str]]
) -> None:
    clock = [0]
    watch = Watch()
    microphone_ = Microphone(lambda: clock[0], watch, lambda: "")  # ty: ignore[invalid-argument-type]
    portaudio.failing = 2
    watch.generation = 1
    assert microphone_.refresh() is None  # The restart fails without raising, and the list stays stale.
    assert microphone_.refresh() is None  # Within the same second, it is not tried.
    clock[0] = NS_PER_S
    assert microphone_.refresh() is None  # It fails again with PortAudio down. A stopped PortAudio is not terminated.
    clock[0] = 2 * NS_PER_S
    assert microphone_.refresh() is not None
    assert portaudio.restarts == 1
    assert microphone_.refresh() is None
    assert said() == ["the input devices changed, but PortAudio did not restart (PortAudioError); it tries again"]


def recording_shown_on(indicator: Any) -> microphone.Recording:
    return microphone.Recording("stand-in", 48_000, 0, lambda: True, lambda: None, indicator=indicator)


@dataclass
class Shown:
    """Record each state. show(RECORDING) blocks until `go` is set, to simulate a paused audio thread."""

    states: list[State] = field(default_factory=list)
    levels: list[float] = field(default_factory=list)
    showing: threading.Event = field(default_factory=threading.Event)
    go: threading.Event = field(default_factory=threading.Event)

    def show(self, state: State) -> None:
        if state is State.RECORDING:
            self.showing.set()
            self.go.wait(5.0)
        self.states.append(state)

    def level(self, value: float) -> None:
        self.levels.append(value)

    def notice(self, *_args: object) -> None:
        pass

    def microphone(self, _name: str) -> None:
        pass


def test_a_first_frame_racing_the_release_is_shown_as_recording_before_transcribing() -> None:
    shown = Shown()
    recording = recording_shown_on(shown)
    block = np.full(256, 0.1, dtype=np.float32)
    audio = threading.Thread(target=recording.feed, args=(block, 1), kwargs={"overflow": False})
    audio.start()
    assert shown.showing.wait(5.0)
    loop = threading.Thread(target=recording.release, args=(lambda: shown.show(State.TRANSCRIBING),))
    loop.start()
    loop.join(0.2)
    assert loop.is_alive()
    shown.go.set()
    audio.join(5.0)
    loop.join(5.0)
    assert shown.states == [State.RECORDING, State.TRANSCRIBING]
    assert recording.phase is microphone.Phase.TAIL


def test_a_first_frame_after_the_release_is_kept_but_never_shown() -> None:
    shown = Shown()
    recording = recording_shown_on(shown)
    called: list[bool] = []
    recording.release(lambda: called.append(True))
    recording.feed(np.full(256, 0.1, dtype=np.float32), 1, overflow=False)
    assert (called, shown.states, shown.levels, len(recording.blocks)) == ([], [], [], 1)
    recording.stop_taking()
    recording.feed(np.zeros(256, dtype=np.float32), 2, overflow=False)
    assert len(recording.blocks) == 1
