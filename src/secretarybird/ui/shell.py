"""The main window: sidebar, toolbar, pages, banner, and the main menu. Main thread only."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, override

import AppKit
import Foundation

from secretarybird import keys, logs
from secretarybird.ui import design
from secretarybird.ui.design import MARGIN, SPACE_S, SPACE_XS, Style

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


APP_NAME = design.APP_NAME
WINDOW_SIZE = (960.0, 640.0)
SIDEBAR_PT = 200.0
SIDEBAR_MIN_PT = 180.0
SIDEBAR_MAX_PT = 220.0
CONTENT_MIN_PT = 660.0  # fits Home's three tiles side by side
WINDOW_MIN = (SIDEBAR_MAX_PT + CONTENT_MIN_PT, 520.0)  # the widest sidebar beside the narrowest content
SIDEBAR_FRACTION = SIDEBAR_PT / WINDOW_SIZE[0]
TOOLBAR_ID = "SecretarybirdMainToolbar"
SEARCH_ITEM = "search"
ADD_ITEM = "add"
SEARCH_PLACEHOLDER = "Search"
ADD_SYMBOL = "plus"
ATTENTION_SYMBOL = "exclamationmark.shield"
BANNER_SYMBOL = "exclamationmark.triangle"
STATUS_SYMBOL = "circle.fill"
STATUS_LINES = 2
PAGE_KEYS = ("1", "2", "3", "4", "5")  # with Command, in sidebar order
SPLIT_ACCESSORY = getattr(AppKit, "NSSplitViewItemAccessoryViewController", None)  # macOS 26 only


@dataclass(frozen=True)
class PageSlot:
    name: str  # also state.json's `return_page`
    title: str
    symbol: str


HOME = PageSlot("home", "Home", "house")
HISTORY = PageSlot("history", "History", "clock.arrow.circlepath")
DICTIONARY = PageSlot("dictionary", "Dictionary", "character.book.closed")
SETTINGS = PageSlot("settings", "Settings", "gearshape")
PERMISSIONS = PageSlot("permissions", "Permissions", "lock.shield")
PAGES = (HOME, HISTORY, DICTIONARY, SETTINGS, PERMISSIONS)  # fixed order


class Status(StrEnum):
    """The app's state in words, for the sidebar, Home's subtitle and the menu."""

    READY = "Ready"
    KEYCHAIN = "Waiting for the Keychain…"
    RECOVERY = "Waiting for the recovery key"
    LOADING = "Loading the speech model…"
    MODEL_NEEDED = "Speech model not downloaded"
    DOWNLOADING = "Downloading the speech model"  # progress follows as the detail
    PAUSED = "Paused"
    NOT_RUNNING = "Not running"
    KEY_NOT_HEARD = "Dictation key not heard"


READY_LINE = "Ready. Hold {key} to dictate."
KEY_NOT_HEARD_LINE = "The dictation key is not heard: relaunch, or check Input Monitoring."
QUIET = frozenset({Status.READY, Status.PAUSED})  # the sidebar shows no status line
GRANT_OFF = "A permission is off"
OPEN_PERMISSIONS = "Open Permissions"


class Page:
    """One page of the window, as the shell calls it; the defaults do nothing."""

    searchable = False  # shows the search field; Edit > Find focuses it
    can_add = False  # shows +; File > New Term adds
    can_fix = False  # Edit > Add to Dictionary works

    def view(self) -> Any:
        raise NotImplementedError

    def subtitle(self) -> str:
        """The window's subtitle while the page shows."""
        return ""

    def shown(self, *, focus: bool) -> None:
        """The page became current; `focus` when the user opened it."""

    def hidden(self) -> None:
        """The page left the window: drop dictated text from memory."""

    def search(self, text: str) -> None:
        """The search text changed; "" clears it."""

    def add(self) -> None:
        """The toolbar's + or File > New Term."""

    def add_to_dictionary(self) -> None:
        """Edit > Add to Dictionary..."""


type PageFactory = Callable[[Shell], Page]  # called once, at the page's first show


NOT_BUILT = "This page is not built yet."


class Placeholder(Page):
    """An empty state that says why a page has nothing to show."""

    def __init__(self, slot: PageSlot, line: str = NOT_BUILT) -> None:
        self.slot, self.line = slot, line
        self._view: Any = None

    @override
    def view(self) -> Any:
        if self._view is None:
            self._view = design.empty_state(self.slot.symbol, self.slot.title, self.line)
        return self._view


@dataclass(frozen=True)
class Banner:
    """A cause, a remedy and an optional button, shown above the page."""

    cause: str
    remedy: str
    button: str = ""
    action: Callable[[], object] | None = None


@dataclass
class ShellModel:
    """The shell in plain Python: current page, status, attention and banner."""

    current: str = HOME.name
    status: Status = Status.LOADING
    detail: str = ""  # follows the status after a colon
    attention: set[str] = field(default_factory=set)
    banner: Banner | None = None

    @staticmethod
    def slot(name: str) -> PageSlot:
        found = next((slot for slot in PAGES if slot.name == name), None)
        if found is None:
            raise ValueError(f"no page named {name}; the pages are {', '.join(s.name for s in PAGES)}")
        return found

    def open_by_user(self, name: str | None = None) -> PageSlot:
        """The user's own open: the page asked for, or Home."""
        self.current = self.slot(name or HOME.name).name
        return self.slot(self.current)

    def open_automatically(self, name: str) -> PageSlot:
        """An open nobody asked for: the page that fixes the cause."""
        if name == HISTORY.name:
            raise ValueError("an automatic open never shows History: it shows dictated text")
        self.current = self.slot(name).name
        return self.slot(self.current)

    def symbol(self, slot: PageSlot) -> str:
        return ATTENTION_SYMBOL if slot.name in self.attention else slot.symbol

    def status_line(self) -> str:
        """The status and its detail: "Downloading the speech model: 1.2 of 2.5 GB"."""
        return f"{self.status.value}: {self.detail}" if self.detail else self.status.value


def status_color(status: Status) -> Any:
    return design.status_color(ok=status is Status.READY, signal=status in {Status.NOT_RUNNING, Status.KEY_NOT_HEARD})


@dataclass(frozen=True)
class Actions:
    """What the shell asks of the app; each str result is why it failed, or ""."""

    relaunch: Callable[[], str]
    open_log: Callable[[], str]
    show_log: Callable[[], str] = lambda: ""  # in Finder
    closed: Callable[[], None] = lambda: None
    about: Callable[[], None] = lambda: None


class SBShellTarget(AppKit.NSObject):
    """Menu and toolbar target, window delegate and sidebar data source; forwards to Shell."""

    shell: Shell

    def showPage_(self, sender: Any) -> None:
        self.shell.guard("menu.page", lambda: self.shell.show(PAGES[int(sender.tag())].name))

    def showAbout_(self, _sender: object) -> None:
        self.shell.guard("menu.about", self.shell.actions.about)

    def showSettings_(self, _sender: object) -> None:
        self.shell.guard("menu.settings", lambda: self.shell.show(SETTINGS.name))

    def relaunch_(self, _sender: object) -> None:
        self.shell.guard("menu.relaunch", self.shell.relaunch)

    def openLog_(self, _sender: object) -> None:
        self.shell.guard("menu.open_log", self.shell.open_log)

    def showLog_(self, _sender: object) -> None:
        self.shell.guard("menu.show_log", self.shell.show_log)

    def newTerm_(self, _sender: object) -> None:
        self.shell.guard("menu.new_term", lambda: self.shell.page().add())

    def addToDictionary_(self, _sender: object) -> None:
        self.shell.guard("menu.add_to_dictionary", lambda: self.shell.page().add_to_dictionary())

    def focusSearch_(self, _sender: object) -> None:
        self.shell.guard("menu.find", self.shell.focus_search)

    def search_(self, sender: Any) -> None:  # the search field
        self.shell.guard("toolbar.search", lambda: self.shell.page().search(str(sender.stringValue())))

    def openPermissions_(self, _sender: object) -> None:
        self.shell.guard("sidebar.open_permissions", lambda: self.shell.select(PERMISSIONS.name))

    def bannerClicked_(self, _sender: object) -> None:
        self.shell.guard("banner.button", self.shell.banner_clicked)

    def validateMenuItem_(self, item: Any) -> bool:  # NSMenuValidation
        action = str(item.action())
        page = self.shell.page_if_made()
        if action == "newTerm:":
            return page is not None and page.can_add
        if action == "addToDictionary:":
            return page is not None and page.can_fix
        if action == "focusSearch:":
            return page is not None and page.searchable
        return True

    def displayOptionsChanged_(self, _note: object) -> None:
        self.shell.guard("shell.display_options", self.shell.display_changed)

    def windowWillClose_(self, _note: object) -> None:  # NSWindowDelegate
        self.shell.guard("window.close", self.shell.closed)

    def numberOfRowsInTableView_(self, _table: object) -> int:
        return len(PAGES)

    def tableView_viewForTableColumn_row_(self, table: Any, _column: object, row: int) -> Any:
        return self.shell.sidebar_cell(table, row)

    def tableViewSelectionDidChange_(self, note: Any) -> None:
        row = int(note.object().selectedRow())
        if 0 <= row < len(PAGES):
            self.shell.guard("sidebar.select", lambda: self.shell.sidebar_selected(PAGES[row].name))

    def toolbarDefaultItemIdentifiers_(self, _toolbar: object) -> list[str]:
        return toolbar_items()

    def toolbarAllowedItemIdentifiers_(self, _toolbar: object) -> list[str]:
        return toolbar_items()

    def toolbar_itemForItemIdentifier_willBeInsertedIntoToolbar_(
        self,
        _toolbar: object,
        identifier: str,
        _flag: bool,
    ) -> Any:
        return self.shell.toolbar_item(str(identifier))


def toolbar_items() -> list[str]:
    """Leading to trailing."""
    return [
        AppKit.NSToolbarToggleSidebarItemIdentifier,
        AppKit.NSToolbarSidebarTrackingSeparatorItemIdentifier,
        AppKit.NSToolbarFlexibleSpaceItemIdentifier,
        ADD_ITEM,
        SEARCH_ITEM,
    ]


def _item(title: str, action: str, key: str = "", target: Any = None, mask: int | None = None) -> Any:
    item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
    if target is not None:
        item.setTarget_(target)
    if mask is not None:
        item.setKeyEquivalentModifierMask_(mask)
    return item


def main_menu(target: Any) -> Any:
    """The main menu: Secretarybird, File, Edit, View, Window, Help."""
    command = AppKit.NSEventModifierFlagCommand
    option, shift, control = (
        AppKit.NSEventModifierFlagOption,
        AppKit.NSEventModifierFlagShift,
        AppKit.NSEventModifierFlagControl,
    )
    separator = AppKit.NSMenuItem.separatorItem
    menus = [
        (
            APP_NAME,
            [
                _item(f"About {APP_NAME}", "showAbout:", "", target),
                separator(),
                _item("Settings…", "showSettings:", ",", target),
                _item(f"Relaunch {APP_NAME}", "relaunch:", "", target),
                separator(),
                _item(f"Hide {APP_NAME}", "hide:", "h"),
                _item("Hide Others", "hideOtherApplications:", "h", mask=command | option),
                _item("Show All", "unhideAllApplications:"),
                separator(),
                _item(f"Quit {APP_NAME}", "terminate:", "q"),
            ],
        ),
        (
            "File",
            [_item("New Term", "newTerm:", "n", target), separator(), _item("Close Window", "performClose:", "w")],
        ),
        (
            "Edit",
            [
                _item("Undo", "undo:", "z"),
                _item("Redo", "redo:", "z", mask=command | shift),
                separator(),
                _item("Cut", "cut:", "x"),
                _item("Copy", "copy:", "c"),
                _item("Paste", "paste:", "v"),
                _item("Select All", "selectAll:", "a"),
                separator(),
                _item("Add to Dictionary…", "addToDictionary:", "d", target),
                _item("Find", "focusSearch:", "f", target),
            ],
        ),
        (
            "View",
            [
                *(_item(slot.title, "showPage:", key, target) for slot, key in zip(PAGES, PAGE_KEYS, strict=True)),
                separator(),
                _item("Show Sidebar", "toggleSidebar:", "s", mask=command | control),
            ],
        ),
        ("Window", [_item("Minimize", "performMiniaturize:", "m"), _item("Zoom", "performZoom:")]),
        ("Help", [_item("Open Log", "openLog:", "", target), _item("Show Log in Finder", "showLog:", "", target)]),
    ]
    bar = AppKit.NSMenu.alloc().initWithTitle_("Main Menu")
    for title, items in menus:
        menu = AppKit.NSMenu.alloc().initWithTitle_(title)
        for n, item in enumerate(items):
            if str(item.action()) == "showPage:":
                item.setTag_(n)
            menu.addItem_(item)
        holder = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
        holder.setSubmenu_(menu)
        bar.addItem_(holder)
    return bar


def menu_named(bar: Any, title: str) -> Any:
    return bar.itemWithTitle_(title).submenu()


class Shell:
    """The main window, made on first show; closing hides it."""

    def __init__(
        self,
        factories: Mapping[str, PageFactory],
        actions: Actions,
        *,
        autosave_name: str | None = None,
    ) -> None:
        unknown = sorted(set(factories) - {slot.name for slot in PAGES})
        if unknown:
            raise ValueError(f"no page slot for {', '.join(unknown)}")
        self.factories, self.actions = dict(factories), actions
        self.autosave_name = autosave_name
        self.model = ShellModel()
        self.display = design.read_display()
        self.window: Any = None
        self.target: Any = SBShellTarget.alloc().init()
        self.target.shell = self
        self._pages: dict[str, Page] = {}
        self._shown: str | None = None
        self._sidebar: Any = None
        self._status: Any = None
        self._content: Any = None
        self._content_item: Any = None
        self._split: Any = None
        self._items: dict[str, Any] = {}
        self._banner: Any = None
        self._selecting = False

    def show(self, name: str | None = None, *, activate: bool = True) -> None:
        """The user's own open: the page (or Home), app active and window key."""
        slot = self.model.open_by_user(name)
        self._present(slot, focus=True, activate=activate)

    def show_automatically(self, name: str) -> None:
        """An open nobody asked for: in front, without focus."""
        slot = self.model.open_automatically(name)
        self._present(slot, focus=False, activate=False)

    def set_status(self, status: Status, detail: str = "") -> None:
        self.model.status, self.model.detail = status, detail
        self._draw_status()
        self.refresh_subtitle()  # Home's subtitle is the status

    def set_attention(self, name: str, *, on: bool) -> None:
        """Show or clear the attention shield on a page's sidebar symbol."""
        self.model.slot(name)
        (self.model.attention.add if on else self.model.attention.discard)(name)
        if self._sidebar is not None:
            self._sidebar.reloadData()
            self._select_row(self.model.current)
        self._draw_status()

    def show_banner(self, banner: Banner) -> None:
        self.model.banner = banner
        self._draw_banner()

    def hide_banner(self) -> None:
        self.model.banner = None
        self._draw_banner()

    def remake(self, *names: str) -> None:
        """Make these pages again from their factories."""
        for name in names:
            page = self._pages.pop(name, None)
            if page is not None and self._shown == name:
                page.hidden()
                self._shown = None
                self._switch(name, focus=False)

    def display_changed(self) -> None:
        """Rebuild the open page after a display option changed."""
        self.display = design.read_display()
        if self._shown is not None:
            self.remake(self._shown)
        self._draw_banner()

    def refresh_subtitle(self) -> None:
        if self.window is not None and self._shown is not None:
            self.window.setSubtitle_(self.page().subtitle())

    def close(self) -> None:
        if self.window is not None:
            self.window.close()

    @property
    def is_open(self) -> bool:
        return self.window is not None and bool(self.window.isVisible())

    @property
    def shown_page(self) -> str | None:
        return self.model.current if self.is_open else None

    def page(self) -> Page:
        """The current page, made on first use."""
        name = self.model.current
        if name not in self._pages:
            factory = self.factories.get(name)
            self._pages[name] = factory(self) if factory is not None else Placeholder(self.model.slot(name))
        return self._pages[name]

    def page_if_made(self) -> Page | None:
        return self._pages.get(self.model.current)

    def guard(self, where: str, work: Callable[[], object]) -> bool:
        return logs.guarded(where, work)

    def build(self) -> None:
        """Make the window, offscreen and not shown."""
        if self.window is not None:
            return
        self.display = design.read_display()
        split = AppKit.NSSplitViewController.alloc().init()
        sidebar = AppKit.NSSplitViewItem.sidebarWithViewController_(self._sidebar_controller())
        sidebar.setMinimumThickness_(SIDEBAR_MIN_PT)
        sidebar.setMaximumThickness_(SIDEBAR_MAX_PT)
        sidebar.setPreferredThicknessFraction_(SIDEBAR_FRACTION)
        sidebar.setCanCollapseFromWindowResize_(True)  # narrowing collapses it first
        content_controller = AppKit.NSViewController.alloc().init()
        self._content = AppKit.NSView.alloc().initWithFrame_(((0, 0), (WINDOW_SIZE[0] - SIDEBAR_PT, WINDOW_SIZE[1])))
        content_controller.setView_(self._content)
        content = AppKit.NSSplitViewItem.splitViewItemWithViewController_(content_controller)
        content.setMinimumThickness_(CONTENT_MIN_PT)
        split.addSplitViewItem_(sidebar)
        split.addSplitViewItem_(content)
        self._split, self._content_item = split, content
        style = (
            AppKit.NSWindowStyleMaskTitled
            | AppKit.NSWindowStyleMaskClosable
            | AppKit.NSWindowStyleMaskMiniaturizable
            | AppKit.NSWindowStyleMaskResizable
            | AppKit.NSWindowStyleMaskFullSizeContentView
        )
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), WINDOW_SIZE),
            style,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        window.setContentViewController_(split)
        window.setContentSize_(WINDOW_SIZE)
        window.setContentMinSize_(WINDOW_MIN)
        window.setRestorable_(False)  # the window shows dictated text
        window.setReleasedWhenClosed_(False)  # closed is hidden
        window.setDelegate_(self.target)
        window.setToolbar_(self._toolbar())
        window.setToolbarStyle_(AppKit.NSWindowToolbarStyleUnified)
        window.setTitlebarSeparatorStyle_(AppKit.NSTitlebarSeparatorStyleAutomatic)
        split.splitView().setPosition_ofDividerAtIndex_(SIDEBAR_PT, 0)
        window.center()
        if self.autosave_name is not None:
            window.setFrameAutosaveName_(self.autosave_name)
        self.window = window
        changed = AppKit.NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification
        AppKit.NSWorkspace.sharedWorkspace().notificationCenter().addObserver_selector_name_object_(
            self.target, "displayOptionsChanged:", changed, None
        )
        self._draw_status()
        self._draw_banner()

    def _sidebar_controller(self) -> Any:
        table = AppKit.NSTableView.alloc().init()
        table.setStyle_(AppKit.NSTableViewStyleSourceList)
        table.setRowSizeStyle_(AppKit.NSTableViewRowSizeStyleDefault)  # follows the user's "Sidebar icon size"
        table.setHeaderView_(None)
        column = AppKit.NSTableColumn.alloc().initWithIdentifier_("page")
        table.addTableColumn_(column)
        table.setDataSource_(self.target)
        table.setDelegate_(self.target)
        table.setAccessibilityLabel_("Pages")
        scroll = AppKit.NSScrollView.alloc().init()
        scroll.setDocumentView_(table)
        scroll.setHasVerticalScroller_(True)
        scroll.setDrawsBackground_(False)  # the sidebar's glass shows through
        self._sidebar = table
        status = self._status_view()
        stack = design.vertical([scroll, status], spacing=SPACE_S)
        stack.setEdgeInsets_(AppKit.NSEdgeInsets(0.0, 0.0, SPACE_S, 0.0))
        stack.setAlignment_(AppKit.NSLayoutAttributeLeading)
        stack.setDetachesHiddenViews_(True)
        scroll.setTranslatesAutoresizingMaskIntoConstraints_(False)
        scroll.widthAnchor().constraintEqualToAnchor_(stack.widthAnchor()).setActive_(True)
        status.leadingAnchor().constraintEqualToAnchor_constant_(stack.leadingAnchor(), MARGIN).setActive_(True)
        status.trailingAnchor().constraintLessThanOrEqualToAnchor_constant_(stack.trailingAnchor(), -MARGIN).setActive_(
            True
        )
        controller = AppKit.NSViewController.alloc().init()
        controller.setView_(stack)
        return controller

    def _status_view(self) -> Any:
        """The sidebar status: dot and words, detail, and an Open Permissions link."""
        dot = AppKit.NSImageView.alloc().init()
        words = design.label("", Style.SUBHEADLINE, wrapping=True)
        words.setMaximumNumberOfLines_(STATUS_LINES)
        words.setAccessibilityRole_(AppKit.NSAccessibilityStaticTextRole)
        detail = design.label("", Style.CAPTION, secondary=True)
        link = AppKit.NSButton.buttonWithTitle_target_action_(OPEN_PERMISSIONS, self.target, "openPermissions:")
        link.setBordered_(False)
        shown = {
            AppKit.NSForegroundColorAttributeName: AppKit.NSColor.linkColor(),
            AppKit.NSFontAttributeName: design.font(Style.SUBHEADLINE),
        }
        link.setAttributedTitle_(AppKit.NSAttributedString.alloc().initWithString_attributes_(OPEN_PERMISSIONS, shown))
        top = design.horizontal([dot, words], spacing=SPACE_XS)
        top.setAlignment_(AppKit.NSLayoutAttributeFirstBaseline)
        stack = design.vertical([top, detail, link], spacing=SPACE_XS)
        stack.setDetachesHiddenViews_(True)
        design.silent(dot)
        self._status = stack
        self._status_parts = {"dot": dot, "words": words, "detail": detail, "link": link}
        return stack

    def sidebar_cell(self, table: Any, row: int) -> Any:
        slot = PAGES[row]
        cell = table.makeViewWithIdentifier_owner_(slot.name, None)
        if cell is None:
            cell = AppKit.NSTableCellView.alloc().init()
            cell.setIdentifier_(slot.name)
            image = AppKit.NSImageView.alloc().init()
            text = AppKit.NSTextField.labelWithString_(slot.title)
            for view in (image, text):
                view.setTranslatesAutoresizingMaskIntoConstraints_(False)
                cell.addSubview_(view)
            cell.setImageView_(image)
            cell.setTextField_(text)
            for constraint in (
                image.leadingAnchor().constraintEqualToAnchor_constant_(cell.leadingAnchor(), SPACE_XS),
                image.centerYAnchor().constraintEqualToAnchor_(cell.centerYAnchor()),
                text.leadingAnchor().constraintEqualToAnchor_constant_(image.trailingAnchor(), SPACE_S),
                text.centerYAnchor().constraintEqualToAnchor_(cell.centerYAnchor()),
                text.trailingAnchor().constraintLessThanOrEqualToAnchor_(cell.trailingAnchor()),
            ):
                constraint.setActive_(True)
        needs = slot.name in self.model.attention
        cell.imageView().setImage_(design.symbol(self.model.symbol(slot), slot.title))
        cell.imageView().setContentTintColor_(design.color(design.SIGNAL) if needs else None)
        cell.textField().setStringValue_(slot.title)
        cell.setAccessibilityLabel_(f"{slot.title}, needs attention" if needs else slot.title)
        return cell

    def _toolbar(self) -> Any:
        search = AppKit.NSSearchToolbarItem.alloc().initWithItemIdentifier_(SEARCH_ITEM)
        field = search.searchField()
        field.setPlaceholderString_(SEARCH_PLACEHOLDER)
        field.setTarget_(self.target)
        field.setAction_("search:")
        field.setRecentsAutosaveName_(None)  # no saved searches: they would hold dictated words
        add = AppKit.NSToolbarItem.alloc().initWithItemIdentifier_(ADD_ITEM)
        add.setLabel_("Add")
        add.setToolTip_(f"Add a term ({keys.chord(('command',), 'n')})")
        add.setImage_(design.symbol(ADD_SYMBOL, "Add"))
        add.setTarget_(self.target)
        add.setAction_("newTerm:")
        self._items = {SEARCH_ITEM: search, ADD_ITEM: add}
        toolbar = AppKit.NSToolbar.alloc().initWithIdentifier_(TOOLBAR_ID)
        toolbar.setDelegate_(self.target)
        toolbar.setDisplayMode_(AppKit.NSToolbarDisplayModeIconOnly)
        toolbar.setAllowsUserCustomization_(False)
        return toolbar

    def toolbar_item(self, identifier: str) -> Any:  # or None
        return self._items.get(identifier)

    def _present(self, slot: PageSlot, *, focus: bool, activate: bool) -> None:
        self.build()
        self._switch(slot.name, focus=focus)
        app = AppKit.NSApp()
        if activate:
            app.activate()
            self.window.makeKeyAndOrderFront_(None)
        else:
            app.unhideWithoutActivation()
            self.window.orderFrontRegardless()

    def prepare(self, name: str) -> None:
        """Build the window with a page in it, without showing it."""
        self.model.open_by_user(name)
        self.build()
        self._switch(name, focus=False)

    @property
    def sidebar_table(self) -> Any:  # once built
        return self._sidebar

    @property
    def content_view(self) -> Any:  # once built
        return self._content

    @property
    def toolbar_items_by_name(self) -> dict[str, Any]:
        return dict(self._items)

    def select(self, name: str) -> None:
        """Show a page without activating the app."""
        self.model.open_by_user(name)
        self.build()
        self._switch(name, focus=True)

    def sidebar_selected(self, name: str) -> None:
        if not self._selecting:
            self.select(name)

    def _switch(self, name: str, *, focus: bool) -> None:
        if self._shown == name:
            self.page().shown(focus=focus)
            return
        if self._shown is not None:
            old = self._pages.get(self._shown)
            if old is not None:
                old.hidden()
        self.model.current = name
        page = self.page()
        for view in list(self._content.subviews()):
            view.removeFromSuperview()
        view = page.view()
        view.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self._content.addSubview_(view)
        safe = self._content.safeAreaLayoutGuide()
        for constraint in (
            view.leadingAnchor().constraintEqualToAnchor_(safe.leadingAnchor()),
            view.trailingAnchor().constraintEqualToAnchor_(safe.trailingAnchor()),
            view.topAnchor().constraintEqualToAnchor_(safe.topAnchor()),
            view.bottomAnchor().constraintEqualToAnchor_(safe.bottomAnchor()),
        ):
            constraint.setActive_(True)
        self._shown = name
        slot = self.model.slot(name)
        self.window.setTitle_(slot.title)
        self.window.setSubtitle_(page.subtitle())
        self._items[SEARCH_ITEM].setHidden_(not page.searchable)
        self._items[ADD_ITEM].setHidden_(not page.can_add)
        self._items[SEARCH_ITEM].searchField().setStringValue_("")
        self._select_row(name)
        page.shown(focus=focus)

    def _select_row(self, name: str) -> None:
        if self._sidebar is None:
            return
        row = [slot.name for slot in PAGES].index(name)
        self._selecting = True
        try:
            self._sidebar.selectRowIndexes_byExtendingSelection_(
                Foundation.NSIndexSet.indexSetWithIndex_(row),
                False,
            )
        finally:
            self._selecting = False

    def _draw_status(self) -> None:
        if self._status is None:
            return
        status, parts = self.model.status, self._status_parts
        grant_off = PERMISSIONS.name in self.model.attention
        self._status.setHidden_(status in QUIET and not grant_off)
        words = GRANT_OFF if status in QUIET else status.value
        color = design.color(design.SIGNAL) if grant_off and status in QUIET else status_color(status)
        parts["dot"].setImage_(design.symbol(STATUS_SYMBOL, words, design.STATUS_DOT_PT))
        parts["dot"].setContentTintColor_(color)  # the words keep the label colour
        parts["words"].setStringValue_(words)
        detail = f", {self.model.detail}" if self.model.detail else ""
        parts["words"].setAccessibilityLabel_(f"Status: {words}{detail}")
        parts["detail"].setStringValue_(self.model.detail)
        parts["detail"].setHidden_(not self.model.detail)
        parts["link"].setHidden_(not grant_off)

    def _draw_banner(self) -> None:
        if self._content_item is None:
            return
        banner = self.model.banner
        self.display = design.read_display()
        if self._banner is not None:
            if self._banner.isKindOfClass_(AppKit.NSTitlebarAccessoryViewController):
                self._banner.removeFromParentViewController()
            else:
                index = list(self._content_item.topAlignedAccessoryViewControllers()).index(self._banner)
                self._content_item.removeTopAlignedAccessoryViewControllerAtIndex_(index)
            self._banner = None
        if banner is None:
            return
        icon = AppKit.NSImageView.imageViewWithImage_(design.symbol(BANNER_SYMBOL, banner.cause))
        icon.setContentTintColor_(design.color(design.SIGNAL))
        remedy = design.label(banner.remedy, secondary=True, wrapping=True)
        remedy.setSelectable_(True)  # a path or a command can be copied
        views = [icon, design.vertical([design.label(banner.cause, Style.HEADLINE), remedy], spacing=SPACE_XS)]
        if banner.button:
            views.append(AppKit.NSButton.buttonWithTitle_target_action_(banner.button, self.target, "bannerClicked:"))
        row = design.horizontal(views, spacing=design.SPACE_M)
        row.setEdgeInsets_(AppKit.NSEdgeInsets(design.SPACE_M, MARGIN, design.SPACE_M, MARGIN))
        if SPLIT_ACCESSORY is None:  # 14 and 15: a full-width row under the toolbar
            accessory = AppKit.NSTitlebarAccessoryViewController.alloc().init()
            accessory.setLayoutAttribute_(AppKit.NSLayoutAttributeBottom)
            row.setFrameSize_(row.fittingSize())  # the title bar takes the view's height
            add = self.window.addTitlebarAccessoryViewController_
        else:
            accessory = SPLIT_ACCESSORY.alloc().init()
            add = self._content_item.addTopAlignedAccessoryViewController_
        accessory.setView_(row)
        accessory.setHidden_(not self.display.reduce_motion)
        add(accessory)
        self._banner = accessory
        design.animate(self.display, design.PANEL_S, lambda: accessory.animator().setHidden_(False))
        design.announce(row, f"{banner.cause} {banner.remedy}")  # it opens without focus

    def focus_search(self) -> None:
        item = self._items.get(SEARCH_ITEM)
        if item is not None and self.page().searchable:
            item.beginSearchInteraction()

    def banner_clicked(self) -> None:
        banner = self.model.banner
        if banner is not None and banner.action is not None:
            banner.action()

    def relaunch(self) -> None:
        why = self.actions.relaunch()
        if why:
            self.show_banner(Banner("Secretarybird could not relaunch.", why))

    def open_log(self) -> None:
        why = self.actions.open_log()
        if why:
            self.show_banner(Banner("The log could not be opened.", why))

    def show_log(self) -> None:
        why = self.actions.show_log()
        if why:
            self.show_banner(Banner("The log could not be shown.", why))

    def closed(self) -> None:
        page = self._pages.get(self._shown) if self._shown is not None else None
        if page is not None:
            page.hidden()
        self._shown = None
        self.actions.closed()

    def install_menu(self) -> Any:
        """Set the main menu on NSApp and return it."""
        bar = main_menu(self.target)
        app = AppKit.NSApp()
        app.setMainMenu_(bar)
        app.setWindowsMenu_(menu_named(bar, "Window"))
        app.setHelpMenu_(menu_named(bar, "Help"))
        return bar
