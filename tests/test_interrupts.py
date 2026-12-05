from __future__ import annotations

import importlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.support import records_in

if TYPE_CHECKING:
    from collections.abc import Iterator

CHILDREN: list[subprocess.Popen[str]] = []  # Every child a test starts. The fixture ends each one after the test.


@pytest.fixture(autouse=True)
def end_children() -> Iterator[None]:
    yield
    while CHILDREN:
        child = CHILDREN.pop()
        if child.poll() is None:
            child.kill()
            child.wait()


PROGRAM = """
import sys, time
from secretarybird.interrupts import Interrupts

interrupts = Interrupts()
handle = interrupts.handle

def told(number, frame):  # the test's cue that a second signal now ends the process
    handle(number, frame)
    print("stopping", file=sys.stderr, flush=True)

interrupts.handle = told
interrupts.install()
try:
    with interrupts.shield():
        print("ready", flush=True)  # Printed inside the shield, so the test's signal always arrives shielded.
        time.sleep(float(sys.argv[1]))
    print("step done", flush=True)
    time.sleep(30)
except KeyboardInterrupt:
    print("stopped", flush=True)
"""


def start(shield_s: float) -> subprocess.Popen[str]:
    child = subprocess.Popen(
        [sys.executable, "-c", PROGRAM, str(shield_s)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    CHILDREN.append(child)
    assert child.stdout is not None
    assert child.stdout.readline() == "ready\n"
    return child


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGHUP, signal.SIGTERM])
def test_a_signal_stops_the_program(number: signal.Signals) -> None:
    child = start(0.0)
    assert child.stdout is not None
    assert child.stdout.readline() == "step done\n"
    os.kill(child.pid, number)
    assert child.communicate(timeout=5)[0] == "stopped\n"


def test_a_signal_during_a_shielded_step_lands_when_the_step_ends() -> None:
    child = start(0.5)
    os.kill(child.pid, signal.SIGINT)
    # The output never has "step done", because the program stopped right after the step.
    assert child.communicate(timeout=5)[0] == "stopped\n"


def stopping(child: subprocess.Popen[str]) -> None:
    """Wait until the child has handled the first signal."""
    assert child.stderr is not None
    while (line := child.stderr.readline()) != "stopping\n":
        assert line, "the program ended before it handled the signal"


def test_a_second_ctrl_c_ends_the_process_at_once() -> None:
    child = start(30.0)
    os.kill(child.pid, signal.SIGINT)
    stopping(child)
    started = time.monotonic()
    os.kill(child.pid, signal.SIGINT)
    child.communicate(timeout=5)
    assert child.returncode == -signal.SIGINT
    assert time.monotonic() - started < 1.0


THREADED = """
import sys, threading, time
from dataclasses import replace
from pathlib import Path
import AppKit
import numpy as np
from Foundation import NSObject
from secretarybird import cli, startup
from secretarybird.interrupts import Interrupts
from secretarybird.settings import Settings
from secretarybird.standins import stand_ins
from tests.support import history_in

def say(line):
    print(line, flush=True)

launched = threading.Event()

class Delegate(NSObject):
    def applicationDidFinishLaunching_(self, _note):
        say("launched")
        launched.set()

app = AppKit.NSApplication.sharedApplication()  # as the pill makes it: the loop then dispatches its events
app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
delegate = Delegate.alloc().init()
app.setDelegate_(delegate)

def transcribe(_samples):
    say("transcribing")
    time.sleep(30)  # a model call stuck in C code: the worker cannot stop
    return "Hello."

out, clock, keys, mic, _ = stand_ins(np.full(16_000 * 120, 0.1, dtype=np.float32), transcribe)
interrupts = Interrupts()

def next_key(timeout_s):  # the stand-in keys, at a fifth of real time, from the launch on
    launched.wait()
    interrupts.sleep(timeout_s / 5)
    return keys.next(timeout_s)

def open_mic(indicator):
    recording = mic.open(indicator)
    say("recording")
    return recording

out = replace(out, next_key=next_key, open_mic=open_mic, shield=interrupts.shield, check_stop=interrupts.check)
keys.press(0.5, float(sys.argv[2]))
handle = interrupts.handle

def told(number, frame):  # the test's cue that a second signal now ends the process
    handle(number, frame)
    print("stopping", file=sys.stderr, flush=True)

interrupts.handle = told
interrupts.install()
interrupts.hand_off()
try:
    startup.run_loop(replace(out, save=history_in(Path(sys.argv[1])).save), Settings(), [])
except KeyboardInterrupt:
    say(f"stopped; microphone closed: {all(r.closed for r in mic.recordings)}")
"""


def serve(folder: Path, hold_s: float, until: str) -> subprocess.Popen[str]:
    """Start the threaded program and read past the launch until `until`."""
    child = subprocess.Popen(
        [sys.executable, "-c", THREADED, str(folder), str(hold_s)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    CHILDREN.append(child)
    assert child.stdout is not None
    assert child.stdout.readline() == "launched\n"
    while (line := child.stdout.readline()) != until:
        assert line, f"the program ended before {until!r}"
    return child


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGHUP, signal.SIGTERM])
def test_a_signal_mid_recording_stops_the_threaded_loop_at_once_with_the_microphone_closed(
    tmp_path: Path, number: signal.Signals
) -> None:
    child = serve(tmp_path, 60.0, "recording\n")
    started = time.monotonic()
    os.kill(child.pid, number)
    rest = child.communicate(timeout=5)[0].splitlines()
    # Keep the outcome line without its timings. It has none when the stop lands before the first block.
    head = rest[0].partition("  [")[0]
    assert head == "failed: stopped by Ctrl-C, the terminal closing or the app quitting"
    assert rest[1:] == ["stopped; microphone closed: True"]
    assert time.monotonic() - started < 1.0
    assert child.returncode == 0
    assert "stopped by Ctrl-C" in str(records_in(tmp_path)[0]["reason"])


def test_a_second_ctrl_c_ends_the_threaded_loop_stuck_in_the_model(tmp_path: Path) -> None:
    child = serve(tmp_path, 1.0, "transcribing\n")
    os.kill(child.pid, signal.SIGINT)  # The worker is in the model call and cannot stop yet.
    stopping(child)
    started = time.monotonic()
    os.kill(child.pid, signal.SIGINT)
    child.communicate(timeout=5)
    assert child.returncode == -signal.SIGINT
    assert time.monotonic() - started < 1.0


REPO = Path(__file__).resolve().parents[1]  # The folder where `-m tools.demo.pill` is found.
DEMO_LIMIT_S = 2.0  # The pill demo's time limit in these tests.
DEMO_START_S = 10.0  # Loading AppKit and showing the pill takes about a second, so this long means it hung.
screen = pytest.mark.skipif(
    os.environ.get("SECRETARYBIRD_SCREEN_TESTS") != "1", reason="shows the pill: set SECRETARYBIRD_SCREEN_TESTS=1"
)


def pill_demo(*args: str) -> subprocess.Popen[str]:
    child = subprocess.Popen(
        [sys.executable, "-u", "-m", "tools.demo.pill", *args], stdout=subprocess.PIPE, text=True, cwd=REPO
    )
    CHILDREN.append(child)
    return child


@screen
def test_the_timed_pill_demo_ends_by_itself_with_status_0_and_never_takes_focus() -> None:
    started = time.monotonic()
    child = pill_demo(str(DEMO_LIMIT_S))
    assert child.stdout is not None
    # The pill is up and the loop is about to run.
    assert "Ctrl-C stops the demo" in child.stdout.readline()
    time.sleep(DEMO_LIMIT_S / 2)  # By now its launch has finished and events have been dispatched.
    app_kit: Any = importlib.import_module("AppKit")  # Import by name, because PyObjC has no stubs.
    assert app_kit.NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier() != child.pid
    child.communicate(timeout=DEMO_LIMIT_S + DEMO_START_S)
    assert child.returncode == 0
    assert time.monotonic() - started >= DEMO_LIMIT_S


@screen
def test_ctrl_c_stops_the_pill_demo_at_once_with_status_0() -> None:
    child = pill_demo()
    assert child.stdout is not None
    assert "Ctrl-C stops the demo" in child.stdout.readline()
    time.sleep(DEMO_LIMIT_S)  # Let the loop dispatch events for a while.
    started = time.monotonic()
    os.kill(child.pid, signal.SIGINT)
    child.communicate(timeout=5)
    assert child.returncode == 0
    assert time.monotonic() - started < 1.0


QUIT = """
import sys, threading, time
import AppKit
from Foundation import NSObject
from secretarybird.macos import runloop
from secretarybird.interrupts import Interrupts

SAVE_S = 0.3  # the stand-in worker's save after the stop
QUIT_AFTER_S = 0.5  # the stand-in quit comes this long after the loop starts

def say(line):
    print(line, flush=True)

interrupts = Interrupts(wake=lambda: say("woken"))
interrupts.install()

def work():  # a stand-in dictation: it records until the stop, then saves
    interrupts.stopping.wait()
    time.sleep(SAVE_S)
    say("saved")

worker = threading.Thread(target=work, daemon=True)

class Delegate(NSObject):
    def applicationShouldTerminate_(self, _app):
        say("should terminate")
        interrupts.stop()  # never raises here, inside AppKit's callback
        return runloop.quit_later(lambda: not worker.is_alive(), lambda late: say(f"cleanup late={late}"))

    def applicationWillTerminate_(self, _note):
        say("will terminate")

app = AppKit.NSApplication.sharedApplication()
app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
delegate = Delegate.alloc().init()
app.setDelegate_(delegate)
if sys.argv[1] == "quit":
    AppKit.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(QUIT_AFTER_S, False, lambda _t: app.terminate_(None))
worker.start()
say("ready")
runloop.run_main_loop(lambda: False)
say("the loop returned")  # never: AppKit exits after the reply
"""


def quit_program(how: str) -> subprocess.Popen[str]:
    child = subprocess.Popen([sys.executable, "-c", QUIT, how], stdout=subprocess.PIPE, text=True)
    CHILDREN.append(child)
    assert child.stdout is not None
    assert child.stdout.readline() == "ready\n"
    return child


def test_a_quit_stops_the_worker_cleans_up_after_it_and_exits_0() -> None:
    child = quit_program("quit")
    out = child.communicate(timeout=10)[0]
    assert out == "should terminate\nwoken\nsaved\ncleanup late=False\nwill terminate\n"
    assert child.returncode == 0


def test_a_signal_during_a_quit_ends_the_process_at_once() -> None:
    child = quit_program("quit")
    assert child.stdout is not None
    assert child.stdout.readline() == "should terminate\n"
    assert child.stdout.readline() == "woken\n"  # The stop has begun, so the quit was the first stop.
    os.kill(child.pid, signal.SIGTERM)
    child.communicate(timeout=5)
    assert child.returncode == -signal.SIGTERM
