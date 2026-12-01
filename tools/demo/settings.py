"""Stand-in settings file, login item, devices and cue player for the Settings page demo."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from secretarybird import audio_devices, settings, tomlfile
from secretarybird.macos import runloop
from secretarybird.macos.login_item import Result, Status
from secretarybird.ui.settings import WORKER_THREAD, Devices, LocalFlags, Parts, Security, page_factory

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from secretarybird.sounds import Cue
    from secretarybird.ui.shell import PageFactory


DEMO_SETTINGS = """\
# Stand-in settings for the demo: a temporary copy, never the user's file.
dictation_key = "right_option"  # the key held to dictate
release_tail_s = 0.3
precision = "float32"
"""
DEMO_DEVICES = Devices(
    (
        audio_devices.Device("BuiltInMicrophoneDevice", "MacBook Pro Microphone", "bltn", 1),
        audio_devices.Device("demo-airpods", "Stand-in\u2019s AirPods Pro", "blue", 1),
    ),
    "BuiltInMicrophoneDevice",
)


@dataclass
class DemoLogin:
    value: Status = Status.NOT_FOUND

    def status(self) -> Status:
        return self.value

    def turn_on(self) -> Result:
        self.value = Status.ENABLED
        return Result(self.value)

    def turn_off(self) -> Result:
        self.value = Status.NOT_REGISTERED
        return Result(self.value)


class PrintPlayer:
    def play(self, cue: Cue) -> None:
        print(f"ui_settings demo: would play the {cue.value} cue")


def _say(what: str) -> Callable[[object], bool]:
    def said(value: object) -> bool:
        print(f"ui_settings demo: would {what} {value}")
        return True

    return said


def demo_page(folder: Path) -> PageFactory:
    settings_file = folder / "settings.toml"
    settings_file.write_text(DEMO_SETTINGS, encoding="utf-8")
    file = settings.SettingsFile(settings_file, tomlfile.Writer(runloop.on_main_queue, name="demo-writer").submit)
    file.load()
    parts = Parts(
        settings=file,
        login=DemoLogin(),
        worker=runloop.background(WORKER_THREAD),
        player=PrintPlayer(),
        keys=LocalFlags(),
        devices=lambda: DEMO_DEVICES,
        reveal=_say("show in Finder"),
        open_url=_say("open"),
        data_folder=folder / "Secretarybird",
        security=Security(
            confirmed=lambda: False,
            since=lambda: datetime.now(UTC),
            show_key=lambda: print("ui_demo: show the recovery key"),
            rotate=lambda: print("ui_demo: rotate the key"),
        ),
    )
    return page_factory(parts)
