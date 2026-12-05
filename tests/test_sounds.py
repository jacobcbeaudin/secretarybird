"""Test the sound cues without playing any sound."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pytest
import soundfile

from scripts import cue_leak, make_cues
from secretarybird import sounds
from secretarybird.indicator import NoticeKind, State
from secretarybird.sounds import CUES, DROPPED_NOTICE_S, STOP_CUE_MARGIN_S, Cue, Cues, SoundError, SystemSounds

if TYPE_CHECKING:
    from collections.abc import Callable

TAIL_S = 0.3
LSB = 1 / 32768


class Inner:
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


class Player:
    """Record each cue played and the thread it played on, and raise when told to."""

    def __init__(self) -> None:
        self.played: list[Cue] = []
        self.threads: set[int] = set()
        self.error: Exception | None = None

    def play(self, cue: Cue) -> None:
        if self.error is not None:
            raise self.error
        self.played.append(cue)
        self.threads.add(threading.get_ident())


class Rig:
    """Run `Cues` with the main queue, the timers and the clock under the test's control."""

    def __init__(self, *, enabled: bool = True, speakers: bool | None = False) -> None:
        self.inner, self.player = Inner(), Player()
        self.queue: list[Callable[[], None]] = []
        self.timers: list[tuple[float, Callable[[], None]]] = []
        self.enabled, self.speakers, self.clock = enabled, speakers, 100.0
        self.cues = Cues(
            self.inner,
            self.player,
            enabled=lambda: self.enabled,
            release_tail_s=TAIL_S,
            on_main=self.queue.append,
            after=lambda seconds, work: self.timers.append((seconds, work)),
            speakers=lambda: self.speakers,
            now=lambda: self.clock,
        )

    def drain(self) -> list[Cue]:
        """Run the main queue as the main thread would, and return the cues played."""
        while self.queue:
            self.queue.pop(0)()
        return self.player.played

    def fire(self) -> list[Cue]:
        while self.timers:
            self.timers.pop(0)[1]()
        return self.player.played

    def dictation(self, *states: State) -> list[Cue]:
        for state in states:
            self.cues.show(state)
        self.drain()
        return self.fire()


def test_every_call_is_passed_on_unchanged_and_first() -> None:
    rig = Rig()
    rig.cues.show(State.RECORDING)
    rig.cues.level(0.25)
    rig.cues.notice("title", "detail")
    rig.cues.notice("title", "detail", kind=NoticeKind.DROPPED)
    assert rig.inner.calls == [
        ("show", State.RECORDING),
        ("level", 0.25),
        ("notice", ("title", "detail", NoticeKind.TROUBLE)),
        ("notice", ("title", "detail", NoticeKind.DROPPED)),
    ]
    assert rig.player.played == []  # Nothing has played yet, because every cue waits for the main thread.


def test_a_dictation_plays_start_then_stop_after_the_tail_and_margin() -> None:
    rig = Rig()
    rig.cues.show(State.REST)
    rig.cues.show(State.RECORDING)
    assert rig.drain() == [Cue.START]
    rig.cues.show(State.TRANSCRIBING)
    assert rig.drain() == [Cue.START]  # Not at the release, because the tail is still being recorded.
    assert [seconds for seconds, _ in rig.timers] == [pytest.approx(TAIL_S + STOP_CUE_MARGIN_S)]
    rig.cues.show(State.REST)  # The paste.
    assert rig.fire() == [Cue.START, Cue.STOP]


def test_the_start_cue_is_played_on_the_main_thread_never_the_audio_thread() -> None:
    rig = Rig()
    audio = threading.Thread(target=rig.cues.show, args=(State.RECORDING,))  # Stands in for PortAudio's thread.
    audio.start()
    audio.join()
    assert rig.player.played == []
    assert len(rig.queue) == 1
    rig.drain()
    assert rig.player.threads == {threading.get_ident()}


def test_the_start_cue_plays_once_per_dictation() -> None:
    rig = Rig()
    assert rig.dictation(State.RECORDING, State.RECORDING, State.TRANSCRIBING, State.REST) == [Cue.START, Cue.STOP]
    assert rig.dictation(State.RECORDING, State.TRANSCRIBING, State.REST)[2:] == [Cue.START, Cue.STOP]


def test_level_does_no_work_of_its_own() -> None:
    rig = Rig()
    for _ in range(100):
        rig.cues.level(0.5)
    assert rig.queue == []
    assert rig.timers == []


@pytest.mark.parametrize("result", [State.COPIED, State.TROUBLE])
def test_a_result_not_pasted_plays_the_problem_cue(result: State) -> None:
    rig = Rig()
    assert rig.dictation(State.RECORDING, State.TRANSCRIBING, result) == [Cue.START, Cue.PROBLEM, Cue.STOP]
    # In the app the stop comes first. This order comes only from the stand-ins.


def test_a_failure_before_the_first_frame_plays_only_the_problem_cue() -> None:
    assert Rig().dictation(State.TROUBLE) == [Cue.PROBLEM]


def test_a_tap_or_chord_after_the_first_frame_plays_the_start_cue_only() -> None:
    assert Rig().dictation(State.RECORDING, State.REST) == [Cue.START]


def test_a_tap_before_the_first_frame_plays_nothing() -> None:
    assert Rig().dictation(State.REST) == []


def test_a_successful_paste_has_no_sound_of_its_own() -> None:
    played = Rig().dictation(State.RECORDING, State.TRANSCRIBING, State.REST)
    assert Cue.PROBLEM not in played
    assert played == [Cue.START, Cue.STOP]


def test_nothing_plays_or_is_queued_when_the_sounds_are_off() -> None:
    rig = Rig(enabled=False)
    for state in State:
        rig.cues.show(state)
    rig.cues.notice("t", "d", kind=NoticeKind.DROPPED)
    assert rig.queue == []
    assert rig.timers == []
    assert rig.inner.calls[0] == ("show", State.REST)  # The pill still gets everything.


def test_turning_the_sounds_off_stops_a_cue_already_on_its_way() -> None:
    rig = Rig()
    rig.cues.show(State.RECORDING)
    rig.cues.show(State.TRANSCRIBING)
    rig.drain()
    rig.enabled = False
    assert rig.fire() == [Cue.START]


@pytest.mark.parametrize("speakers", [True, None])
def test_the_start_cue_is_skipped_on_the_built_in_speakers_or_an_unknown_device(speakers: bool | None) -> None:
    rig = Rig(speakers=speakers)
    played = rig.dictation(State.RECORDING, State.TRANSCRIBING, State.TROUBLE)
    assert played == [Cue.PROBLEM, Cue.STOP]  # The stop and problem cues stay, because they play after the capture.


def test_a_dropped_press_plays_the_problem_cue_at_most_once_per_limit() -> None:
    rig = Rig()
    rig.cues.notice("Still finishing the last dictation.", "Hold the key again.", kind=NoticeKind.DROPPED)
    assert rig.drain() == [Cue.PROBLEM]
    rig.clock += DROPPED_NOTICE_S - 0.1
    rig.cues.notice("Still finishing the last dictation.", "Hold the key again.", kind=NoticeKind.DROPPED)
    assert rig.drain() == [Cue.PROBLEM]
    rig.clock += 0.1
    rig.cues.notice("Paused.", "Resume from the menu bar.", kind=NoticeKind.DROPPED)
    assert rig.drain() == [Cue.PROBLEM, Cue.PROBLEM]
    assert [call for call, _ in rig.inner.calls] == ["notice"] * 3  # The card shows every time.


def test_nothing_heard_plays_the_problem_cue_once_with_or_without_the_trouble_form() -> None:
    rig = Rig()
    rig.cues.show(State.TROUBLE)
    rig.cues.notice("Nothing was heard.", "Check the microphone.", kind=NoticeKind.NOTHING_HEARD)
    assert rig.drain() == [Cue.PROBLEM]
    rig.cues.show(State.REST)
    rig.cues.notice("Nothing was heard.", "Check the microphone.", kind=NoticeKind.NOTHING_HEARD)
    assert rig.drain() == [Cue.PROBLEM, Cue.PROBLEM]


@pytest.mark.parametrize("kind", [NoticeKind.COPIED, NoticeKind.TROUBLE, NoticeKind.GRANT, NoticeKind.INFO])
def test_other_cards_add_no_cue(kind: NoticeKind) -> None:
    rig = Rig()
    rig.cues.notice("title", "detail", kind=kind)
    assert rig.queue == []


def test_a_player_error_turns_the_cues_off_once_and_leaves_the_pill_on(said: Callable[[], list[str]]) -> None:
    rig = Rig()
    rig.player.error = KeyError("start")
    rig.dictation(State.RECORDING, State.TRANSCRIBING, State.TROUBLE)
    rig.player.error = None
    assert rig.cues.off
    assert rig.dictation(State.RECORDING, State.TRANSCRIBING, State.TROUBLE) == []
    assert rig.queue == []
    assert rig.inner.calls.count(("show", State.TROUBLE)) == 2
    # The line gives the error's type, never a message.
    assert said() == ["the sounds failed and are off for the rest of this run: KeyError"]


def test_a_main_queue_error_on_the_calling_thread_is_caught(said: Callable[[], list[str]]) -> None:
    rig = Rig()

    def refuse(_work: Callable[[], None]) -> None:
        raise RuntimeError("no main queue")

    rig.cues._on_main = refuse
    rig.cues.show(State.RECORDING)
    rig.cues.show(State.REST)
    assert rig.cues.off
    assert rig.inner.calls == [("show", State.RECORDING), ("show", State.REST)]
    assert said() == ["the sounds failed and are off for the rest of this run: RuntimeError"]


def test_the_module_does_not_import_appkit() -> None:
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, secretarybird.sounds; print(*sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert not {name.partition(".")[0] for name in loaded} & {"AppKit", "Quartz", "objc", "Foundation"}


# The tests below make real calls to the player and the device read, and play nothing.


def test_the_bundled_cues_load_as_ui_sounds_and_close() -> None:
    player = SystemSounds()
    player.load()  # Creates each sound and checks isui = 1, without playing anything.
    ids = player._ids
    assert set(ids) == {"start", "stop", "problem", "warm"}
    assert len(set(ids.values())) == len(ids)
    player.close()
    assert player._ids == {}


def test_a_missing_cue_file_refuses_to_load(tmp_path: Path) -> None:
    with pytest.raises(SoundError, match=r"no cue file start\.caf"):
        SystemSounds(tmp_path).load()


def test_a_file_that_is_not_audio_refuses_to_load(tmp_path: Path) -> None:
    for name in ("start", "stop", "problem", "warm"):
        (tmp_path / f"{name}.caf").write_bytes(b"not audio")
    with pytest.raises(SoundError, match="status"):
        SystemSounds(tmp_path).load()


@pytest.mark.real_core_audio
def test_the_sound_effects_device_reads_as_speakers_or_not() -> None:
    assert sounds.effects_on_speakers() in {True, False, None}


@pytest.mark.parametrize(("name", "seconds"), [("start", 0.080), ("stop", 0.090), ("problem", 0.140)])
def test_each_committed_cue_is_what_the_script_makes(name: str, seconds: float) -> None:
    samples, rate = soundfile.read(CUES / f"{name}.caf", dtype="float32")
    assert soundfile.info(CUES / f"{name}.caf").subtype == "PCM_16"
    assert rate == 44100
    assert samples.ndim == 1
    # Each note is a whole number of samples, so the length is within one sample.
    assert abs(len(samples) - seconds * rate) <= 1
    assert seconds < 0.2
    assert np.max(np.abs(samples - make_cues.synthesise(name))) <= LSB
    assert 20 * np.log10(np.max(np.abs(samples))) == pytest.approx(make_cues.PEAK_DBFS, abs=0.1)
    assert abs(samples[0]) <= LSB
    assert abs(samples[-1]) <= LSB  # The fades leave no click at either end.


def test_the_warm_cue_is_silent() -> None:
    samples, _ = soundfile.read(CUES / "warm.caf", dtype="float32")
    assert len(samples) > 0
    assert not samples.any()


def test_the_script_writes_the_same_files(tmp_path: Path) -> None:
    make_cues.write("start", tmp_path)
    assert (tmp_path / "start.caf").read_bytes() == (CUES / "start.caf").read_bytes()


RATE = 16000


def noisy_speech(seconds: float, seed: int) -> np.ndarray:
    """Return noise with syllable-rate swells at about -30 dBFS."""
    random = np.random.default_rng(seed)
    t = np.arange(round(seconds * RATE)) / RATE
    swell = 0.5 + 0.5 * np.sin(2 * np.pi * 4 * t + random.uniform(0, np.pi)) ** 2
    return random.normal(0, 0.03, len(t)) * swell


def test_a_cue_in_the_recording_is_found_at_its_place_and_level() -> None:
    cue = cue_leak.load_cue(Cue.START, RATE)
    recording = noisy_speech(2.0, seed=1)
    at = round(0.115 * RATE)
    recording[at : at + len(cue)] += cue * 10 ** (-20 / 20)
    leak = cue_leak.estimate(recording, RATE, cue, at_s=0.0, window_s=0.3)
    assert leak.heard
    assert leak.at_s == pytest.approx(0.115, abs=0.001)
    assert leak.gain_db == pytest.approx(-20, abs=1.5)  # The noise under the cue moves the estimate.


def test_a_quiet_cue_smeared_by_the_room_before_speech_is_still_found() -> None:
    """Model the start cue's case, 40 dB under the file's level and before the first word."""
    cue = cue_leak.load_cue(Cue.START, RATE)
    random = np.random.default_rng(2)
    room = np.zeros(round(0.05 * RATE))
    room[0] = 1.0
    room[1:] = random.normal(0, 0.02, len(room) - 1) * np.exp(-np.arange(1, len(room)) / (0.01 * RATE))
    quiet = round(0.4 * RATE)
    recording = noisy_speech(2.0, seed=3)
    recording[:quiet] = random.normal(0, 10 ** (-60 / 20), quiet)  # A quiet room at -60 dBFS.
    at = round(0.03 * RATE)
    heard = np.convolve(cue, room) * 10 ** (-40 / 20)
    recording[at : at + len(heard)] += heard
    leak = cue_leak.estimate(recording, RATE, cue, at_s=0.0, window_s=0.3)
    assert leak.heard
    assert leak.at_s == pytest.approx(0.03, abs=0.002)


def test_noise_alone_is_not_heard() -> None:
    for seed in range(5):
        for name in Cue:
            leak = cue_leak.estimate(noisy_speech(2.0, seed=seed), RATE, cue_leak.load_cue(name, RATE))
            assert not leak.heard


def test_the_script_reads_a_flac_and_prints_numbers_only(tmp_path: Path) -> None:
    recording = noisy_speech(1.0, seed=4)
    cue = cue_leak.load_cue(Cue.PROBLEM, RATE)
    recording[1600 : 1600 + len(cue)] += cue * 0.1
    flac = tmp_path / "dictation.flac"
    soundfile.write(flac, recording.astype(np.float32), RATE)
    script = Path(__file__).parent.parent / "scripts" / "cue_leak.py"
    out = subprocess.run(
        [sys.executable, str(script), str(flac), "--cue", "problem", "--at", "0.1"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    leak = json.loads(out)
    assert set(leak) == {"heard", "at_s", "gain_db", "peak_dbfs", "correlation", "z"}
    assert leak["heard"] is True
    assert leak["at_s"] == pytest.approx(0.1, abs=0.001)
