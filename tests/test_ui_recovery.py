from __future__ import annotations

from typing import TYPE_CHECKING, Any

import AppKit

from secretarybird import dbkey
from secretarybird.dbkey import KEY_ACCOUNT, Key, Restore, Restored
from secretarybird.ui import recovery
from secretarybird.ui.recovery import Phase, RecoveryActions, RecoveryModel, RestoreActions, RestoreModel
from tests import support
from tests.support import FakeKeychain

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_files = support.only_tmp_files

KEY = Key(bytes(range(32)))


class Seen:
    """Record copies, written fingerprints and closes."""

    def __init__(self, *, copies: bool = True) -> None:
        self.copies, self.copied, self.confirmed, self.closed = copies, [], [], 0

    def actions(self) -> RecoveryActions:
        return RecoveryActions(copy=self.copy, confirmed=self.confirmed.append, close=self.close)

    def copy(self, text: str, done: Callable[[bool], None]) -> None:
        self.copied.append(text)
        done(self.copies)

    def close(self) -> None:
        self.closed += 1


def test_the_key_shows_in_two_lines_and_copy_says_it_clears() -> None:
    seen = Seen()
    model = RecoveryModel(KEY, seen.actions())
    assert model.shown_key() == "\n".join(KEY.recovery_lines())
    model.copy()
    assert seen.copied == [KEY.recovery()]
    assert model.copy_line == recovery.COPIED
    failed = RecoveryModel(KEY, Seen(copies=False).actions())
    failed.copy()
    assert failed.copy_line == recovery.NOT_COPIED
    assert "by hand" not in recovery.NOT_COPIED  # Copying the selection by hand would skip the concealed copy.


def test_i_saved_it_hides_the_key_and_the_whole_key_confirms_it_by_the_typing_rules() -> None:
    seen = Seen()
    logged = support.Logged()
    model = RecoveryModel(KEY, seen.actions())
    model.saved_it()
    assert (model.phase, model.shown_key()) == (Phase.CONFIRM, "")
    assert not model.check("ZZZZ")
    assert model.missed
    assert seen.confirmed == []
    model.show_again()
    assert model.shown_key()
    model.saved_it()
    typed = KEY.recovery().lower().replace("o", "0").replace("-", " ")
    assert model.check(f" {typed} ")
    assert seen.confirmed == [dbkey.fingerprint(KEY)]
    assert seen.closed == 1
    assert ("info", "dbkey.confirmed", {}) in logged.lines
    assert KEY.last_group() not in repr(logged.lines)


def test_a_saved_copy_with_a_typo_in_one_group_is_not_confirmed_by_its_last_group() -> None:
    seen = Seen()
    model = RecoveryModel(KEY, seen.actions())
    model.saved_it()
    assert not model.check(KEY.last_group())
    groups = KEY.recovery().split("-")
    groups[4] = ("B" if groups[4][0] == "A" else "A") + groups[4][1:]
    assert not model.check("-".join(groups))
    assert model.missed
    assert (seen.confirmed, seen.closed) == ([], 0)


def test_a_confirmed_fingerprint_already_shows_done_with_no_check() -> None:
    seen = Seen()
    model = RecoveryModel(KEY, seen.actions(), confirmed=True)
    model.saved_it()
    assert (model.phase, seen.closed, seen.confirmed) == (Phase.SHOW, 1, [])


def test_the_restore_window_names_why_and_goes_on_only_once_it_opened() -> None:
    answers = [Restore(Restored.TYPO), Restore(Restored.WRONG), Restore(Restored.DAMAGED, error="SQLITE_CORRUPT")]
    restored: list[Key] = []
    model = RestoreModel(RestoreActions(lambda _typed: answers.pop(0), restored.append, lambda: None))
    model.submit("a typo")
    assert model.line == recovery.RESTORE_LINES[Restored.TYPO]
    model.submit("a wrong key")
    assert model.line.startswith("This recovery key does not open this history.")
    model.submit("a damaged file")
    assert model.line == "The history file is damaged: SQLITE_CORRUPT."
    assert restored == []


def test_a_history_from_another_version_points_at_start_over() -> None:
    model = RestoreModel(
        RestoreActions(lambda _typed: Restore(Restored.OTHER_VERSION), lambda _key: None, lambda: None)
    )
    model.submit("the right key")
    assert "another version" in model.line
    assert "Start Over" in model.line


def test_start_over_is_offered_for_a_lost_key_and_says_why_setting_the_history_aside_failed() -> None:
    answers = ["", "The history could not be moved aside (PermissionError). Nothing was changed."]
    model = RestoreModel(
        RestoreActions(lambda _typed: Restore(Restored.WRONG), lambda _key: None, lambda: None, lambda: answers.pop(0))
    )
    model.start_over()
    assert model.line == ""
    model.start_over()
    assert model.line.startswith("The history could not be moved aside")
    assert "not deleted" in recovery.START_OVER_LINE


def test_the_restore_window_puts_the_key_back_through_dbkey(tmp_path: Path) -> None:
    support.history_in(tmp_path)
    keychain = FakeKeychain()
    restored: list[Key] = []
    actions = RestoreActions(lambda typed: dbkey.restore(tmp_path, keychain, typed), restored.append, lambda: None)
    RestoreModel(actions).submit(support.TEST_KEY.recovery())
    assert restored == [support.TEST_KEY]
    assert keychain.value(KEY_ACCOUNT) == support.TEST_KEY.hex()


def test_the_recovery_window_builds_offscreen_out_of_capture_and_forgets_the_key_when_closed() -> None:
    seen = Seen()
    window = recovery.RecoveryWindow(RecoveryModel(KEY, seen.actions()))
    assert not window.shown  # The window is never shown, because it gates nothing.
    assert window.window.sharingType() == AppKit.NSWindowSharingNone
    assert not window.window.isRestorable()
    assert str(window.key.stringValue()) == "\n".join(KEY.recovery_lines())
    assert not window.key.isEditable()
    assert not window.key.isSelectable()  # A selectable key could be copied with Cmd-C, outside the concealed copy.
    window.model.saved_it()
    assert all(view.isHidden() for view in window.show_parts)
    assert str(window.key.stringValue()) == ""
    window.model.show_again()
    window.closed()
    assert str(window.key.stringValue()) == ""
    assert not window.shown


def test_the_check_field_asks_for_the_whole_key_and_confirm_refuses_the_last_group_alone() -> None:
    seen = Seen()
    window = recovery.RecoveryWindow(RecoveryModel(KEY, seen.actions()))
    window.model.saved_it()
    assert window.check.isKindOfClass_(AppKit.NSSecureTextField)
    placeholder = str(window.check.placeholderString())
    assert f"{len(KEY.recovery().split('-'))} groups" in placeholder
    font = window.check.font()
    width = AppKit.NSString.stringWithString_(placeholder).sizeWithAttributes_({AppKit.NSFontAttributeName: font}).width
    window.window.contentView().layoutSubtreeIfNeeded()
    assert width < window.check.frame().size.width  # The placeholder is not clipped.
    assert "whole" in recovery.CHECK_BODY
    window.check.setStringValue_(KEY.last_group())
    window.confirm()
    assert not window.missed.isHidden()
    assert str(window.check.stringValue()) == KEY.last_group()  # A miss keeps what was typed.
    assert (seen.confirmed, seen.closed) == ([], 0)
    window.check.setStringValue_(KEY.recovery())
    window.confirm()
    assert (seen.confirmed, seen.closed) == ([dbkey.fingerprint(KEY)], 1)


def test_restore_window_takes_the_key_in_a_secure_field_quits_on_cmd_q_and_forgets_it() -> None:
    window = recovery.RestoreWindow(
        RestoreModel(RestoreActions(lambda _typed: Restore(Restored.TYPO), lambda _key: None, lambda: None))
    )
    assert window.field.isKindOfClass_(AppKit.NSSecureTextField)
    assert (str(window.quit.keyEquivalent()), window.quit.keyEquivalentModifierMask()) == (
        "q",
        AppKit.NSEventModifierFlagCommand,
    )
    assert window.window.sharingType() == AppKit.NSWindowSharingNone
    window.field.setStringValue_(KEY.recovery())
    window.closed()
    assert str(window.field.stringValue()) == ""


def test_a_click_that_raises_is_logged_by_its_type_only() -> None:
    logged = support.Logged()
    window = recovery.RecoveryWindow(RecoveryModel(KEY, Seen().actions()))

    def broken() -> None:
        raise RuntimeError(KEY.recovery())

    window.act("recovery.copy", broken)
    assert logged.lines == [("error", "ui.error", {"where": "recovery.copy", "error_type": "RuntimeError"})]


def button_titles(row: Any) -> list[str]:
    return [str(v.title()) for v in row.arrangedSubviews() if v.isKindOfClass_(AppKit.NSButton)]


def test_the_buttons_sit_at_their_own_widths_with_the_default_last() -> None:
    window = recovery.RecoveryWindow(RecoveryModel(KEY, Seen().actions()))
    row = window.show_parts[-1]
    assert button_titles(row) == ["Later", "I Saved It"]
    saved = row.arrangedSubviews()[-1]
    assert str(saved.keyEquivalent()) == "\r"
    window.window.contentView().layoutSubtreeIfNeeded()
    assert saved.frame().size.width < row.frame().size.width / 2  # The button has its own width, not the window's.
    window.close()
    actions = RestoreActions(lambda _typed: Restore(Restored.TYPO), lambda _key: None, lambda: None, lambda: "")
    restore = recovery.RestoreWindow(RestoreModel(actions))
    rows = [v for v in restore.window.contentView().arrangedSubviews() if v.isKindOfClass_(AppKit.NSStackView)]
    assert button_titles(rows[-1]) == ["Start Over…", "Quit", "Restore"]  # Start Over leads and Restore is last.
    restore.close()
