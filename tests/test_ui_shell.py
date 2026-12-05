from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, override

import AppKit
import Foundation
import pytest
import Quartz

from secretarybird.macos import runloop, timers
from secretarybird.ui import design
from secretarybird.ui import shell as ui_shell
from secretarybird.ui.shell import (
    HISTORY,
    HOME,
    PAGES,
    PERMISSIONS,
    SETTINGS,
    Actions,
    Banner,
    Page,
    Shell,
    ShellModel,
    Status,
)
from tests import support
from tools.demo import ui as ui_demo

if TYPE_CHECKING:
    from pathlib import Path


_files = support.only_tmp_files
SCREEN_S = 0.5  # How long an on-screen test keeps the window up.
CLOSE_LIMIT_S = 1.0  # A closed window is off screen within this time.


@dataclass
class StandInPage(Page):
    title: str = "stand-in"
    searchable: bool = True
    can_add: bool = True
    can_fix: bool = False
    calls: list[str] = field(default_factory=list)
    fail: bool = False
    _view: Any = None

    @override
    def view(self) -> Any:
        if self._view is None:
            self._view = design.label(self.title)
        return self._view

    @override
    def subtitle(self) -> str:
        return f"3 {self.title}s"

    @override
    def shown(self, *, focus: bool) -> None:
        self.calls.append(f"shown focus={focus}")

    @override
    def hidden(self) -> None:
        self.calls.append("hidden")

    @override
    def search(self, text: str) -> None:
        self.calls.append(f"search {text}")

    @override
    def add(self) -> None:
        if self.fail:
            raise ValueError("SENTINEL dictated words")
        self.calls.append("add")

    @override
    def add_to_dictionary(self) -> None:
        self.calls.append("add to dictionary")


@dataclass
class Stand:
    shell: Shell
    pages: dict[str, Any]
    log: support.Logged
    said: list[str]


def stand_in_shell(**pages: Page) -> Stand:
    made = pages or {
        HISTORY.name: StandInPage("dictation", can_add=False, can_fix=True),
        "dictionary": StandInPage("term"),
        SETTINGS.name: StandInPage("setting", searchable=False, can_add=False),
    }
    said: list[str] = []
    actions = Actions(
        relaunch=lambda: said.append("relaunch") or "",
        open_log=lambda: said.append("open log") or "no log here",
        show_log=lambda: said.append("show log") or "no log yet",
        closed=lambda: said.append("closed"),
        about=lambda: said.append("about"),
    )
    log = support.Logged()
    shell = Shell({name: (lambda _s, p=page: p) for name, page in made.items()}, actions)
    return Stand(shell, made, log, said)


def test_the_users_open_shows_home_unless_it_names_a_page() -> None:
    model = ShellModel()
    assert model.current == HOME.name
    assert model.open_by_user() is HOME
    assert model.open_by_user("settings") is SETTINGS
    assert model.open_by_user(HISTORY.name) is HISTORY


def test_an_automatic_open_goes_to_the_page_it_names_never_to_home_by_default() -> None:
    model = ShellModel()
    assert model.open_automatically(PERMISSIONS.name) is PERMISSIONS
    assert model.current == PERMISSIONS.name


def test_an_automatic_open_never_shows_history() -> None:
    model = ShellModel()
    with pytest.raises(ValueError, match="never shows History"):
        model.open_automatically(HISTORY.name)
    assert model.open_automatically(PERMISSIONS.name) is PERMISSIONS
    with pytest.raises(ValueError, match="no page named inbox"):
        model.open_automatically("inbox")


def test_the_pages_are_five_in_a_fixed_order_with_symbols_that_exist() -> None:
    assert [s.title for s in PAGES] == ["Home", "History", "Dictionary", "Settings", "Permissions"]
    for slot in PAGES:
        design.symbol(slot.symbol, slot.title)
    for name in (ui_shell.ATTENTION_SYMBOL, ui_shell.BANNER_SYMBOL, ui_shell.STATUS_SYMBOL, ui_shell.ADD_SYMBOL):
        design.symbol(name, name)


def test_a_factory_for_an_unknown_page_is_refused() -> None:
    with pytest.raises(ValueError, match="no page slot for inbox"):
        Shell({"inbox": lambda _s: StandInPage()}, Actions(lambda: "", lambda: ""))


def test_the_window_is_built_offscreen_as_the_design_says() -> None:
    stand = stand_in_shell()
    stand.shell.prepare(HISTORY.name)
    window = stand.shell.window
    assert not window.isVisible()
    assert not window.isRestorable()
    assert window.styleMask() & AppKit.NSWindowStyleMaskFullSizeContentView
    assert window.toolbarStyle() == AppKit.NSWindowToolbarStyleUnified
    assert tuple(window.contentMinSize()) == ui_shell.WINDOW_MIN
    assert (window.title(), window.subtitle()) == ("History", "3 dictations")
    assert window.frameAutosaveName() == ""  # No autosave name is given, so nothing is written to the defaults.
    sidebar, content = window.contentViewController().splitViewItems()
    assert sidebar.behavior() == AppKit.NSSplitViewItemBehaviorSidebar
    assert sidebar.canCollapseFromWindowResize()
    assert (sidebar.minimumThickness(), sidebar.maximumThickness()) == (
        ui_shell.SIDEBAR_MIN_PT,
        ui_shell.SIDEBAR_MAX_PT,
    )
    assert content.minimumThickness() == ui_shell.CONTENT_MIN_PT


def views_under(view: Any, *, skip_rows: bool = False) -> list[Any]:
    """Return the view and all views under it. `skip_rows` leaves out table row views."""
    found = [view]
    for sub in view.subviews():
        if not (skip_rows and sub.isKindOfClass_(AppKit.NSTableRowView)):
            found.extend(views_under(sub, skip_rows=skip_rows))
    return found


def test_the_sidebar_is_a_source_list_of_five_pages_with_no_effect_view_of_its_own() -> None:
    stand = stand_in_shell()
    stand.shell.prepare(HISTORY.name)
    table = stand.shell.sidebar_table
    assert table.style() == AppKit.NSTableViewStyleSourceList
    assert table.numberOfRows() == len(PAGES)
    cells = [table.viewAtColumn_row_makeIfNecessary_(0, row, True) for row in range(len(PAGES))]
    assert [c.textField().stringValue() for c in cells] == [s.title for s in PAGES]
    assert [c.imageView().image().accessibilityDescription() for c in cells] == [s.title for s in PAGES]
    assert table.selectedRow() == 1
    sidebar_view = stand.shell.window.contentViewController().splitViewItems()[0].viewController().view()
    assert not [v for v in views_under(sidebar_view, skip_rows=True) if v.isKindOfClass_(AppKit.NSVisualEffectView)]


def test_changing_page_hides_the_old_one_and_the_toolbar_follows_the_new_one() -> None:
    stand = stand_in_shell()
    shell, pages = stand.shell, stand.pages
    shell.prepare(HISTORY.name)
    items = shell.toolbar_items_by_name
    assert (items["search"].isHidden(), items["add"].isHidden()) == (False, True)
    shell.select("dictionary")
    assert pages[HISTORY.name].calls == ["shown focus=False", "hidden"]
    assert pages["dictionary"].calls == ["shown focus=True"]
    assert (items["search"].isHidden(), items["add"].isHidden()) == (False, False)
    shell.select(SETTINGS.name)
    assert (items["search"].isHidden(), items["add"].isHidden()) == (True, True)
    assert shell.window.title() == "Settings"
    assert shell.sidebar_table.selectedRow() == 3


def test_the_search_field_reaches_the_page_and_has_no_saved_searches() -> None:
    stand = stand_in_shell()
    stand.shell.prepare(HISTORY.name)
    field = stand.shell.toolbar_items_by_name["search"].searchField()
    assert field.recentsAutosaveName() is None
    field.setStringValue_("400 IM")
    stand.shell.target.search_(field)
    assert stand.pages[HISTORY.name].calls[-1] == "search 400 IM"


def test_a_page_with_no_factory_shows_its_placeholder() -> None:
    stand = stand_in_shell()
    stand.shell.prepare(PERMISSIONS.name)
    assert isinstance(stand.shell.page(), ui_shell.Placeholder)
    assert stand.shell.shown_page is None  # Built offscreen and never shown, so there is no page to come back to.


def test_a_change_of_display_options_builds_the_open_page_again(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[StandInPage] = []

    def factory(_shell: Shell) -> StandInPage:
        made.append(StandInPage("setting", searchable=False, can_add=False))
        return made[-1]

    shell = Shell({SETTINGS.name: factory}, Actions(relaunch=lambda: "", open_log=lambda: ""))
    shell.prepare(SETTINGS.name)
    first = shell.content_view.subviews()[0]
    monkeypatch.setattr(ui_shell.design, "read_display", lambda: design.Display(increase_contrast=True))
    center = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
    center.postNotificationName_object_(AppKit.NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification, None)
    assert len(made) == 2  # The page was made again and builds its views with the new options.
    assert shell.display.increase_contrast
    assert shell.content_view.subviews()[0] is not first
    shell.close()


def status_parts(shell: Shell) -> dict[str, Any]:
    return shell._status_parts


def test_the_status_line_shows_only_when_something_needs_the_user() -> None:
    stand = stand_in_shell()
    shell = stand.shell
    shell.prepare(HISTORY.name)
    parts = status_parts(shell)
    shell.set_status(Status.READY)
    assert shell._status.isHidden()
    shell.set_status(Status.PAUSED)
    assert shell._status.isHidden()
    shell.set_status(Status.NOT_RUNNING)
    assert not shell._status.isHidden()
    assert str(parts["words"].stringValue()) == "Not running"
    assert parts["words"].accessibilityRole() == AppKit.NSAccessibilityStaticTextRole
    assert str(parts["words"].accessibilityLabel()) == "Status: Not running"
    assert parts["dot"].image().accessibilityDescription() == "Not running"
    assert not parts["dot"].isAccessibilityElement()
    assert parts["words"].textColor() == AppKit.NSColor.labelColor()  # The dot carries the colour.
    shell.set_status(Status.DOWNLOADING, "1.2 of 2.5 GB")
    assert (str(parts["words"].stringValue()), str(parts["detail"].stringValue())) == (
        "Downloading the speech model",
        "1.2 of 2.5 GB",
    )
    assert str(parts["words"].accessibilityLabel()) == "Status: Downloading the speech model, 1.2 of 2.5 GB"
    assert parts["link"].isHidden()


@pytest.mark.parametrize("status", list(Status))
def test_every_status_fits_in_two_lines_at_the_narrowest_sidebar(status: Status) -> None:
    shell = stand_in_shell().shell
    shell.prepare(HISTORY.name)
    shell.set_status(status, "1.2 of 2.5 GB" if status is Status.DOWNLOADING else "")
    shell.set_attention(PERMISSIONS.name, on=True)
    shell.window.contentViewController().splitView().setPosition_ofDividerAtIndex_(ui_shell.SIDEBAR_MIN_PT, 0)
    shell.window.contentView().layoutSubtreeIfNeeded()
    words = status_parts(shell)["words"]
    line = words.font().boundingRectForFont().size.height
    assert words.frame().size.height <= 2 * line + 2
    assert words.cell().cellSizeForBounds_(((0, 0), (words.frame().size.width, 1000))).height <= 2 * line + 2
    shell.close()


@pytest.mark.parametrize("attention", [False, True])
def test_the_selected_rows_label_keeps_the_system_label_colour_with_or_without_attention(attention: bool) -> None:
    """Check that only the symbol takes SIGNAL."""
    stand = stand_in_shell()
    shell = stand.shell
    shell.prepare(HISTORY.name)
    shell.select(PERMISSIONS.name)
    shell.set_attention(PERMISSIONS.name, on=attention)
    table = shell.sidebar_table
    assert table.selectedRow() == 4
    cell = table.viewAtColumn_row_makeIfNecessary_(0, 4, True)
    label = cell.textField()
    assert (str(label.stringValue()), label.isHidden(), label.alphaValue()) == ("Permissions", False, 1.0)
    assert label.textColor() == AppKit.NSColor.labelColor()
    shell.close()


def test_attention_on_a_page_swaps_its_symbol_and_the_status_links_to_it() -> None:
    stand = stand_in_shell()
    shell = stand.shell
    shell.prepare(HISTORY.name)
    shell.set_attention(PERMISSIONS.name, on=True)
    cell = shell.sidebar_table.viewAtColumn_row_makeIfNecessary_(0, 4, True)
    assert cell.imageView().image().accessibilityDescription() == "Permissions"
    assert shell.model.symbol(PERMISSIONS) == ui_shell.ATTENTION_SYMBOL
    assert cell.accessibilityLabel() == "Permissions, needs attention"
    shell.set_status(Status.READY)
    parts = status_parts(shell)
    assert not shell._status.isHidden()
    assert str(parts["words"].stringValue()) == ui_shell.GRANT_OFF
    assert not parts["link"].isHidden()
    parts["link"].performClick_(None)
    assert shell.model.current == PERMISSIONS.name
    shell.set_attention(PERMISSIONS.name, on=False)
    assert shell._status.isHidden()
    shell.set_attention(PERMISSIONS.name, on=False)
    assert shell.model.symbol(PERMISSIONS) == PERMISSIONS.symbol


def banner_accessories(shell: Shell) -> list[Any]:
    if ui_shell.SPLIT_ACCESSORY is None:
        return list(shell.window.titlebarAccessoryViewControllers())
    return list(shell.window.contentViewController().splitViewItems()[1].topAlignedAccessoryViewControllers())


def accessory_texts(shell: Shell) -> list[str]:
    found: list[str] = []
    for accessory in banner_accessories(shell):
        found += [str(v.stringValue()) for v in views_under(accessory.view()) if v.isKindOfClass_(AppKit.NSTextField)]
        found += [str(v.title()) for v in views_under(accessory.view()) if v.isKindOfClass_(AppKit.NSButton)]
    return found


@pytest.mark.parametrize("split", [True, False], ids=["macos26", "macos14"])
def test_the_banner_shows_the_cause_the_remedy_and_its_button_and_goes(
    monkeypatch: pytest.MonkeyPatch, *, split: bool
) -> None:
    if split and ui_shell.SPLIT_ACCESSORY is None:
        pytest.skip("macOS 26 only")
    if not split:
        monkeypatch.setattr(ui_shell, "SPLIT_ACCESSORY", None)
    stand = stand_in_shell()
    shell = stand.shell
    shell.prepare(SETTINGS.name)
    pressed: list[str] = []
    shell.show_banner(
        Banner(
            "Secretarybird is already running in a terminal.",
            "Stop it with Ctrl-C.",
            "Relaunch",
            lambda: pressed.append("x"),
        )
    )
    assert accessory_texts(shell) == [
        "Secretarybird is already running in a terminal.",
        "Stop it with Ctrl-C.",
        "Relaunch",
    ]
    [accessory] = banner_accessories(shell)
    [button] = [v for v in views_under(accessory.view()) if v.isKindOfClass_(AppKit.NSButton)]
    button.performClick_(None)
    assert pressed == ["x"]
    if not split:
        assert accessory.view().frame().size.height > 0  # The title bar sizes to the frame.
    shell.show_banner(Banner("The model is missing.", "Run pixi run check."))
    assert accessory_texts(shell) == ["The model is missing.", "Run pixi run check."]
    [accessory] = banner_accessories(shell)
    icons = [v for v in views_under(accessory.view()) if v.isKindOfClass_(AppKit.NSImageView)]
    assert [str(i.image().accessibilityDescription()) for i in icons] == ["The model is missing."]  # Not "Not running".
    shell.hide_banner()
    assert accessory_texts(shell) == []


def test_a_banner_is_said_to_voiceover_since_it_opens_without_focus(monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []
    monkeypatch.setattr(design, "announce", lambda _view, text: said.append(text))
    stand = stand_in_shell()
    stand.shell.prepare(SETTINGS.name)
    stand.shell.show_banner(Banner("The model is missing.", "Download it from Set Up."))
    assert said == ["The model is missing. Download it from Set Up."]


def test_relaunch_and_open_log_say_why_not_in_the_banner() -> None:
    stand = stand_in_shell()
    stand.shell.prepare(SETTINGS.name)
    stand.shell.relaunch()
    assert accessory_texts(stand.shell) == []
    stand.shell.open_log()
    assert stand.said == ["relaunch", "open log"]
    assert accessory_texts(stand.shell) == ["The log could not be opened.", "no log here"]
    stand.shell.show_log()
    assert accessory_texts(stand.shell) == ["The log could not be shown.", "no log yet"]


def test_an_error_in_a_page_is_logged_by_type_and_never_raised_into_appkit() -> None:
    stand = stand_in_shell(dictionary=StandInPage("term", fail=True))
    stand.shell.prepare("dictionary")
    stand.shell.target.newTerm_(None)
    assert stand.log.lines == [("error", "ui.error", {"where": "menu.new_term", "error_type": "ValueError"})]
    assert "SENTINEL" not in repr(stand.log.lines)


def test_closing_the_window_hides_the_page_and_tells_the_app() -> None:
    stand = stand_in_shell()
    stand.shell.prepare(HISTORY.name)
    stand.shell.close()
    assert stand.pages[HISTORY.name].calls[-1] == "hidden"
    assert stand.said == ["closed"]


def items(bar: Any) -> dict[tuple[str, str], Any]:
    found = {}
    for top in bar.itemArray():
        for item in top.submenu().itemArray():
            if not item.isSeparatorItem():
                found[top.title(), item.title()] = item
    return found


COMMAND = 1 << 20  # NSEventModifierFlagCommand


MAIN_MENU = [  # Each entry is (menu, title, action, key, mask).
    ("Secretarybird", "About Secretarybird", "showAbout:", "", COMMAND),
    ("Secretarybird", "Settings…", "showSettings:", ",", COMMAND),
    ("Secretarybird", "Relaunch Secretarybird", "relaunch:", "", COMMAND),
    ("Secretarybird", "Hide Secretarybird", "hide:", "h", COMMAND),
    ("Secretarybird", "Hide Others", "hideOtherApplications:", "h", COMMAND | 1 << 19),
    ("Secretarybird", "Quit Secretarybird", "terminate:", "q", COMMAND),
    ("File", "New Term", "newTerm:", "n", COMMAND),
    ("File", "Close Window", "performClose:", "w", COMMAND),
    ("Edit", "Undo", "undo:", "z", COMMAND),
    ("Edit", "Redo", "redo:", "z", COMMAND | 1 << 17),
    ("Edit", "Cut", "cut:", "x", COMMAND),
    ("Edit", "Copy", "copy:", "c", COMMAND),
    ("Edit", "Paste", "paste:", "v", COMMAND),
    ("Edit", "Select All", "selectAll:", "a", COMMAND),
    ("Edit", "Add to Dictionary…", "addToDictionary:", "d", COMMAND),
    ("Edit", "Find", "focusSearch:", "f", COMMAND),
    ("View", "Home", "showPage:", "1", COMMAND),
    ("View", "History", "showPage:", "2", COMMAND),
    ("View", "Dictionary", "showPage:", "3", COMMAND),
    ("View", "Settings", "showPage:", "4", COMMAND),
    ("View", "Permissions", "showPage:", "5", COMMAND),
    ("View", "Show Sidebar", "toggleSidebar:", "s", COMMAND | 1 << 18),
    ("Window", "Minimize", "performMiniaturize:", "m", COMMAND),
    ("Window", "Zoom", "performZoom:", "", COMMAND),
    ("Help", "Open Log", "openLog:", "", COMMAND),
    ("Help", "Show Log in Finder", "showLog:", "", COMMAND),
]


def test_the_main_menu_has_each_item_with_its_key() -> None:
    found = items(ui_shell.main_menu(stand_in_shell().shell.target))
    for menu, title, action, key, mask in MAIN_MENU:
        item = found[menu, title]
        assert (str(item.action()), str(item.keyEquivalent())) == (action, key), title
        if key:
            assert item.keyEquivalentModifierMask() == mask, title


def test_about_comes_first_in_the_app_menu_and_shows_the_about_panel() -> None:
    stand = stand_in_shell()
    app_menu = ui_shell.menu_named(ui_shell.main_menu(stand.shell.target), "Secretarybird")
    about = app_menu.itemAtIndex_(0)
    assert str(about.title()) == "About Secretarybird"
    assert app_menu.itemAtIndex_(1).isSeparatorItem()
    AppKit.NSApp().sendAction_to_from_(about.action(), about.target(), about)
    assert stand.said == ["about"]


def key_event(characters: str, flags: int = COMMAND) -> Any:  # Returns an NSEvent that is never posted.
    return AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(  # noqa: E501
        AppKit.NSEventTypeKeyDown,
        (0, 0),
        flags,
        0,
        0,
        None,
        characters,
        characters,
        False,  # Not a repeat.
        0,
    )


def test_each_key_equivalent_reaches_its_action() -> None:
    stand = stand_in_shell()
    shell, pages = stand.shell, stand.pages
    shell.prepare(HISTORY.name)
    bar = ui_shell.main_menu(shell.target)
    assert bar.performKeyEquivalent_(key_event("3"))
    assert shell.model.current == "dictionary"
    assert bar.performKeyEquivalent_(key_event("n"))
    assert pages["dictionary"].calls[-1] == "add"
    assert bar.performKeyEquivalent_(key_event(","))
    assert shell.model.current == SETTINGS.name
    bar.performKeyEquivalent_(key_event("n"))  # Settings adds nothing, because the item is disabled there.
    assert "add" not in pages[SETTINGS.name].calls
    assert pages["dictionary"].calls.count("add") == 1
    assert bar.performKeyEquivalent_(key_event("2"))
    assert bar.performKeyEquivalent_(key_event("d"))
    assert pages[HISTORY.name].calls[-1] == "add to dictionary"
    assert bar.performKeyEquivalent_(key_event("5"))
    assert shell.model.current == PERMISSIONS.name
    assert bar.performKeyEquivalent_(key_event("1"))
    assert shell.model.current == HOME.name


def test_after_fires_while_a_menu_tracks() -> None:
    # In the running app, AppKit adds the event tracking mode to the main run loop's common modes. Tests may have
    # no NSApplication or window server (as in CI), so add it here the same way.
    Foundation.CFRunLoopAddCommonMode(Foundation.CFRunLoopGetMain(), AppKit.NSEventTrackingRunLoopMode)
    fired: list[str] = []
    timers.after(0.01, lambda: fired.append("fired"))
    # Earlier UI tests leave deferred AppKit work on the run loop. The first turn can spend longer than the
    # deadline on that work without reaching the timer, so the loop always gets a few turns before the deadline counts.
    deadline, turns = time.monotonic() + 10.0, 0
    while not fired and (turns < 5 or time.monotonic() < deadline):  # A menu runs the loop in this mode.
        turns += 1
        AppKit.NSRunLoop.currentRunLoop().runMode_beforeDate_(
            AppKit.NSEventTrackingRunLoopMode, AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.05)
        )
    assert fired == ["fired"]


@pytest.mark.parametrize("page", ["sample", "home", "history", "dictionary", "settings", "permissions"])
def test_the_self_test_measures_each_page_without_a_window_on_screen(page: str, tmp_path: Path) -> None:
    out = tmp_path / "self-test.json"
    assert ui_demo.main(["--page", page, "--self-test", str(out)]) == 0
    report = json.loads(out.read_text())
    assert report["on_screen"] is False
    assert report["seconds"] < ui_demo.SELF_TEST_LIMIT_S
    assert report["sidebar_row_pt"] > 0
    assert report["sidebar_width_pt"] >= ui_shell.SIDEBAR_PT
    assert set(report["controls"]) >= {"push_regular", "push_large", "push_extra_large", "glass_regular"}


def on_screen_windows() -> list[dict[str, Any]]:
    listed = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
    return [dict(w) for w in listed if w[Quartz.kCGWindowOwnerPID] == os.getpid()]


def window_numbers() -> set[int]:
    return {w[Quartz.kCGWindowNumber] for w in on_screen_windows()}


def run_for(seconds: float) -> None:
    end = time.monotonic() + seconds
    runloop.run_main_loop(lambda: time.monotonic() >= end)


AUTOMATIC_OPEN = """
import json
import AppKit
import Foundation
from secretarybird.macos import runloop
from tests import support
from tests.test_ui_shell import CLOSE_LIMIT_S, SCREEN_S, SETTINGS, run_for, stand_in_shell, window_numbers
runloop.use_accessory_policy()
shell = stand_in_shell().shell
shell.show_automatically(SETTINGS.name)
number = shell.window.windowNumber()
seen = {"listed": support.wait_until(lambda: number in window_numbers(), SCREEN_S, run=run_for)}
run_for(SCREEN_S)  # long enough for an activation to show, if the open asked for one
seen |= {"open": shell.is_open, "active": bool(AppKit.NSApp().isActive()), "page": shell.model.current}
shell.close()
seen["gone"] = support.wait_until(lambda: number not in window_numbers(), CLOSE_LIMIT_S, run=run_for)
seen["closed"] = not shell.is_open
print(json.dumps(seen))
"""


@support.screen
def test_an_automatic_open_comes_to_the_front_without_focus_and_closes() -> None:
    """Run in its own process, so no earlier test leaves this app active."""
    done = subprocess.run(
        [sys.executable, "-c", AUTOMATIC_OPEN], cwd=support.REPO, capture_output=True, text=True, check=True
    )
    seen = json.loads(done.stdout.splitlines()[-1])
    assert seen == {"listed": True, "open": True, "active": False, "page": SETTINGS.name, "gone": True, "closed": True}


@support.screen
def test_the_users_open_makes_the_window_key_and_select_all_reaches_a_focused_field() -> None:
    runloop.use_accessory_policy()
    stand = stand_in_shell(history=ui_demo.SamplePage())
    shell = stand.shell
    bar = shell.install_menu()
    try:
        shell.show(HISTORY.name)
        run_for(SCREEN_S)
        page = shell.page()
        assert isinstance(page, ui_demo.SamplePage)
        page.field.setStringValue_("select me")
        assert shell.window.makeFirstResponder_(page.field)
        assert bar.performKeyEquivalent_(key_event("a", COMMAND))
        editor = page.field.currentEditor()
        assert editor is not None
        assert tuple(editor.selectedRange()) == (0, len("select me"))
    finally:
        shell.close()
        AppKit.NSApp().hide_(None)  # Hand the focus back to the app the user was in.
    run_for(0.1)
    assert not shell.is_open
