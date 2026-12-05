"""Show one page in the main window's shell on stand-in data in a temporary folder.

Usage: pixi run demo -- --page <name> [--seconds N] [--self-test OUT.json]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, override

import AppKit

from secretarybird.macos import runloop
from secretarybird.ui import design
from secretarybird.ui import shell as ui_shell
from secretarybird.ui.shell import Actions, Page, PageFactory, Shell
from tools.demo import dictionary, history, home, permissions, settings

if TYPE_CHECKING:
    from collections.abc import Callable


SAMPLE = "sample"
SAMPLE_ROWS = 500
SAMPLE_SLOT = ui_shell.HISTORY.name
SELF_TEST_LIMIT_S = 10.0
MEASURED_TITLE = "Continue"
CONTROL_SIZES = {
    "regular": "NSControlSizeRegular",
    "large": "NSControlSizeLarge",
    "extra_large": "NSControlSizeExtraLarge",
}
BEZELS = {"push": "NSBezelStylePush", "glass": "NSBezelStyleGlass"}


class SamplePage(Page):
    """Show made-up dictations in a list, with a text field above them and search over them."""

    searchable = True

    def __init__(self, rows: int = SAMPLE_ROWS) -> None:
        self.all = [f"Stand-in dictation {n}: the quick brown fox jumps over the lazy dog." for n in range(rows)]
        self.rows = list(self.all)
        self.table: Any = None
        self.field: Any = None
        self._source: Any = None
        self._view: Any = None

    @override
    def view(self) -> Any:  # Returns an NSView.
        if self._view is not None:
            return self._view
        self.field = AppKit.NSTextField.textFieldWithString_("")
        self.field.setPlaceholderString_("Type here")
        table = AppKit.NSTableView.alloc().init()
        table.setStyle_(AppKit.NSTableViewStyleInset)
        table.setRowHeight_(design.ROW_HISTORY_PT)
        table.setHeaderView_(None)
        table.addTableColumn_(AppKit.NSTableColumn.alloc().initWithIdentifier_("text"))
        self._source = SBSampleSource.alloc().init()
        self._source.page = self
        table.setDataSource_(self._source)
        table.setDelegate_(self._source)
        scroll = AppKit.NSScrollView.alloc().init()
        scroll.setDocumentView_(table)
        scroll.setHasVerticalScroller_(True)
        self.table = table
        stack = design.vertical([self.field, scroll], spacing=design.SPACE_M)
        stack.setEdgeInsets_(AppKit.NSEdgeInsets(design.MARGIN, design.MARGIN, design.MARGIN, design.MARGIN))
        for view in (self.field, scroll):
            view.setTranslatesAutoresizingMaskIntoConstraints_(False)
            view.widthAnchor().constraintEqualToAnchor_constant_(stack.widthAnchor(), -2 * design.MARGIN).setActive_(
                True
            )
        self._view = stack
        return stack

    @override
    def subtitle(self) -> str:
        return f"{len(self.rows)} stand-in dictations"

    @override
    def search(self, text: str) -> None:
        needle = text.casefold()
        self.rows = [row for row in self.all if needle in row.casefold()]
        if self.table is not None:
            self.table.reloadData()


class SBSampleSource(AppKit.NSObject):
    page: SamplePage

    def numberOfRowsInTableView_(self, _table: object) -> int:
        return len(self.page.rows)

    def tableView_viewForTableColumn_row_(self, table: Any, _column: object, row: int) -> Any:
        cell = table.makeViewWithIdentifier_owner_("row", None)
        if cell is None:
            cell = design.label("", wrapping=True)
            cell.setIdentifier_("row")
        cell.setStringValue_(self.page.rows[row])
        return cell


PAGES: dict[str, Callable[[Path], PageFactory]] = {
    "home": home.demo_page,
    "history": history.demo_page,
    "dictionary": dictionary.demo_page,
    "settings": settings.demo_page,
    "permissions": permissions.demo_page,
}


def factory_for(name: str, folder: Path) -> tuple[str, PageFactory]:
    if name == SAMPLE:
        return SAMPLE_SLOT, lambda _shell: SamplePage()
    ui_shell.ShellModel.slot(name)  # Fails on an unknown page and names the known pages.
    return name, PAGES[name](folder)


def stand_in_actions(ended: Callable[[], None]) -> Actions:
    return Actions(
        relaunch=lambda: "the demo does not relaunch",
        open_log=lambda: "the demo has no log",
        closed=ended,
    )


def make_shell(name: str, folder: Path, ended: Callable[[], None] = lambda: None) -> tuple[Shell, str]:
    slot, factory = factory_for(name, folder)
    shell = Shell({slot: factory}, stand_in_actions(ended))
    shell.install_menu()
    return shell, slot


def size_of(view: Any) -> list[float]:  # `view` is an NSView.
    size = view.fittingSize()
    return [round(float(size.width), 1), round(float(size.height), 1)]


def control_sizes() -> dict[str, Any]:
    """Return a button's fitting size and the height of its alignment insets, for each size and bezel."""
    out: dict[str, Any] = {}
    for bezel, bezel_name in BEZELS.items():
        for size, size_name in CONTROL_SIZES.items():
            button = AppKit.NSButton.buttonWithTitle_target_action_(MEASURED_TITLE, None, None)
            button.setBezelStyle_(getattr(AppKit, bezel_name))
            button.setControlSize_(getattr(AppKit, size_name))
            insets = button.alignmentRectInsets()
            out[f"{bezel}_{size}"] = [*size_of(button), round(float(insets.top + insets.bottom), 1)]
    switch = AppKit.NSSwitch.alloc().init()
    out["switch"] = size_of(switch)
    popup = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(((0, 0), (0, 0)), False)
    popup.addItemWithTitle_("Right Option")
    out["popup_regular"] = size_of(popup)
    return out


def measure(shell: Shell) -> dict[str, Any]:
    """Return the shell's sizes after a layout, off screen."""
    window = shell.window
    window.contentView().layoutSubtreeIfNeeded()
    frame, layout = window.frame(), window.contentLayoutRect()
    sidebar = shell.sidebar_table
    sidebar.layoutSubtreeIfNeeded()
    board = AppKit.NSPasteboard.generalPasteboard()
    access = board.accessBehavior() if board.respondsToSelector_(b"accessBehavior") else None
    return {
        "bundle": str(runloop.own_app_path() or ""),
        "python": sys.executable,
        "window": [float(frame.size.width), float(frame.size.height)],
        "titlebar_and_toolbar_pt": round(float(frame.size.height - layout.size.height), 1),
        "sidebar_row_pt": round(float(sidebar.rectOfRow_(0).size.height), 1),
        "sidebar_row_style": int(sidebar.effectiveRowSizeStyle()),
        "sidebar_width_pt": round(float(sidebar.enclosingScrollView().frame().size.width), 1),
        "content_safe_area_top_pt": round(float(shell.content_view.safeAreaInsets().top), 1),
        "page_fitting": size_of(shell.page().view()),
        "controls": control_sizes(),
        "pasteboard_access_behavior": None if access is None else int(access),
        "display": vars(design.read_display()),
    }


def self_test(name: str, out: Path) -> int:
    started = time.monotonic()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        shell, slot = make_shell(name, Path(folder))
        shell.prepare(slot)
        report = measure(shell) | {"on_screen": bool(shell.window.isVisible())}
        shell.window.close()
    report["seconds"] = round(time.monotonic() - started, 3)
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"ui_demo self-test: {out}")
    return 0 if report["seconds"] < SELF_TEST_LIMIT_S and not report["on_screen"] else 1


def run(name: str, seconds: float) -> int:
    ended = [False]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        shell, slot = make_shell(name, Path(folder), lambda: ended.__setitem__(0, True))
        shell.show(slot, activate=False)
        end = time.monotonic() + seconds
        print(f"ui_demo: the {name} page is open; close the window or press Ctrl-C to end it")
        try:
            runloop.run_main_loop(lambda: ended[0] or time.monotonic() >= end)
        except KeyboardInterrupt:
            pass
        finally:
            shell.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m secretarybird.ui.demo", description=__doc__.splitlines()[0])
    parser.add_argument(
        "--page", required=True, help=f"a page name ({', '.join(s.name for s in ui_shell.PAGES)}) or {SAMPLE}"
    )
    parser.add_argument("--seconds", type=float, default=math.inf, help="close the window after this many seconds")
    parser.add_argument("--self-test", type=Path, metavar="OUT.json", help="measure without showing, write OUT.json")
    args = parser.parse_args(argv)
    if runloop.own_app_path() is None:
        runloop.use_accessory_policy()  # Run with no Dock icon.
    else:
        AppKit.NSApplication.sharedApplication()
    if args.self_test is not None:
        return self_test(args.page, args.self_test)
    return run(args.page, args.seconds)


if __name__ == "__main__":
    sys.exit(main())
