"""Show the recovery key windows, which save and check the key or let the user enter it when the Keychain has none."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import AppKit

from secretarybird import dbkey, logs
from secretarybird.logs import log
from secretarybird.paste import CONCEALED_CLEAR_S
from secretarybird.ui import design
from secretarybird.ui.design import MARGIN, SPACE_M, SPACE_XL, Style

if TYPE_CHECKING:
    from collections.abc import Callable

WIDTH_PT = 640.0
TITLE = "Recovery Key"
RESTORE_TITLE = "Enter Recovery Key"
SAVE_HEADING = "Save your recovery key"
SAVE_BODY = (
    "Secretarybird encrypts your history on this Mac. The encryption key is in your Keychain. If the Keychain "
    "loses it, for example on a new Mac or after a password reset, only this recovery key opens your history. "
    "Without it, no one can recover your saved dictations, including you."
)
KEEP_LINE = "Keep it in a password manager, not in a note on this Mac."
NOW_LINE = "Do this once, now: it is the only way to open your history on a new Mac."
COPIED = f"Copied. Clears in {CONCEALED_CLEAR_S:.0f} seconds."
NOT_COPIED = "It could not be copied. Try Copy again, or write the key down."
LATER_TIP = "Until you save it, a lost Keychain means lost history."
CHECK_HEADING = "Check your copy"
CHECK_BODY = "Type or paste the whole recovery key from the copy you saved."
MISSED = "That does not match. Check your saved copy."
KEY_PLACEHOLDER = "-".join(["XXXX"] * 14)
CHECK_PLACEHOLDER = "XXXX-XXXX-… (14 groups)"  # The full pattern is wider than the check field.
RESTORE_HEADING = "Enter your recovery key"
RESTORE_BODY = (
    "This Mac's Keychain does not have the encryption key for your Secretarybird history. Enter the recovery key "
    "you saved."
)
START_OVER_LINE = (
    "No recovery key? Start Over moves this history aside, unopened and not deleted, and starts an empty one. "
    "It opens again only with its own recovery key."
)
NOT_SET_ASIDE = "The history could not be moved aside ({error}). Nothing was changed."
RESTORE_LINES = {
    dbkey.Restored.TYPO: "A character is wrong. Check each group.",
    dbkey.Restored.WRONG: (
        "This recovery key does not open this history. If you restored the history from a backup, use the key from "
        "that time; if you restored only secretarybird.db, quit, move "
        "secretarybird.db-wal and -shm out of the folder, and open again."
    ),
    dbkey.Restored.DAMAGED: "The history file is damaged: {error}.",
    dbkey.Restored.OTHER_VERSION: (
        "This recovery key is right, but the history is from another version of Secretarybird, which this one "
        "cannot open. Start Over sets it aside, unopened and not deleted."
    ),
    dbkey.Restored.KEYCHAIN_ERROR: "The Keychain could not be written ({error}). Try again.",
}


class Phase(StrEnum):
    SHOW = "show"
    CONFIRM = "confirm"


@dataclass(frozen=True)
class RecoveryActions:
    # Copies the key as concealed data. The callback runs on the main thread.
    copy: Callable[[str, Callable[[bool], None]], None]
    confirmed: Callable[[str], None]  # Writes the confirmed key's fingerprint.
    close: Callable[[], None]


@dataclass
class RecoveryModel:
    key: dbkey.Key
    actions: RecoveryActions
    confirmed: bool = False  # When already confirmed, show Done and skip the check.
    progress: str = ""  # Onboarding's step, such as "1 of 5", or "".
    phase: Phase = Phase.SHOW
    copy_line: str = ""
    missed: bool = False
    changed: Callable[[], None] = lambda: None

    def body(self) -> str:
        return SAVE_BODY

    def shown_key(self) -> str:
        return "\n".join(self.key.recovery_lines()) if self.phase is Phase.SHOW else ""

    def copy(self) -> None:
        self.actions.copy(self.key.recovery(), self._copied)

    def _copied(self, copied: bool) -> None:
        self.copy_line = COPIED if copied else NOT_COPIED
        self.changed()

    def saved_it(self) -> None:
        """Handle I Saved It, or Done when the key is already confirmed."""
        if self.confirmed:
            self.actions.close()
            return
        self.phase, self.missed = Phase.CONFIRM, False
        self.changed()

    def show_again(self) -> None:
        self.phase = Phase.SHOW
        self.changed()

    def check(self, typed: str) -> bool:
        """Check the whole typed key, because the last group alone would pass a copy with a typo elsewhere."""
        if dbkey.parse(typed) != self.key:
            self.missed = True
            self.changed()
            return False
        self.actions.confirmed(dbkey.fingerprint(self.key))
        log.info("dbkey.confirmed")
        self.actions.close()
        return True


@dataclass(frozen=True)
class RestoreActions:
    restore: Callable[[str], dbkey.Restore]
    restored: Callable[[dbkey.Key], None]  # Writes the fingerprint, closes, and continues the start.
    quit: Callable[[], None]
    # Sets the history aside without deleting it. Returns why it could not, or "".
    start_over: Callable[[], str] = lambda: ""


@dataclass
class RestoreModel:
    actions: RestoreActions
    line: str = ""
    changed: Callable[[], None] = lambda: None

    def submit(self, typed: str) -> None:
        result = self.actions.restore(typed)
        if result.result is dbkey.Restored.OK and result.key is not None:
            self.line = ""
            self.actions.restored(result.key)
            return
        self.line = RESTORE_LINES[result.result].format(error=result.error)
        self.changed()

    def start_over(self) -> None:
        self.line = self.actions.start_over()
        self.changed()


class SBRecoveryTarget(AppKit.NSObject):
    """Receive actions from both windows' buttons, the field's Return key and the window closing."""

    view: Any

    def copyKey_(self, _sender: object) -> None:
        self.view.act("recovery.copy", self.view.model.copy)

    def savedIt_(self, _sender: object) -> None:
        self.view.act("recovery.saved_it", self.view.model.saved_it)

    def showAgain_(self, _sender: object) -> None:
        self.view.act("recovery.show_again", self.view.model.show_again)

    def confirm_(self, _sender: object) -> None:
        self.view.act("recovery.confirm", self.view.confirm)

    def later_(self, _sender: object) -> None:
        self.view.act("recovery.later", self.view.close)

    def restore_(self, _sender: object) -> None:
        self.view.act("recovery.restore", self.view.submit)

    def quit_(self, _sender: object) -> None:
        self.view.act("recovery.quit", self.view.model.actions.quit)

    def startOver_(self, _sender: object) -> None:
        self.view.act("recovery.start_over", self.view.model.start_over)

    def windowWillClose_(self, _note: object) -> None:
        self.view.act("recovery.closed", self.view.closed)


def _window(title: str, target: Any) -> Any:
    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        ((0, 0), (WIDTH_PT, 10.0)),
        AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable | AppKit.NSWindowStyleMaskFullSizeContentView,
        AppKit.NSBackingStoreBuffered,
        False,
    )
    window.setTitle_(title)  # The title is hidden, but VoiceOver and the Window menu read it.
    window.setTitleVisibility_(AppKit.NSWindowTitleHidden)
    window.setTitlebarAppearsTransparent_(True)
    window.setRestorable_(False)
    window.setReleasedWhenClosed_(False)
    window.setSharingType_(AppKit.NSWindowSharingNone)  # Keep the window out of screenshots and screen sharing.
    window.setDelegate_(target)
    return window


def _primary(title: str, target: Any, action: str) -> Any:
    made = design.button(title, target, action, "\r")
    made.setControlSize_(AppKit.NSControlSizeLarge)
    made.setBezelStyle_(AppKit.NSBezelStylePush)
    return made


def _button_row(leading: list[Any], trailing: list[Any]) -> Any:
    """Lay out buttons at their own widths, with `leading` at the start and `trailing` at the end."""
    return design.horizontal([*leading, design.spacer(), *trailing], spacing=SPACE_M)


def _fill(window: Any, views: list[Any]) -> None:
    stack = design.vertical(views, spacing=SPACE_M)
    stack.setEdgeInsets_(AppKit.NSEdgeInsets(MARGIN + SPACE_XL, MARGIN, MARGIN, MARGIN))
    for view in views:
        view.setTranslatesAutoresizingMaskIntoConstraints_(False)
        view.widthAnchor().constraintEqualToAnchor_constant_(stack.widthAnchor(), -2 * MARGIN).setActive_(True)
    window.setContentView_(stack)
    stack.widthAnchor().constraintEqualToConstant_(WIDTH_PT).setActive_(True)


def _monospaced(field: Any) -> None:
    field.setFont_(design.mono(Style.TITLE_2))


class RecoveryWindow:
    """The recovery window. `shown` is true from when it is shown until it closes."""

    def __init__(self, model: RecoveryModel, on_closed: Callable[[], None] = lambda: None) -> None:
        self.model, self.on_closed = model, on_closed
        self.shown = False
        model.changed = self.refresh
        self.target = SBRecoveryTarget.alloc().init()
        self.target.view = self
        self.window = _window(TITLE, self.target)
        self.key = design.label("", Style.BODY)
        _monospaced(self.key)
        # A selected key could be copied with Cmd-C as plain text, which syncs to other devices and is never cleared.
        self.key.setSelectable_(False)
        self.key.setAccessibilityLabel_("Recovery key")
        self.copy_line = design.label("", Style.CALLOUT, secondary=True)
        self.check = AppKit.NSSecureTextField.alloc().init()
        _monospaced(self.check)
        self.check.setPlaceholderString_(CHECK_PLACEHOLDER)
        self.check.setAccessibilityLabel_("Recovery key from your saved copy")
        self.missed = design.label(MISSED, Style.CALLOUT)
        self.missed.setTextColor_(design.color(design.SIGNAL))
        t = self.target
        later = design.button("Later", t, "later:", "\x1b")
        later.setToolTip_(LATER_TIP)
        progress = design.label(model.progress, Style.SUBHEADLINE)
        progress.setTextColor_(design.color(design.ACCENT))
        self.show_parts = [
            progress,
            design.label(SAVE_HEADING, Style.LARGE_TITLE),
            design.label(model.body(), secondary=True, wrapping=True),
            design.label(NOW_LINE, wrapping=True),
            design.group([self.key]),
            design.horizontal([design.button("Copy", t, "copyKey:"), self.copy_line]),
            design.label(KEEP_LINE, Style.CALLOUT, secondary=True),
            _button_row([], [later, _primary("Done" if model.confirmed else "I Saved It", t, "savedIt:")]),
        ]
        self.check_parts = [
            design.label(CHECK_HEADING, Style.LARGE_TITLE),
            design.label(CHECK_BODY, secondary=True),
            design.horizontal([self.check, design.button("Show Key", t, "showAgain:")]),
            self.missed,
            _button_row([], [_primary("Confirm", t, "confirm:")]),
        ]
        _fill(self.window, [*self.show_parts, *self.check_parts])
        self.refresh()

    def show(self) -> None:
        self.window.center()
        AppKit.NSApp().activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)
        self.shown = True

    def refresh(self) -> None:
        showing = self.model.phase is Phase.SHOW
        for view in self.show_parts:
            view.setHidden_(not showing)
        for view in self.check_parts:
            view.setHidden_(showing)
        self.show_parts[0].setHidden_(not showing or not self.model.progress)
        self.key.setStringValue_(self.model.shown_key())
        self.copy_line.setStringValue_(self.model.copy_line)
        self.missed.setHidden_(showing or not self.model.missed)
        if not showing:
            self.window.makeFirstResponder_(self.check)

    def confirm(self) -> None:
        # A miss keeps the typed key, so one typo doesn't mean typing all 14 groups again.
        self.model.check(str(self.check.stringValue()))

    def close(self) -> None:
        self.window.close()

    def closed(self) -> None:
        self.shown = False
        self.key.setStringValue_("")  # Keep the key's text only while the window shows.
        self.check.setStringValue_("")
        self.on_closed()

    def act(self, where: str, work: Callable[[], object]) -> None:
        logs.guarded(where, work)


class RestoreWindow:
    """The restore window, with a field for the recovery key and Start Over, Quit and Restore buttons."""

    def __init__(self, model: RestoreModel) -> None:
        self.model = model
        model.changed = self.refresh
        self.target = SBRecoveryTarget.alloc().init()
        self.target.view = self
        self.window = _window(RESTORE_TITLE, self.target)
        self.field = AppKit.NSSecureTextField.alloc().init()  # Turns on Secure Event Input while the key is typed.
        _monospaced(self.field)
        self.field.setPlaceholderString_(KEY_PLACEHOLDER)
        self.field.setAccessibilityLabel_("Recovery key")
        self.line = design.label("", Style.CALLOUT, wrapping=True)
        self.line.setTextColor_(design.color(design.SIGNAL))
        t = self.target
        self.quit = design.button("Quit", t, "quit:", "q")
        self.quit.setKeyEquivalentModifierMask_(AppKit.NSEventModifierFlagCommand)  # Cmd-Q, never a bare q.
        self.start_over = design.button("Start Over…", t, "startOver:")
        _fill(
            self.window,
            [
                design.label(RESTORE_HEADING, Style.LARGE_TITLE),
                design.label(RESTORE_BODY, secondary=True, wrapping=True),
                self.field,
                self.line,
                design.label(START_OVER_LINE, Style.CALLOUT, secondary=True, wrapping=True),
                _button_row([self.start_over], [self.quit, _primary("Restore", t, "restore:")]),
            ],
        )
        self.refresh()

    def show(self) -> None:
        self.window.center()
        AppKit.NSApp().activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)
        self.window.makeFirstResponder_(self.field)

    def refresh(self) -> None:
        self.line.setStringValue_(self.model.line)
        self.line.setHidden_(not self.model.line)

    def submit(self) -> None:
        self.model.submit(str(self.field.stringValue()))

    def close(self) -> None:
        self.window.close()

    def closed(self) -> None:
        self.field.setStringValue_("")

    def act(self, where: str, work: Callable[[], object]) -> None:
        logs.guarded(where, work)
