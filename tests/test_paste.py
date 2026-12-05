"""Test the clipboard rule: on every path, the clipboard ends as it was or holding the text."""

from __future__ import annotations

import contextlib
import itertools
import json
import re
import signal
import threading
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import pytest

from secretarybird import logs, paste
from secretarybird.interrupts import Interrupts
from secretarybird.paste import (
    ACCESS_ALLOW,
    ACCESS_ASK,
    ACCESS_DEFAULT,
    ACCESS_DENY,
    CONCEALED_CLEAR_S,
    App,
    Clipboard,
    Desktop,
    Outcome,
    Pasted,
)
from secretarybird.stamp import Mode
from tests import support

if TYPE_CHECKING:
    from collections.abc import Callable

ORIGINAL = "what was on the clipboard"
TEXT = "the dictated text"
USER_COPY = "what the user copied during the wait"
EDITOR = App("Editor", "test.editor")
BROWSER = App("Browser", "test.browser")
OURS = App("Secretarybird", "local.secretarybird")
CALLS = ("access", "save", "frontmost", "accessibility", "write", "post", "count", "restore")
DELAY_S = 1.0
SECOND = 1_000_000_000


@dataclass
class Board:
    """Fake a clipboard that clears on write or restore, like NSPasteboard.

    `fail`, `then` and `stop` each name a call.
    """

    interrupts: Interrupts = field(default_factory=Interrupts)
    held: object = ORIGINAL
    changes: int = 0
    front: App | None = EDITOR
    granted: bool = True
    fail: str = ""
    then: str = ""  # This call fails next, after `fail` has failed.
    stop: str = ""
    access_behavior: int = ACCESS_DEFAULT
    concealed_saved: bool = False
    own_bundle_id: str | None = None
    calls: list[str] = field(default_factory=list)
    copied: bool = False  # True once the user has copied something.
    transient: list[bool] = field(default_factory=list)  # Each write's transient flag.
    t: int = 0
    clipboard: Clipboard = field(init=False)

    def __post_init__(self) -> None:
        desktop = Desktop(
            self.frontmost,
            self.accessibility,
            self.save,
            self.write,
            self.count,
            self.restore,
            lambda: self._call("post"),
            self.own_bundle_id,
            access=self.access,
            concealed=lambda saved: self.concealed_saved and saved == ORIGINAL,
            clear=self.clear,
        )
        self.clipboard = Clipboard(desktop, lambda: self.t, self.interrupts.shield)

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if name == self.stop:
            self.stop = ""
            self.interrupts.handle(signal.SIGINT, None)
        if name == self.fail:
            self.fail, self.then = self.then, ""
            raise OSError(f"{name} failed")

    def access(self) -> int:
        self._call("access")
        return self.access_behavior

    def save(self) -> object:
        self._call("save")
        return self.held

    def write(self, text: str, transient: bool) -> int:
        self.transient.append(transient)
        self.changes, self.held = self.changes + 1, None
        self._call("write")
        text.encode("utf-8")  # NSPasteboard refuses a string that UTF-8 cannot encode, raising ValueError.
        self.held = text
        return self.changes

    def restore(self, saved: object) -> None:
        self.changes, self.held = self.changes + 1, None
        self._call("restore")
        self.held = saved

    def clear(self) -> None:
        self._call("clear")
        self.changes, self.held = self.changes + 1, None

    def count(self) -> int:
        self._call("count")
        return self.changes

    def frontmost(self) -> App | None:
        self._call("frontmost")
        return self.front

    def accessibility(self) -> bool:
        self._call("accessibility")
        return self.granted

    def user_copies(self) -> None:
        self.changes, self.held, self.copied = self.changes + 1, USER_COPY, True

    def paste(self, text: str = TEXT, target: App | None = EDITOR, copy_reason: str = "") -> Pasted:
        return self.clipboard.paste(
            text,
            target,
            copy_reason=copy_reason,
            restore_delay_s=DELAY_S,
            on_posted=lambda: self.calls.append("posted"),
            dictation="d-1",
        )

    def wait(self, seconds: float) -> None:
        self.t += round(seconds * SECOND)
        self.clipboard.poll()


def restored(said: list[str]) -> list[dict[str, object]]:
    return [line for line in map(json.loads, said) if line["event"] == "clipboard.restored"]


def test_a_paste_saves_writes_posts_and_returns_leaving_the_restore_for_its_deadline() -> None:
    board = Board()
    assert board.paste() == Pasted(Outcome.PASTED, "", 0)
    assert board.calls == ["access", "save", "frontmost", "accessibility", "write", "post", "posted"]
    assert board.held == TEXT  # Nothing waits, because the restore is due later.
    assert board.clipboard.due_in() == DELAY_S
    board.wait(DELAY_S / 2)
    assert board.held == TEXT
    board.wait(DELAY_S / 2)
    assert board.held == ORIGINAL
    assert board.calls[-2:] == ["count", "restore"]
    assert board.clipboard.pending is None


def test_each_restore_is_logged_with_how_late_and_whether_it_was_still_ours(said: Callable[[], list[str]]) -> None:
    logs.configure(Mode.APP)  # Write every line as JSON, as in the app's log.
    board = Board()
    board.paste()
    board.wait(DELAY_S + 0.25)  # The loop's poll comes a quarter second after the deadline.
    board.paste()
    board.wait(0.1)
    board.user_copies()
    board.wait(DELAY_S)
    first, second = restored(said())
    assert (first["dictation"], first["late_ms"], first["still_ours"]) == ("d-1", 250.0, True)
    assert first["result"] == "restored"
    assert (second["still_ours"], second["result"]) == (False, "changed")
    assert TEXT not in "".join(said())


def test_a_copy_made_before_the_deadline_is_kept() -> None:
    board = Board()
    assert board.paste().outcome == Outcome.PASTED
    board.user_copies()
    board.wait(DELAY_S)
    assert board.held == USER_COPY
    assert "restore" not in board.calls


def test_two_pastes_before_the_deadline_give_back_the_clipboard_from_before_the_first() -> None:
    board = Board()
    board.paste()
    board.wait(0.5)
    board.paste(text="the second text")
    assert board.calls.count("save") == 1  # The second paste inherits the first one's save.
    board.wait(0.5)
    assert board.held == "the second text"  # The first paste's deadline no longer counts.
    board.wait(0.5)
    assert board.held == ORIGINAL


def test_a_copy_between_two_pastes_is_saved_afresh_and_given_back() -> None:
    board = Board()
    board.paste()
    board.wait(0.2)
    board.user_copies()  # Simulate a Cmd-C between the two pastes.
    board.paste(text="the second text")
    assert board.calls.count("save") == 2
    board.wait(DELAY_S)
    assert board.held == USER_COPY


def test_a_text_copied_rather_than_pasted_drops_the_pending_restore() -> None:
    board = Board()
    board.paste()
    board.paste(text="late text", copy_reason="late")
    board.wait(DELAY_S)
    assert board.held == "late text"  # The copied text is meant to stay.
    assert board.clipboard.pending is None


def test_give_back_now_gives_back_at_once_and_never_raises() -> None:
    board = Board()
    board.paste()
    board.clipboard.restore_now()
    assert board.held == ORIGINAL
    board.paste()
    board.fail = "count"
    board.clipboard.restore_now()
    assert board.held == TEXT  # The count could not be read, so the clipboard is left as it is.
    board.clipboard.restore_now()  # Nothing is pending, so nothing is done.


def test_give_back_now_from_another_thread_waits_for_a_clipboard_call_in_flight_then_gives_up(
    said: Callable[[], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    logs.configure(Mode.APP)
    monkeypatch.setattr(paste, "LOCK_WAIT_S", 0.05)
    board = Board()
    board.paste()
    held, release = threading.Event(), threading.Event()

    def stuck() -> None:
        with board.clipboard._lock:
            held.set()
            release.wait()

    thread = threading.Thread(target=stuck)
    thread.start()
    held.wait()
    board.clipboard.restore_now()
    assert board.held == TEXT
    [line] = events(said(), "clipboard.busy")
    assert line["waited_s"] == 0.05
    release.set()
    thread.join()
    board.clipboard.restore_now()
    assert board.held == ORIGINAL


def test_a_concealed_item_is_given_back_and_cleared_later_if_still_ours() -> None:
    board = Board(concealed_saved=True)
    board.paste()
    board.wait(DELAY_S)
    assert board.held == ORIGINAL
    assert board.clipboard.due_in() == CONCEALED_CLEAR_S
    board.wait(CONCEALED_CLEAR_S)
    assert board.held is None
    assert board.calls[-1] == "clear"


def test_a_concealed_item_is_not_cleared_once_the_user_has_copied_since() -> None:
    board = Board(concealed_saved=True)
    board.paste()
    board.wait(DELAY_S)
    board.user_copies()
    board.wait(CONCEALED_CLEAR_S)
    assert board.held == USER_COPY
    assert "clear" not in board.calls


def test_a_secret_is_copied_transient_and_cleared_after_its_time_if_still_ours() -> None:
    board = Board()
    assert board.clipboard.copy_concealed("RECOVERY-KEY")
    assert (board.held, board.transient) == ("RECOVERY-KEY", [True])
    assert board.clipboard.due_in() == CONCEALED_CLEAR_S
    board.wait(CONCEALED_CLEAR_S)
    assert board.held is None
    assert board.calls[-1] == "clear"


def test_a_secret_is_left_once_the_user_has_copied_since_and_a_pending_restore_goes_first() -> None:
    board = Board()
    board.paste()  # A dictation's restore is pending.
    assert board.clipboard.copy_concealed("RECOVERY-KEY")
    assert board.calls.index("restore") < len(board.calls) - 1  # The restore happens before the secret is written.
    assert board.held == "RECOVERY-KEY"
    board.user_copies()
    board.wait(CONCEALED_CLEAR_S)
    assert board.held == USER_COPY
    assert "clear" not in board.calls


def test_a_secret_the_clipboard_refuses_is_not_copied() -> None:
    board = Board(fail="write")
    assert not board.clipboard.copy_concealed("RECOVERY-KEY")
    assert board.clipboard.pending is None


def test_a_concealed_item_restored_after_a_stop_mid_paste_is_still_cleared() -> None:
    board = Board(concealed_saved=True, stop="post")
    with pytest.raises(KeyboardInterrupt):
        board.paste()
    board.clipboard.restore_now()
    assert board.calls[-1] == "clear"
    assert board.held is None


def test_a_concealed_item_put_back_by_a_failed_write_is_cleared_later() -> None:
    board = Board(concealed_saved=True, fail="write")
    assert board.paste().outcome is Outcome.FAILED
    assert board.held == ORIGINAL
    assert board.clipboard.due_in() == CONCEALED_CLEAR_S
    board.wait(CONCEALED_CLEAR_S)
    assert board.held is None


def test_a_hang_exit_with_a_concealed_item_gives_it_back_then_clears_it() -> None:
    board = Board(concealed_saved=True)
    board.paste()
    board.clipboard.restore_now()
    # The calls end with the restore, the count it left, and then the clear.
    assert board.calls[-4:] == ["restore", "count", "count", "clear"]
    assert board.clipboard.pending is None


@pytest.mark.parametrize("access", [ACCESS_DEFAULT, ACCESS_ALLOW])
def test_on_default_and_always_allow_the_clipboard_is_read_and_given_back(access: int) -> None:
    board = Board(access_behavior=access)
    assert board.paste() == Pasted(Outcome.PASTED, "", 0)
    board.wait(DELAY_S)
    assert board.held == ORIGINAL


@pytest.mark.parametrize("access", [ACCESS_ASK, ACCESS_DENY])
def test_on_ask_and_always_deny_the_clipboard_is_never_read_the_text_pasted_and_left(access: int) -> None:
    board = Board(access_behavior=access)
    pasted = board.paste()
    assert (pasted.outcome, pasted.unread) == (Outcome.PASTED, True)
    assert "save" not in board.calls
    board.wait(DELAY_S)
    assert board.held == TEXT
    assert board.clipboard.pending is None


def test_an_access_behaviour_that_cannot_be_read_is_read_as_before_the_setting() -> None:
    board = Board(fail="access")
    assert board.paste().outcome == Outcome.PASTED
    board.wait(DELAY_S)
    assert board.held == ORIGINAL


def test_the_front_app_is_read_after_the_save() -> None:
    board = Board()
    board.paste()
    assert board.calls.index("save") < board.calls.index("frontmost") < board.calls.index("post")


@pytest.mark.parametrize(
    ("board", "reason"),
    [
        (Board(front=BROWSER), "the frontmost app changed from Editor to Browser"),
        (Board(front=replace(EDITOR, window=7)), "the front window of Editor changed"),
        (Board(granted=False), "Accessibility is not granted"),
        (Board(front=None), "could not be read"),
        (Board(fail="post"), "the paste could not be posted"),
        (Board(fail="save"), "could not be saved first"),
    ],
)
def test_text_that_must_not_be_pasted_is_left_on_the_clipboard(board: Board, reason: str) -> None:
    pasted = board.paste()
    assert pasted.outcome == Outcome.COPIED
    assert reason in pasted.reason
    assert board.held == TEXT
    assert "posted" not in board.calls


def test_a_dictation_while_the_app_itself_is_frontmost_is_copied_never_pasted_into_it() -> None:
    board = Board(front=OURS, own_bundle_id=OURS.bundle_id)
    pasted = board.paste(target=OURS)  # The hub was in front at the key-down too.
    assert pasted == Pasted(Outcome.COPIED, "Secretarybird itself is frontmost, so the text is not pasted into it")
    assert board.held == TEXT
    assert "post" not in board.calls


@pytest.mark.parametrize("front", [EDITOR, App("Unnamed", "")])
def test_without_a_bundle_id_of_its_own_no_app_counts_as_itself(front: App) -> None:
    board = Board(front=front, own_bundle_id=None)  # In terminal mode the process runs unbundled.
    assert board.paste(target=front).outcome == Outcome.PASTED


def test_late_text_is_copied_without_a_paste() -> None:
    board = Board()
    assert board.paste(copy_reason="late").outcome == Outcome.COPIED
    assert "post" not in board.calls
    assert board.held == TEXT


def test_empty_text_touches_nothing() -> None:
    board = Board()
    assert board.paste(text="").outcome == Outcome.EMPTY
    assert board.calls == []


def test_a_failed_write_puts_the_clipboard_back() -> None:
    board = Board(fail="write")
    assert board.paste().outcome == Outcome.FAILED
    assert board.held == ORIGINAL
    assert "posted" not in board.calls


def events(said: list[str], name: str) -> list[dict[str, object]]:
    return [line for line in map(json.loads, said) if line["event"] == name]


def test_a_failed_write_whose_put_back_fails_too_says_the_clipboard_is_left_empty(
    said: Callable[[], list[str]],
) -> None:
    logs.configure(Mode.APP)
    board = Board(fail="write", then="restore")
    pasted = board.paste()
    assert pasted.outcome == Outcome.FAILED
    assert pasted.reason == "the clipboard could not be written (OSError), and it is left empty"
    assert board.held is None
    [line] = events(said(), "clipboard.left_empty")
    assert (line["after"], line["error_type"], line["second_error_type"]) == ("write", "OSError", "OSError")
    assert "failed" not in "".join(said())  # Only the type is logged, never the message.


def test_a_failed_restore_whose_rewrite_fails_too_says_the_clipboard_is_left_empty(
    said: Callable[[], list[str]],
) -> None:
    logs.configure(Mode.APP)
    board = Board(fail="restore", then="write")
    board.paste()
    board.wait(DELAY_S)
    assert board.held is None
    [line] = events(said(), "clipboard.left_empty")
    assert (line["after"], line["error_type"], line["second_error_type"]) == ("restore", "OSError", "OSError")
    [result] = restored(said())
    assert (result["result"], result["still_ours"]) == ("emptied", True)


def test_a_secret_the_clipboard_refuses_says_it_is_left_empty(said: Callable[[], list[str]]) -> None:
    logs.configure(Mode.APP)
    assert not Board(fail="write").clipboard.copy_concealed("RECOVERY-KEY")
    [line] = events(said(), "clipboard.left_empty")
    assert (line["after"], line["second_error_type"]) == ("write", "")


@pytest.mark.parametrize(
    ("fail", "event"), [("count", "clipboard.count_failed"), ("access", "clipboard.access_failed")]
)
def test_an_unreadable_count_or_access_behaviour_is_logged_by_its_type(
    fail: str, event: str, said: Callable[[], list[str]]
) -> None:
    logs.configure(Mode.APP)
    board = Board(fail=fail)
    if fail == "count":
        board.fail = ""
        board.paste()
        board.fail = fail
    assert board.paste(text="the second text").outcome == Outcome.PASTED
    [line] = events(said(), event)
    assert (line["level"], line["error_type"]) == ("warning", "OSError")
    assert f"{fail} failed" not in str(line)  # Only the type is logged, never the message.


def test_a_failed_restore_leaves_the_text() -> None:
    board = Board(fail="restore")
    assert board.paste().outcome == Outcome.PASTED
    board.wait(DELAY_S)
    assert board.held == TEXT
    assert board.calls.index("posted") < board.calls.index("restore")


@pytest.mark.parametrize(
    ("board", "outcome", "note"),
    [
        (Board(fail="post"), Outcome.COPIED, "the paste could not be posted"),
        (Board(granted=False), Outcome.COPIED, "Accessibility is not granted"),
    ],
)
def test_a_text_utf8_cannot_encode_is_written_with_replacement_characters_and_the_reason_says_how_many(
    board: Board, outcome: Outcome, note: str
) -> None:
    pasted = board.paste(text="one \ud800 two \udcff")
    assert pasted.outcome == outcome
    assert board.held == "one \ufffd two \ufffd"  # Left on the clipboard, with the write and rewrite both cleaned.
    assert note in pasted.reason
    assert pasted.reason.endswith(
        "; 2 characters of the text could not be encoded as UTF-8 and were written to the clipboard as U+FFFD"
    )
    assert "one" not in pasted.reason


def test_the_clipboard_ends_as_it_was_or_with_the_text_whatever_fails() -> None:
    cases = itertools.product(
        [EDITOR, BROWSER, None], [True, False], [*CALLS, ""], [*CALLS, ""], [False, True], ["", "late"], [0.0, DELAY_S]
    )
    for front, granted, fail, stop, copies, copy_reason, wait_s in cases:
        board = Board(front=front, granted=granted, fail=fail, stop=stop)
        stopped = False
        with contextlib.suppress(KeyboardInterrupt, OSError):  # The rule holds whether the paste returns or raises.
            try:
                try:
                    board.paste(copy_reason=copy_reason)
                except KeyboardInterrupt:
                    stopped = True
                    raise
                if copies:
                    board.user_copies()
                board.wait(wait_s)
            finally:
                board.clipboard.restore_now()  # The loop's end does this on every way out.
        where = f"calls {board.calls}, clipboard {board.held!r}"
        if board.copied:
            assert board.held == USER_COPY, where
        elif stopped and fail not in {"save", "count", "restore"}:
            assert board.held == ORIGINAL, where
        else:
            assert board.held in {ORIGINAL, TEXT}, where


@pytest.mark.parametrize(("stop", "due_s"), [("write", 0.0), ("post", DELAY_S)])
def test_a_stop_after_the_save_and_before_the_restore_is_due_still_gives_the_clipboard_back(
    stop: str, due_s: float
) -> None:
    board = Board(stop=stop)
    with pytest.raises(KeyboardInterrupt):
        board.paste()
    assert board.clipboard.pending is not None
    assert board.clipboard.due_in() == due_s
    board.clipboard.restore_now()
    assert board.held == ORIGINAL
    assert "posted" not in board.calls


def test_a_stop_before_the_write_gives_back_the_save_a_paste_inherited() -> None:
    board = Board()
    board.paste()
    board.stop = "frontmost"
    with pytest.raises(KeyboardInterrupt):
        board.paste(text="the second text")
    assert board.held == TEXT
    board.clipboard.restore_now()
    assert board.held == ORIGINAL


CLIPBOARD_OWNER = "macos.desktop"
TIMER_MODULE = "macos.timers"


def test_only_macos_desktop_calls_the_clipboard_and_no_module_with_a_timer_touches_it() -> None:
    support.existing({CLIPBOARD_OWNER, TIMER_MODULE})
    for name, source in support.sources().items():
        if name != CLIPBOARD_OWNER:
            assert not re.search(r"\bclipboard_(save|write|count|restore|clear|access|concealed)\b", source), name
        # A timer's callback could reach the clipboard only through such a module.
        if TIMER_MODULE in support.imported(source):
            assert not re.search(r"\.clipboard\b|\bClipboard\b|\bdesktop\.desktop\b", source), name
