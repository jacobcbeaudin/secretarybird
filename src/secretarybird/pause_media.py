"""Pause the music or video that is playing while the dictation key is held, and resume it afterwards."""

from __future__ import annotations

import contextvars
import math
import threading
from contextlib import nullcontext
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, get_args

from secretarybird.logs import log

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

    Listen = Callable[[float], list[float]]  # Measure the sound of the next seconds: the peak of each slice of it.

PauseMedia = Literal["off", "pause"]
PAUSE_MEDIA = get_args(PauseMedia)
PauseWhen = Literal["speakers", "always"]
PAUSE_WHEN = get_args(PauseWhen)

LISTEN_S = (
    0.04  # Each measure of the sound is this long. It must be heard in two, one after the other, or it was a blip.
)
# -50 dBFS: far above an idle stream's noise, below the quietest passages that anyone would call playing.
LOUD = 10 ** (-50 / 20)
VERIFY_S = 3.0  # After the key, wait at most this long for the sound to stop, because a paused app's can decay slowly.
SETTLE_POLL_S = 0.04  # Each look at the sound while waiting for it to stop.
FALLING_DB = 10  # At the cap, a sound this far below its loudest since the key is dying away, not going on.
WAITING_NOTICE_S = 1.0  # After this long a wait for the sound to stop is shown in the pill.
PAUSE_LIMIT_S = 3.5  # The microphone opens after this even if the pause has not returned. It exceeds VERIFY_S.
RESUME_LIMIT_S = 2.0
NS_PER_S = 1_000_000_000
PAUSE_THREAD = "media pause"
RESUME_THREAD = "media resume"


@dataclass(frozen=True)
class Media:
    """Hold everything that pausing touches outside the process, as plain functions."""

    can_press: Callable[[], bool]  # Whether a media key can be posted at all.
    qualifies: Callable[[PauseWhen], bool]  # Whether the default output is one that `when` allows.
    hear: Callable[[], AbstractContextManager[Listen | None]]  # Open a tap on other processes' sound, if it can be.
    players: Callable[[], frozenset[str]]  # The bundle IDs of the processes that have their output open.
    play_pause: Callable[[], None]


NO_MEDIA = Media(
    can_press=lambda: False,
    qualifies=lambda _when: False,
    hear=lambda: nullcontext(None),
    players=frozenset,
    play_pause=lambda: None,
)


def loud(levels: list[float]) -> bool:
    return any(level >= LOUD for level in levels)


def heard(listen: Listen) -> Literal["silent", "blip", "playing"]:
    """Return whether sound is playing. A media key toggles, so it is never posted unless sound is heard.

    An app that keeps its output open while paused is silent, so it is not taken for playing. The sound is measured
    twice, so that a short sound such as an alert is not taken for playback, and only a positive first measure pays
    for the second.
    """
    if not loud(listen(LISTEN_S)):
        return "silent"
    return "playing" if loud(listen(LISTEN_S)) else "blip"


def decibels(levels: list[float]) -> int:
    """Return the loudest of `levels` in dBFS, rounded, with digital silence at -120."""
    return round(20 * math.log10(max(max(levels, default=0.0), 1e-6)))


@dataclass
class Peaks:
    """The measures of one stretch of time, kept as their count, loudest and last, so that a long wait stays small."""

    count: int = 0
    loudest: int = -120
    last: int = -120

    def add(self, db: int) -> None:
        self.loudest = db if self.count == 0 else max(self.loudest, db)
        self.last = db
        self.count += 1

    def text(self) -> str:
        return f"n={self.count}, loudest {self.loudest}, last {self.last}" if self.count else "none"


@dataclass
class Decision:
    """What one key-down decided and why, for the `media.decided` line."""

    outcome: str = "error"  # Replaced as soon as it is known. An exception leaves it.
    bundles: frozenset[str] = frozenset()
    before_key: Peaks = field(default_factory=Peaks)
    after_key: Peaks = field(default_factory=Peaks)
    steps_ms: dict[str, float] = field(default_factory=dict)
    capped: bool = False  # The wait after the key ended at its limit, not at silence.
    _into: Peaks | None = None

    def measuring(self, listen: Listen) -> Listen:
        """Return `listen` that also records the peak of each measure."""

        def measure(seconds: float) -> list[float]:
            levels = listen(seconds)
            (self._into or self.before_key).add(decibels(levels))
            return levels

        return measure

    def key_pressed(self) -> None:
        """Count the measures from here on as after the key."""
        self._into = self.after_key


class Laps:
    """Time the steps of one pause, each in milliseconds since the one before."""

    def __init__(self, now: Callable[[], int]) -> None:
        self._now, self._last = now, now()

    def lap(self) -> float:
        now, last = self._now(), self._last
        self._last = now
        return round((now - last) / 1e6, 1)


class Stage(StrEnum):
    """Where one key-down's pause stands. The key is pressed only on the two moves named here."""

    LISTENING = "listening"  # The helper is deciding whether anything plays. It may press the key: then PAUSED.
    PAUSED = "paused"  # This key-down pressed the key, so one more press is owed: an undo or the resume. Then ENDED.
    ENDED = "ended"  # Nothing more is pressed. It never pressed, gave up before pressing, was undone or was resumed.


@dataclass
class Attempt:
    """One key-down's pause. The helper threads keep their own, so a late one cannot touch a newer key-down's."""

    stage: Stage = Stage.ENDED
    pause_span: tuple[int, int] | None = None
    resume_span: tuple[int, int] | None = None


class Pausing:
    """Pause the media at a key-down and resume what was paused once the dictation's outcome is known.

    The pause runs on a helper thread because a Core Audio call on a device that is going away can block. The loop
    waits for at most PAUSE_LIMIT_S, and only until the sound has stopped or its verdict is in.
    The resume runs on a helper thread that the loop does not wait for until `wait`.
    """

    def __init__(
        self,
        media: Media,
        now: Callable[[], int],
        waiting: Callable[[], object] = lambda: None,
    ) -> None:
        self._media, self._now, self._waiting = media, now, waiting  # `waiting`: tell the user
        self._state = threading.Lock()  # Held for every change of an attempt's stage, and to press the key with it.
        self._attempt = Attempt()  # The latest key-down's.
        self._unavailable_said = False
        self._resuming: threading.Thread | None = None

    @property
    def pause_span(self) -> tuple[int, int] | None:
        return self._attempt.pause_span

    @property
    def resume_span(self) -> tuple[int, int] | None:
        return self._attempt.resume_span

    def _move(self, attempt: Attempt, at: Stage, to: Stage, *, press: bool = False) -> bool:
        """Move `attempt` from `at` to `to`, pressing the key with the move if asked. Return False if it is not `at`."""
        with self._state:
            if attempt.stage is not at:
                return False
            if press:
                self._media.play_pause()
            attempt.stage = to
            return True

    def begin(self, mode: PauseMedia, when: PauseWhen) -> None:
        """Pause the media if it is playing. Return once it is silent or the limit has passed."""
        attempt = Attempt(Stage.ENDED if mode == "off" else Stage.LISTENING)
        with self._state:
            self._attempt.stage = Stage.ENDED  # A helper of an older key-down presses nothing from here on.
            self._attempt = attempt
        if mode == "off":
            return
        started = self._now()
        try:
            silent = threading.Event()
            thread = threading.Thread(
                target=contextvars.copy_context().run,
                args=(self._pause, when, attempt, silent),
                name=PAUSE_THREAD,
                daemon=True,
            )
            thread.start()
            heard = silent.wait(WAITING_NOTICE_S)
            if not heard:
                self._waiting()  # The wait is long, so the pill says what it is waiting for.
                heard = silent.wait(PAUSE_LIMIT_S - WAITING_NOTICE_S)
        except Exception as error:
            log.warning("media.failed", what="pause", error_type=type(error).__name__)
            return
        if not heard:
            self._move(attempt, Stage.LISTENING, Stage.ENDED)  # A helper that has not pressed yet never will.
            log.warning("media.slow", what="pause", limit_s=PAUSE_LIMIT_S)
        attempt.pause_span = (started, self._now())

    def resume(self) -> None:
        """Resume what `begin` paused, if anything, and return at once. Calling it again does nothing."""
        attempt = self._attempt
        with self._state:  # A pause helper that is still listening finds its attempt ended and presses nothing.
            owed, attempt.stage = attempt.stage is Stage.PAUSED, Stage.ENDED
        if not owed:
            return
        try:
            thread = threading.Thread(
                target=contextvars.copy_context().run, args=(self._resume, attempt), name=RESUME_THREAD, daemon=True
            )
            self._resuming = thread
            thread.start()
        except Exception as error:
            log.warning("media.failed", what="resume", error_type=type(error).__name__)

    def wait(self) -> None:
        """Wait for the resume to finish, for at most RESUME_LIMIT_S."""
        thread, self._resuming = self._resuming, None
        if thread is None:
            return
        thread.join(RESUME_LIMIT_S)
        if thread.is_alive():
            log.warning("media.slow", what="resume", limit_s=RESUME_LIMIT_S)

    def _pause(self, when: PauseWhen, attempt: Attempt, silent: threading.Event) -> None:
        laps = Laps(self._now)
        decision = Decision()
        try:
            if not self._media.can_press():
                decision.outcome = "no_accessibility"
                return
            if not self._media.qualifies(when):
                decision.outcome = "output_not_qualifying"
                return
            decision.bundles = self._players()
            with self._media.hear() as listen:
                if listen is None:
                    decision.outcome = "unavailable"
                    self._say_unavailable()
                    return
                measure = decision.measuring(listen)
                found = heard(measure)
                if found != "playing":
                    decision.outcome = found if decision.bundles or found == "blip" else "nothing_outputting"
                    return
                decision.steps_ms["check"] = laps.lap()
                self._press_and_verify(attempt, silent, measure, laps, decision)
        except Exception as error:
            log.warning("media.failed", what="pause", error_type=type(error).__name__)
        finally:
            silent.set()
            log.info(
                "media.decided",
                outcome=decision.outcome,
                bundles=",".join(sorted(decision.bundles)),
                before_key=decision.before_key.text(),
                after_key=decision.after_key.text(),
                steps_ms=decision.steps_ms,
                capped=decision.capped,
            )

    def _press_and_verify(
        self,
        attempt: Attempt,
        silent: threading.Event,
        listen: Listen,
        laps: Laps,
        decision: Decision,
    ) -> None:
        before = decision.bundles
        if not self._move(attempt, Stage.LISTENING, Stage.PAUSED, press=True):
            decision.outcome = "cancelled"  # The dictation moved on while this helper was blocked.
            return
        decision.steps_ms["key"] = laps.lap()
        decision.key_pressed()
        verdict = self._verify(listen, before, silent.set, self._now() + round(VERIFY_S * NS_PER_S))
        silent.set()  # Whatever the verdict, the microphone can open now.
        decision.capped = verdict in {"continues", "falling"}
        decision.steps_ms["settle"] = laps.lap()
        # If the dictation ended during the check, the sound heard since is the resumed media, not another app.
        undone = verdict in {"wrong_target", "continues"} and self._undo(before, attempt)
        decision.outcome = "wrong_target" if undone else "paused"

    def _players(self) -> frozenset[str]:
        try:
            return self._media.players()
        except Exception:
            return frozenset()  # Only the log line names them.

    def _say_unavailable(self) -> None:
        """Say once that nothing can be heard, so that no key is ever posted, instead of saying it at every key-down."""
        if not self._unavailable_said:
            self._unavailable_said = True
            log.warning("media.unavailable")

    def _resume(self, attempt: Attempt) -> None:
        began = self._now()
        try:
            self._media.play_pause()
            log.info("media.resumed")
        except Exception as error:
            log.warning("media.failed", what="resume", error_type=type(error).__name__)
        finally:
            attempt.resume_span = (began, self._now())

    def _verify(
        self, listen: Listen, before: frozenset[str], open_microphone: Callable[[], object], deadline: int
    ) -> Literal["silent", "falling", "continues", "wrong_target"] | None:
        """Listen after the key and say whether it paused what was playing. None means it could not be measured.

        The microphone opens at the first window of silence, or at any other verdict. A process that was not
        outputting before the key and is audible in two windows in a row means the key reached another app. At
        the deadline, which is VERIFY_S after the key, a sound that is dying away is the paused app's, and a sound that
        goes on at about its level is not. The deadline is in time, not in windows, because a measure can take longer
        than its window.
        """
        loudest, latest = -120, -120
        strange = False
        try:
            for _ in range(math.ceil(VERIFY_S / SETTLE_POLL_S)):
                if self._now() >= deadline:
                    break
                levels = listen(SETTLE_POLL_S)
                if not loud(levels):
                    open_microphone()
                    return "silent"
                if self._players() - before:
                    if strange:
                        return "wrong_target"
                    strange = True
                else:
                    strange = False
                latest = decibels(levels)
                loudest = max(loudest, latest)
        except Exception as error:
            log.warning("media.failed", what="verify", error_type=type(error).__name__)
            return None
        return "falling" if latest <= loudest - FALLING_DB else "continues"

    def _undo(self, before: frozenset[str], attempt: Attempt) -> bool:
        """Press the key again, because the sound goes on: the first press reached some other app, or none.

        Return False, and press nothing, if the dictation has ended meanwhile: the resume has made that press.
        """
        after = self._players()
        if not self._move(attempt, Stage.PAUSED, Stage.ENDED, press=True):
            return False
        log.warning("media.wrong_target", bundles=",".join(sorted(after - before or after)))
        return True
