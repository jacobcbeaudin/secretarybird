from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from secretarybird import audio_devices
from secretarybird.audio_devices import SYSTEM_OBJECT, Device, DeviceKind
from tests import support

if TYPE_CHECKING:
    from collections.abc import Callable

_files = support.only_tmp_files

# Real device names contain a curly apostrophe.
IPHONE = "Alex’s iPhone Microphone"  # noqa: RUF001


@dataclass
class StandIn:
    """Stand in for Core Audio with tables of each device id's strings, numbers and input channels."""

    strings: dict[tuple[int, str], str] = field(default_factory=dict)
    numbers: dict[tuple[int, str], int] = field(default_factory=dict)
    channels: dict[int, int] = field(default_factory=dict)

    def device_ids(self) -> list[int]:
        return sorted(self.channels)

    def string(self, device: int, selector: str) -> str | None:
        return self.strings.get((device, selector))

    def u32(self, device: int, selector: str) -> int | None:
        return self.numbers.get((device, selector))

    def input_channels(self, device: int) -> int:
        return self.channels.get(device, 0)


def device(core: StandIn, ident: int, uid: str, name: str, transport: str, channels: int) -> None:
    core.strings[ident, audio_devices.UID] = uid
    core.strings[ident, audio_devices.NAME] = name
    core.numbers[ident, audio_devices.TRANSPORT] = audio_devices.four(transport)
    core.channels[ident] = channels


def mac() -> StandIn:
    core = StandIn()
    device(core, 72, "BuiltInSpeakerDevice", "MacBook Pro Speakers", "bltn", 0)  # An output device, which is left out.
    device(core, 80, "BuiltInMicrophoneDevice", "MacBook Pro Microphone", "bltn", 1)
    device(core, 91, "56352CE8-06BC-44EC-B328-157300000003", IPHONE, "ccwd", 1)
    device(core, 95, "AA-BB:input", "AirPods Pro", "blue", 1)
    device(core, 99, "usb-1", "Desk Mic", "usb ", 2)
    core.numbers[SYSTEM_OBJECT, audio_devices.DEFAULT_INPUT] = 80
    return core


def test_only_inputs_are_listed_with_their_uids_names_and_kinds() -> None:
    devices = audio_devices.input_devices(mac())
    assert [(d.uid, d.name, d.kind) for d in devices] == [
        ("BuiltInMicrophoneDevice", "MacBook Pro Microphone", DeviceKind.BUILT_IN),
        ("56352CE8-06BC-44EC-B328-157300000003", IPHONE, DeviceKind.OTHER),
        ("AA-BB:input", "AirPods Pro", DeviceKind.BLUETOOTH),
        ("usb-1", "Desk Mic", DeviceKind.USB),
    ]
    assert audio_devices.default_input_uid(mac()) == "BuiltInMicrophoneDevice"


def test_a_device_whose_uid_cannot_be_read_is_left_out_and_no_default_is_none() -> None:
    core = mac()
    del core.strings[95, audio_devices.UID]
    del core.numbers[SYSTEM_OBJECT, audio_devices.DEFAULT_INPUT]
    assert "AirPods Pro" not in [d.name for d in audio_devices.input_devices(core)]
    assert audio_devices.default_input_uid(core) is None


def test_names_match_portaudios_exactly_and_the_first_of_two_wins() -> None:
    portaudio = [IPHONE, "MacBook Pro Microphone", "Desk Mic", "Desk Mic"]
    assert audio_devices.portaudio_index(IPHONE, portaudio) == 0
    # This name has a straight apostrophe.
    assert audio_devices.portaudio_index("Alex's iPhone Microphone", portaudio) is None
    assert audio_devices.portaudio_index("macbook pro microphone", portaudio) is None
    assert audio_devices.portaudio_index("Desk Mic", portaudio) == 2


def test_a_chosen_uid_is_found_or_absent_and_empty_is_the_default() -> None:
    devices = audio_devices.input_devices(mac())
    assert audio_devices.find(devices, "usb-1") == Device("usb-1", "Desk Mic", "usb ", 2)
    assert audio_devices.find(devices, "gone") is None
    assert audio_devices.find(devices, "") is None


@pytest.mark.real_core_audio
def test_the_real_core_audio_lists_inputs_with_uids() -> None:
    devices = audio_devices.input_devices()
    assert all(d.uid and d.input_channels > 0 for d in devices)
    default = audio_devices.default_input_uid()
    assert default is None or default in {d.uid for d in devices}


class StandInListener:
    def __init__(self, *, works: bool = True) -> None:
        self.works = works
        self.changed: Callable[[], None] | None = None
        self.stopped = False

    def start(self, changed: Callable[[], None]) -> bool:
        self.changed = changed
        return self.works

    def stop(self) -> None:
        self.stopped = True


def wait_for_reads(watch: audio_devices.Watch, reads: int) -> None:
    limit = time.monotonic() + 5.0
    while watch.reads < reads and time.monotonic() < limit:
        time.sleep(0.005)
    assert watch.reads >= reads


def test_the_watch_reads_at_launch_on_its_worker_and_again_after_each_change() -> None:
    core, listener = mac(), StandInListener()
    watch = audio_devices.Watch(lambda: core, lambda: listener)
    assert (watch.devices(), watch.default_uid(), watch.generation) == ([], None, 0)
    watch.start()
    wait_for_reads(watch, 1)
    assert [d.name for d in watch.devices()][:2] == ["MacBook Pro Microphone", IPHONE]
    assert watch.default_uid() == "BuiltInMicrophoneDevice"
    core.numbers[SYSTEM_OBJECT, audio_devices.DEFAULT_INPUT] = 95  # The AirPods became the default.
    assert listener.changed is not None
    listener.changed()
    wait_for_reads(watch, 2)
    assert (watch.default_uid(), watch.generation, watch.listening) == ("AA-BB:input", 1, True)
    watch.stop()
    assert listener.stopped


def test_a_watch_whose_listener_fails_still_reads_once_and_says_it_is_not_listening() -> None:
    watch = audio_devices.Watch(mac, lambda: StandInListener(works=False))
    watch.start()
    wait_for_reads(watch, 1)
    assert (watch.listening, watch.generation) == (False, 0)
    watch.stop()


def test_a_failed_read_keeps_the_last_list_and_is_logged_by_its_type_only() -> None:
    log = support.Logged()

    def unreadable() -> audio_devices.Source:
        raise OSError(IPHONE)

    watch = audio_devices.Watch(unreadable, StandInListener)
    watch.start()
    wait_for_reads(watch, 1)
    watch.stop()
    assert watch.devices() == []
    assert log.lines == [("warning", "microphone.list_failed", {"error_type": "OSError"})]


def test_the_real_listener_registers_on_core_audio_and_comes_off_again() -> None:
    """Check that a property listener on the system object asks for no permission."""
    listener = audio_devices.CoreAudioListener()
    assert listener.start(lambda: None)
    listener.stop()
