"""Show the Dictionary page: an editable table of terms, with each term's matches in past dictations."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol, override

import AppKit
import Foundation
import objc

from secretarybird import dictionary, history, logs
from secretarybird.dictionary import Dictionary, DictionaryError, DictionaryFile, Term
from secretarybird.macos import runloop
from secretarybird.ui import design as ui_design
from secretarybird.ui.design import MARGIN, SPACE_XS, Style
from secretarybird.ui.shell import DICTIONARY, Page

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from secretarybird.ui.shell import PageFactory, Shell


EXAMPLES_WIDTH_PT = 360.0
EXAMPLES_HEIGHT_PT = 420.0  # Past this height the list scrolls.
WRITTEN_WIDTH_PT = 150.0
HEARD_MIN_PT = 140.0
HEARD_WIDTH_PT = HEARD_MIN_PT  # The column grows into the slack, so the table always fits.
COMMON_WIDTH_PT = 130.0
MATCHES_WIDTH_PT = 70.0
DELETE_KEYS = (51, 117)  # Delete and Forward Delete.
MATCHES_THREAD = "dictionary-matches"

# Column identifiers.
WRITTEN = "written"
HEARD = "heard"
COMMON = "common"
MATCHES = "matches"
NEWEST = "newest"  # Used when no column header is chosen for sorting.

FOOTNOTE = (
    "Casing and spacing are fixed for every term. Heard-as forms replace words; a common word only when "
    "you tick Replace anyway."
)
RELOADED_LINE = "Reloaded: dictionary.toml changed on disk, and your change was made to it as it is now."
EDITING_OFF_LINE = "Editing is off until dictionary.toml reads. Fix the file, then open this page again."
LOADING_LINE = "Reading dictionary.toml…"
MATCHES_TIP = "Past dictations this term matches. Past dictations stay as they were."
EXAMPLES_QUESTION = "Is each change right? No takes out the heard-as form that made it."
NO_TIP = "Not what I said: take the heard-as form that made this change out of the dictionary"
NO_REPLACE_COMMON_TIP = "Not what I said: untick Replace anyway, so these common words are left as they are"
COMMON_TITLE = "Common word"
REPLACE_ANYWAY = "Replace anyway"
COMMON_TIP = "A common word: replaced only when you allow it."
USED_IN = "Used in"
EMPTY_TITLE = "No terms yet"
EMPTY_LINE = "Add one with +, or with Add to Dictionary in History."
NO_MATCH_TITLE = "No term matches"
NO_MATCH_LINE = "Clear the search to see every term."
COUNTING = "…"


def centred(view: Any) -> Any:
    """Wrap a control in a table cell, full width and centred vertically, so every column's text shares one line."""
    cell = AppKit.NSTableCellView.alloc().init()
    cell.addSubview_(view)
    view.setTranslatesAutoresizingMaskIntoConstraints_(False)
    for constraint in (
        view.leadingAnchor().constraintEqualToAnchor_(cell.leadingAnchor()),
        view.trailingAnchor().constraintEqualToAnchor_(cell.trailingAnchor()),
        view.centerYAnchor().constraintEqualToAnchor_(cell.centerYAnchor()),
    ):
        constraint.setActive_(True)
    return cell


class State(StrEnum):
    LOADING = "loading"  # Before the first read finishes.
    READY = "ready"
    FILE_ERROR = "file error"  # The last good dictionary shows, and editing is off.


@dataclass(frozen=True)
class Read:
    """Hold the store's dictionary and error as a job on the writer saw them, and what a save did."""

    dictionary: Dictionary
    error: str | None
    reloaded: bool = False
    failed: str = ""  # Why a save did not happen. It names a field and a reason, never any text.


@dataclass(frozen=True)
class Example:
    """Show a past dictation that a term matches, before and after the change.

    Answering No to it takes out `forms`, and turns Replace anyway off when `replace_common_off` is set.
    """

    before: str = field(repr=False)
    after: str = field(repr=False)
    forms: tuple[str, ...] = field(default=(), repr=False)
    replace_common_off: bool = False

    @property
    def refusable(self) -> bool:
        return bool(self.forms) or self.replace_common_off


@dataclass(frozen=True)
class Matches:
    """Hold a dictionary's matches over the past dictations in memory."""

    counts: dict[str, int]  # Keyed by written form, counted as if Replace anyway were ticked.
    examples: dict[str, tuple[Example, ...]] = field(repr=False)
    would_change: int = 0  # How many past dictations the whole saved dictionary would change.
    of: int = 0  # The number of past dictations with text.


@dataclass(frozen=True)
class Row:
    term: Term
    guarded: bool
    matches: int | None = None  # None while the count runs.
    draft: bool = False  # True for the new row that Cmd-N makes.


def with_replace_common(terms: Iterable[Term]) -> Dictionary:
    """Return a dictionary of `terms` with Replace anyway ticked on each."""
    return Dictionary(tuple(replace(t, replace_common=True) for t in terms))


def example(term: Term, text: str, heard: Iterable[str], after: str) -> Example:
    """Build the example for a past dictation that `term` changed.

    Its No takes out the forms that `heard` matched, or else turns Replace anyway off.
    """
    forms = tuple(dict.fromkeys(f for h in heard if (f := dictionary.form_of(term, h)) is not None))
    replace_common_off = (
        not forms and term.replace_common and any(dictionary.ordinary(dictionary.words(h)) for h in heard)
    )
    return Example(text, after, forms, replace_common_off=replace_common_off)


def matches(saved: Dictionary, texts: Sequence[str]) -> Matches:
    """Count each term's matches and collect its examples over `texts`.

    Also count how many texts the dictionary as saved would change.
    """
    # Apply the whole dictionary once per text, so a term counts only where it wins its words.
    every = with_replace_common(saved.terms)
    terms = {t.written: t for t in saved.terms}
    alone = {w: with_replace_common((t,)) for w, t in terms.items()}
    counts = dict.fromkeys(alone, 0)
    examples: dict[str, list[Example]] = {w: [] for w in alone}
    for text in texts:
        heard: dict[str, list[str]] = {}
        for change in dictionary.apply(every, text).changes:
            heard.setdefault(change.written, []).append(change.heard)
        for written, runs in heard.items():
            counts[written] += 1
            after = dictionary.apply(alone[written], text).text
            examples[written].append(example(terms[written], text, runs, after))
    return Matches(
        counts,
        {w: tuple(e) for w, e in examples.items()},
        dictionary.would_change(saved, texts),
        len(texts),
    )


def revert(current: Dictionary, before: Dictionary, after: Dictionary) -> Dictionary:
    """Return `current` with the edit from `before` to `after` undone.

    Terms the edit did not touch keep any later changes.
    """
    was = {t.written: t for t in before.terms}
    now = {t.written: t for t in after.terms}
    touched = {w for w, t in now.items() if was.get(w) != t} | {w for w, t in was.items() if now.get(w) != t}
    terms = [t for t in current.terms if t.written not in touched]
    for index, term in enumerate(before.terms):
        if term.written in touched and now.get(term.written) != term:
            terms.insert(min(index, len(terms)), term)
    return dictionary.check(terms)


_NUMBERED = re.compile(r"^term \d+: ")


def message(error: DictionaryError) -> str:
    """Describe a refused edit in the page's words, such as "Already in the dictionary"."""
    text = _NUMBERED.sub("", str(error))
    return text[:1].upper() + text[1:]


def rename(current: Dictionary, old: str, new: str) -> Dictionary:
    return dictionary.check(replace(t, written=new) if t.written == old else t for t in current.terms)


def set_forms(current: Dictionary, written: str, forms: Sequence[str]) -> Dictionary:
    kept = tuple(f for f in forms if f.strip())
    return dictionary.check(replace(t, heard=kept) if t.written == written else t for t in current.terms)


def add(current: Dictionary, written: str) -> Dictionary:
    """Add a new term. Unlike `dictionary.add_term`, this refuses a term that is already there."""
    return dictionary.check((*current.terms, Term(written)))


def refuse(current: Dictionary, written: str, wrong: Example) -> Dictionary:
    """Return `current` without whatever made the change that `wrong` shows."""
    term = current.find(written)
    if term is None:
        return current
    if wrong.forms:
        return set_forms(current, written, [f for f in term.heard if f not in wrong.forms])
    return (
        dictionary.set_replace_common(current, written, replace_common=False) if wrong.replace_common_off else current
    )


def remove_all(current: Dictionary, written: Iterable[str]) -> Dictionary:
    gone = set(written)
    return Dictionary(tuple(t for t in current.terms if t.written not in gone))


class Submitter(Protocol):
    """Match the `submit` method of `tomlfile.Writer`."""

    def submit(self, job: Callable[[], object], done: Callable[[object], None]) -> None: ...


type Change = Callable[[Dictionary], Dictionary]
type RegisterUndo = Callable[[Callable[[], None], str], None]  # Called with (undo, action name).


COUNT_WORKER = runloop.background(MATCHES_THREAD)


class DictionaryModel:
    """Model the page in plain Python.

    It holds the dictionary as last read, and handles edits, search, sort and matches.
    """

    def __init__(
        self,
        store: DictionaryFile,
        reader: history.Reader,
        writer: Submitter,
        *,
        run: runloop.Submit = COUNT_WORKER,
        changed: Callable[[], None] = lambda: None,
        register_undo: RegisterUndo = lambda _undo, _name: None,
        on_dictionary: Callable[[Dictionary], None] = lambda _d: None,
    ) -> None:
        self.store, self.reader, self.writer = store, reader, writer
        self.run = run
        self.changed, self.register_undo, self.on_dictionary = changed, register_undo, on_dictionary
        self.state = State.LOADING
        self.dictionary = dictionary.EMPTY
        self.error: str | None = None
        self.note = ""  # A message about the last save.
        self.query = ""
        self.sort_key = NEWEST
        self.ascending = False
        self.drafting = False
        self.texts: tuple[str, ...] | None = None  # Texts of past dictations, kept only while the page shows.
        self.matches: Matches | None = None
        self._generation = 0  # Bumped so that a stale count is dropped.

    def open(self) -> None:
        """Read the file on the writer, and the past dictations on a worker."""
        self._generation += 1
        self.writer.submit(self._read_job, self._done)
        generation, saved = self._generation, self.dictionary
        self.run(lambda: self._count_job(None, saved), lambda result: self._counted(generation, saved, result))

    def close(self) -> None:
        """Drop the past dictations' texts and examples."""
        self._generation += 1
        self.texts, self.matches, self.drafting = None, None, False

    @property
    def editable(self) -> bool:
        return self.state is State.READY

    def rows(self) -> list[Row]:
        needle = self.query.strip().casefold()
        terms = [
            t
            for t in self.dictionary.terms
            if not needle or needle in t.written.casefold() or any(needle in f.casefold() for f in t.heard)
        ]
        counts = self.matches.counts if self.matches is not None else {}
        rows = [Row(t, dictionary.guarded(t), counts.get(t.written)) for t in terms]
        if self.sort_key == WRITTEN:
            rows.sort(key=lambda r: r.term.written.casefold(), reverse=not self.ascending)
        elif self.sort_key == MATCHES:
            rows.sort(key=lambda r: -1 if r.matches is None else r.matches, reverse=not self.ascending)
        else:
            rows.reverse()  # Newest first.
        if self.drafting:
            rows.insert(0, Row(Term(""), guarded=False, draft=True))
        return rows

    def examples(self, written: str) -> tuple[Example, ...]:
        return self.matches.examples.get(written, ()) if self.matches is not None else ()

    def subtitle(self) -> str:
        """Return the term count, then what the saved dictionary would change.

        For example, "5 terms · changes 3 of 4 past dictations".
        """
        count = len(self.dictionary.terms)
        terms = f"{count} term" if count == 1 else f"{count} terms"
        if self.matches is None or not self.matches.of:
            return terms
        return f"{terms} · changes {self.matches.would_change} of {self.matches.of} past dictations"

    def lines(self) -> list[tuple[str, bool]]:
        """Return the callouts under the table, each with whether it is a signal."""
        if self.state is State.LOADING:
            return [(LOADING_LINE, False)]
        out: list[tuple[str, bool]] = []
        if self.error is not None:
            out += [(self.error, True), (EDITING_OFF_LINE, True)]
        if self.note:
            out.append((self.note, self.note != RELOADED_LINE))
        out.append((FOOTNOTE, False))
        return out

    def search(self, text: str) -> None:
        self.query = text
        self.changed()

    def sort(self, key: str, *, ascending: bool) -> None:
        self.sort_key, self.ascending = key, ascending
        self.changed()

    # Each edit returns "" when it is taken, or else the reason it was not.

    def start_draft(self) -> str:
        if not self.editable:
            return EDITING_OFF_LINE
        self.drafting, self.query = True, ""
        self.changed()
        return ""

    def commit_draft(self, written: str) -> str:
        """Add the new row's term. An empty term drops the row instead."""
        if not written.strip():
            self.drafting = False
            self.changed()
            return ""
        why = self.edit(lambda d: add(d, written), "Add Term")
        if not why:
            self.drafting = False
            self.changed()
        return why

    def rename(self, old: str, new: str) -> str:
        if " ".join(new.split()) == old:
            return ""
        return self.edit(lambda d: rename(d, old, new), "Edit Written As")

    def set_forms(self, written: str, forms: Sequence[str]) -> str:
        return self.edit(lambda d: set_forms(d, written, forms), "Edit Heard As")

    def set_replace_common(self, written: str, *, replace_common: bool) -> str:
        name = "Replace Anyway" if replace_common else "Don't Replace"
        return self.edit(lambda d: dictionary.set_replace_common(d, written, replace_common=replace_common), name)

    def remove(self, written: Iterable[str]) -> str:
        gone = tuple(written)
        name = "Remove Term" if len(gone) == 1 else "Remove Terms"
        return self.edit(lambda d: remove_all(d, gone), name) if gone else ""

    def refuse(self, written: str, wrong: Example) -> str:
        """Handle No on one example by taking out what made its change."""
        return self.edit(lambda d: refuse(d, written, wrong), "Not What I Said")

    def edit(self, change: Change, name: str) -> str:
        """Check `change`, show it, register its undo, and save it on the writer."""
        if not self.editable:
            return EDITING_OFF_LINE
        before = self.dictionary
        try:
            after = change(before)
        except DictionaryError as error:
            return message(error)
        if after == before:
            return ""
        self.register_undo(lambda: self._undo(before, after, name), name)
        self.dictionary, self.note = after, ""
        self.changed()
        self.writer.submit(lambda: self._save_job(change), self._done)
        return ""

    def _undo(self, before: Dictionary, after: Dictionary, name: str) -> None:
        """Undo or Redo one edit."""
        why = self.edit(lambda d: revert(d, before, after), name)
        if why:
            self.note = why
            self.changed()

    # The store is read and saved on the writer, and the past dictations are read on a worker.

    def _snapshot(self, *, reloaded: bool = False, failed: str = "") -> Read:
        return Read(self.store.dictionary, self.store.error, reloaded, failed)

    def _read_job(self) -> Read:
        self.store.reload()
        dictionary.ordinary_words()  # Load the word list here so `guarded` is quick on the main thread.
        return self._snapshot()

    def _save_job(self, change: Change) -> Read:
        try:
            saved = self.store.save(change)
        except DictionaryError as error:
            return self._snapshot(failed=f"Not saved: {message(error)}")
        except OSError as error:
            return self._snapshot(failed=f"Not saved: dictionary.toml could not be written ({type(error).__name__})")
        return self._snapshot(reloaded=saved.reloaded)

    def _done(self, result: object) -> None:
        """Take the writer's answer. Errors are logged by type only, never with a term or dictated text."""
        logs.guarded("dictionary.read", lambda: self._took(result))

    def _took(self, result: object) -> None:
        if not isinstance(result, Read):  # The result is the exception a job raised.
            error = result if isinstance(result, Exception) else TypeError("not a Read")
            logs.report_error("dictionary.save", error)
            self.note = "Not saved: an error; the log names its type."
            self.changed()
            return
        was = self.state
        self.dictionary, self.error = result.dictionary, result.error
        self.state = State.READY if result.error is None else State.FILE_ERROR
        self.note = result.failed or (RELOADED_LINE if result.reloaded else "")
        if result.error is not None:
            self.drafting = False
        if was is State.LOADING or not result.failed:
            self.on_dictionary(result.dictionary)
        self.changed()
        self._recount()

    def _recount(self) -> None:
        if self.texts is None:
            return
        self._generation += 1
        generation, texts, saved = self._generation, self.texts, self.dictionary
        self.run(lambda: self._count_job(texts, saved), lambda result: self._counted(generation, saved, result))

    def _count_job(self, texts: tuple[str, ...] | None, saved: Dictionary) -> tuple[tuple[str, ...], Matches]:
        """Read the past dictations if needed, and count the dictionary over them. This runs on a worker."""
        if texts is None:
            texts = tuple(d.text for d in self.reader.dictations().items if d.text.strip())
        return texts, matches(saved, texts)

    def _counted(self, generation: int, saved: Dictionary, result: object) -> None:
        if isinstance(result, Exception):
            logs.report_error("dictionary.matches", result)
            return
        if generation != self._generation or not isinstance(result, tuple):
            return
        self.texts, counted = result
        if self.state is State.LOADING:
            return  # The file read's answer starts another count.
        if saved != self.dictionary:
            self._recount()
            return
        self.matches = counted
        self.changed()


class SBTermTable(AppKit.NSTableView):
    """Let Delete and Forward Delete remove the selected terms."""

    page: DictionaryPage

    def keyDown_(self, event: Any) -> None:
        if int(event.keyCode()) in DELETE_KEYS and self.selectedRowIndexes().count():
            self.page.guard("table.delete", self.page.remove_selected)
            return
        objc.super(SBTermTable, self).keyDown_(event)


class SBDictionaryTarget(AppKit.NSObject):
    """Act as the table's data source, delegate and control target, and hand each call to the page."""

    page: DictionaryPage

    def numberOfRowsInTableView_(self, _table: object) -> int:
        return len(self.page.shown_rows)

    def tableView_viewForTableColumn_row_(self, _table: object, column: Any, row: int) -> Any:
        return self.page.cell(str(column.identifier()), row)

    def tableView_sortDescriptorsDidChange_(self, table: Any, _old: object) -> None:
        self.page.guard("table.sort", lambda: self.page.sorted_by(table.sortDescriptors()))

    def writtenEdited_(self, sender: Any) -> None:
        self.page.guard("cell.written", lambda: self.page.written_edited(sender))

    def heardEdited_(self, sender: Any) -> None:
        self.page.guard("cell.heard", lambda: self.page.heard_edited(sender))

    def replaceCommonClicked_(self, sender: Any) -> None:
        self.page.guard("cell.replace_common", lambda: self.page.replace_common_clicked(sender))

    def matchesClicked_(self, sender: Any) -> None:
        self.page.guard("cell.matches", lambda: self.page.show_examples(sender))

    def removeClicked_(self, _sender: object) -> None:
        self.page.guard("menu.remove", self.page.remove_clicked)

    def noClicked_(self, sender: Any) -> None:  # The sender's tag is the example's index.
        self.page.guard("examples.no", lambda: self.page.no_clicked(int(sender.tag())))


class DictionaryPage(Page):
    """Show the table, the empty state and the callouts for a `DictionaryModel`."""

    searchable = True
    can_add = True

    def __init__(self, make_model: Callable[[DictionaryPage], DictionaryModel]) -> None:
        self.shown_rows: list[Row] = []
        self.invalid: dict[tuple[str, str], str] = {}  # Maps each refused edit's (column, written) to the reason.
        self.table: Any = None
        self.popover: Any = None
        self.shown_examples: tuple[str, tuple[Example, ...]] = ("", ())  # Used by the popover's No buttons.
        self._view: Any = None
        self._scroll: Any = None
        self._empty: Any = None
        self._lines: Any = None
        self._own_undo: Any = AppKit.NSUndoManager.alloc().init()  # Used until the view is in a window.
        self.target: Any = SBDictionaryTarget.alloc().init()
        self.target.page = self
        self.model = make_model(self)

    def guard(self, where: str, work: Callable[[], object]) -> bool:
        return logs.guarded(where, work)

    @override
    def view(self) -> Any:
        if self._view is None:
            self._view = self._build()
            self.refresh()
        return self._view

    @override
    def subtitle(self) -> str:
        return self.model.subtitle()

    @override
    def shown(self, *, focus: bool) -> None:
        self.model.open()

    @override
    def hidden(self) -> None:
        self._close_popover()
        self.model.close()
        self.refresh()

    @override
    def search(self, text: str) -> None:
        self.model.search(text)

    @override
    def add(self) -> None:
        why = self.model.start_draft()
        if why:
            self.model.note = why
            self.refresh()
            return
        self.edit_written(0)

    def undo_manager(self) -> Any:
        """Return the window's undo manager, or the page's own before it has a window."""
        window = self._view.window() if self._view is not None else None
        return window.undoManager() if window is not None else self._own_undo

    def register_undo(self, undo: Callable[[], None], name: str) -> None:
        manager = self.undo_manager()

        def handler(_target: object) -> None:
            self.guard("undo", undo)

        manager.registerUndoWithTarget_handler_(self.target, handler)
        manager.setActionName_(name)

    def _build(self) -> Any:
        table = SBTermTable.alloc().init()
        table.page = self
        table.setRowHeight_(ui_design.ROW_DICTIONARY_PT)
        table.setUsesAlternatingRowBackgroundColors_(False)
        table.setAllowsMultipleSelection_(True)
        table.setColumnAutoresizingStyle_(AppKit.NSTableViewUniformColumnAutoresizingStyle)
        table.setAccessibilityLabel_("Terms")
        for ident, title, width, sortable in (
            (WRITTEN, "Written as", WRITTEN_WIDTH_PT, True),
            (HEARD, "Heard as", HEARD_WIDTH_PT, False),
            (COMMON, COMMON_TITLE, COMMON_WIDTH_PT, False),
            (MATCHES, USED_IN, MATCHES_WIDTH_PT, True),
        ):
            column = AppKit.NSTableColumn.alloc().initWithIdentifier_(ident)
            column.setTitle_(title)
            column.setWidth_(width)
            slack = ident == HEARD
            column.setResizingMask_(
                AppKit.NSTableColumnAutoresizingMask | AppKit.NSTableColumnUserResizingMask
                if slack
                else AppKit.NSTableColumnUserResizingMask
            )
            if slack:
                column.setMinWidth_(HEARD_MIN_PT)
            if sortable:
                column.setSortDescriptorPrototype_(
                    Foundation.NSSortDescriptor.sortDescriptorWithKey_ascending_(ident, True)
                )
            if ident == MATCHES:
                column.headerCell().setAlignment_(AppKit.NSTextAlignmentRight)
                column.setHeaderToolTip_(MATCHES_TIP)
            table.addTableColumn_(column)
        menu = AppKit.NSMenu.alloc().initWithTitle_("Term")
        remove = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Remove", "removeClicked:", "")
        remove.setTarget_(self.target)
        menu.addItem_(remove)
        table.setMenu_(menu)
        table.setDataSource_(self.target)
        table.setDelegate_(self.target)
        scroll = AppKit.NSScrollView.alloc().init()
        scroll.setDocumentView_(table)
        scroll.setHasVerticalScroller_(True)
        self.table, self._scroll = table, scroll
        self._empty = ui_design.empty_state(DICTIONARY.symbol, EMPTY_TITLE, EMPTY_LINE)
        self._lines = ui_design.vertical([], spacing=SPACE_XS)
        stack = ui_design.vertical([scroll, self._empty, self._lines], spacing=ui_design.SPACE_M)
        stack.setEdgeInsets_(AppKit.NSEdgeInsets(MARGIN, MARGIN, MARGIN, MARGIN))
        for view in (scroll, self._lines):
            view.setTranslatesAutoresizingMaskIntoConstraints_(False)
            view.widthAnchor().constraintEqualToAnchor_constant_(stack.widthAnchor(), -2 * MARGIN).setActive_(True)
        self._empty.centerXAnchor().constraintEqualToAnchor_(stack.centerXAnchor()).setActive_(True)
        scroll.setContentHuggingPriority_forOrientation_(1.0, AppKit.NSLayoutConstraintOrientationVertical)
        return stack

    def refresh(self) -> None:
        self.shown_rows = self.model.rows()
        keys = {(c, r.term.written) for r in self.shown_rows for c in (WRITTEN, HEARD)}
        self.invalid = {k: v for k, v in self.invalid.items() if k in keys}
        if self._view is None:
            return
        self.table.reloadData()
        empty = not self.shown_rows and self.model.state is not State.LOADING
        self._scroll.setHidden_(empty)
        self._empty.setHidden_(not empty)
        _image, title, line = self._empty.arrangedSubviews()
        searching = bool(self.model.query.strip())
        title.setStringValue_(NO_MATCH_TITLE if searching else EMPTY_TITLE)
        line.setStringValue_(NO_MATCH_LINE if searching else EMPTY_LINE)
        for view in list(self._lines.arrangedSubviews()):
            self._lines.removeArrangedSubview_(view)
            view.removeFromSuperview()
        for text, signal in self.model.lines():
            line = ui_design.label(text, Style.CALLOUT, secondary=not signal, wrapping=True)
            if signal:
                line.setTextColor_(ui_design.color(ui_design.SIGNAL))
            line.setSelectable_(signal)  # Lets the user copy the path in an error.
            self._lines.addArrangedSubview_(line)
        window = self._view.window()
        if window is not None and window.title() == DICTIONARY.title:
            window.setSubtitle_(self.model.subtitle())

    def cell(self, column: str, row: int) -> Any:
        item = self.shown_rows[row]
        if column == WRITTEN:
            return centred(self._written_cell(item))
        if column == HEARD:
            return centred(self._heard_cell(item))
        if column == COMMON:
            return centred(self._common_cell(item))
        return centred(self._matches_cell(item))

    def _mark(self, view: Any, key: tuple[str, str]) -> None:
        """Show a red outline and a tooltip on a refused edit, or clear them."""
        why = self.invalid.get(key)
        view.setWantsLayer_(True)
        layer = view.layer()
        layer.setBorderWidth_(ui_design.BORDER_PT if why is not None else 0.0)
        layer.setCornerRadius_(ui_design.RADIUS_KEYCAP)
        layer.setBorderColor_(ui_design.color(ui_design.SIGNAL).CGColor())
        view.setToolTip_(why)

    def _written_cell(self, item: Row) -> Any:
        text = AppKit.NSTextField.textFieldWithString_(item.term.written)
        text.setBordered_(False)
        text.setDrawsBackground_(False)
        text.setFont_(ui_design.font(Style.BODY))
        text.setEditable_(self.model.editable)
        text.setPlaceholderString_("Written as")
        text.setTarget_(self.target)
        text.setAction_("writtenEdited:")
        text.cell().setSendsActionOnEndEditing_(True)  # Tab and clicking away commit the edit too.
        text.setAccessibilityLabel_("Written as")
        self._mark(text, (WRITTEN, item.term.written))
        return text

    def _heard_cell(self, item: Row) -> Any:
        tokens = AppKit.NSTokenField.alloc().init()
        tokens.setObjectValue_(list(item.term.heard))
        tokens.setBordered_(False)
        tokens.setDrawsBackground_(False)
        tokens.setFont_(ui_design.font(Style.BODY))
        tokens.setEditable_(self.model.editable and not item.draft)
        tokens.setTarget_(self.target)
        tokens.setAction_("heardEdited:")
        tokens.cell().setSendsActionOnEndEditing_(True)
        tokens.setAccessibilityLabel_("Heard as")
        self._mark(tokens, (HEARD, item.term.written))
        tokens.setTokenStyle_(AppKit.NSTokenStylePlainSquared)
        return tokens

    def _common_cell(self, item: Row) -> Any:
        """Make the Replace anyway checkbox, shown only for a term of common words."""
        if not item.guarded:
            return AppKit.NSView.alloc().init()
        replace_common = AppKit.NSButton.checkboxWithTitle_target_action_(
            REPLACE_ANYWAY, self.target, "replaceCommonClicked:"
        )
        replace_common.setState_(
            AppKit.NSControlStateValueOn if item.term.replace_common else AppKit.NSControlStateValueOff
        )
        replace_common.setEnabled_(self.model.editable)
        replace_common.setToolTip_(COMMON_TIP)
        return replace_common

    def _matches_cell(self, item: Row) -> Any:
        shown = COUNTING if item.matches is None else str(item.matches)
        button = AppKit.NSButton.buttonWithTitle_target_action_(shown, self.target, "matchesClicked:")
        button.setBordered_(False)
        button.setAlignment_(AppKit.NSTextAlignmentRight)
        button.setFont_(ui_design.digits(Style.BODY))
        button.setEnabled_(bool(item.matches))
        button.setToolTip_(MATCHES_TIP)
        button.setAccessibilityLabel_(
            "Counting past dictations" if item.matches is None else f"Used in {item.matches} past dictations"
        )
        if item.draft:
            button.setHidden_(True)
        return button

    def row_of(self, view: Any) -> Row | None:
        row = int(self.table.rowForView_(view))
        return self.shown_rows[row] if 0 <= row < len(self.shown_rows) else None

    def _took(self, key: tuple[str, str], why: str) -> None:
        if why:
            self.invalid[key] = why
        else:
            self.invalid.pop(key, None)
        self.refresh()

    def written_edited(self, sender: Any) -> None:
        item = self.row_of(sender)
        if item is None:
            return
        text = str(sender.stringValue())
        if item.draft:
            why = self.model.commit_draft(text)
            self._took((WRITTEN, ""), why)
            return
        why = self.model.rename(item.term.written, text)
        self._took((WRITTEN, item.term.written), why)
        if why:  # Keep the refused text in the cell.
            self._restore_text(WRITTEN, item.term.written, text)

    def heard_edited(self, sender: Any) -> None:
        item = self.row_of(sender)
        if item is None or item.draft:
            return
        forms = [str(f) for f in (sender.objectValue() or [])]
        why = self.model.set_forms(item.term.written, forms)
        self._took((HEARD, item.term.written), why)

    def _restore_text(self, column: str, written: str, text: str) -> None:
        index = next((n for n, r in enumerate(self.shown_rows) if r.term.written == written), None)
        if index is None:
            return
        view = self.control_at(self.table.columnWithIdentifier_(column), index)
        if view is not None:
            view.setStringValue_(text)

    def control_at(self, column: int, row: int) -> Any:
        cell = self.table.viewAtColumn_row_makeIfNecessary_(column, row, True)
        return cell.subviews()[0] if cell is not None and cell.subviews() else None

    def replace_common_clicked(self, sender: Any) -> None:
        item = self.row_of(sender)
        if item is not None:
            why = self.model.set_replace_common(
                item.term.written, replace_common=sender.state() == AppKit.NSControlStateValueOn
            )
            if why:
                self.model.note = why
            self.refresh()

    def selected(self) -> list[str]:
        rows = self.table.selectedRowIndexes()
        return [
            self.shown_rows[n].term.written
            for n in range(len(self.shown_rows))
            if rows.containsIndex_(n) and not self.shown_rows[n].draft
        ]

    def remove_selected(self) -> None:
        self._remove(self.selected())

    def remove_clicked(self) -> None:
        """Remove the clicked row, or the selection when the click was in it."""
        clicked = int(self.table.clickedRow())
        chosen = self.selected()
        if 0 <= clicked < len(self.shown_rows) and self.shown_rows[clicked].term.written not in chosen:
            chosen = [self.shown_rows[clicked].term.written]
        self._remove([w for w in chosen if w])

    def _remove(self, written: list[str]) -> None:
        why = self.model.remove(written)
        if why:
            self.model.note = why
        self.refresh()

    def edit_written(self, row: int) -> None:
        """Start editing the row's Written as field."""
        if self._view is None or not 0 <= row < len(self.shown_rows):
            return
        self.table.scrollRowToVisible_(row)
        view = self.control_at(0, row)
        window = self._view.window()
        if view is not None and window is not None:
            window.makeFirstResponder_(view)

    def sorted_by(self, descriptors: Any) -> None:
        first = descriptors[0] if len(descriptors) else None
        if first is None:
            self.model.sort(NEWEST, ascending=False)
        else:
            self.model.sort(str(first.key()), ascending=bool(first.ascending()))

    def show_examples(self, sender: Any) -> None:
        item = self.row_of(sender)
        if item is None:
            return
        self._close_popover()
        pairs = self.model.examples(item.term.written)
        if not pairs:
            return
        self.shown_examples = (item.term.written, pairs)
        views: list[Any] = []
        if self.model.editable and any(p.refusable for p in pairs):
            views.append(ui_design.label(EXAMPLES_QUESTION, Style.CALLOUT, secondary=True, wrapping=True))
        for number, pair in enumerate(pairs):
            views.append(ui_design.label("Before", Style.SUBHEADLINE, secondary=True))
            views.append(self._example_text(pair.before))
            views.append(ui_design.label("After", Style.SUBHEADLINE, secondary=True))
            views.append(self._example_text(pair.after))
            if self.model.editable and pair.refusable:
                no = AppKit.NSButton.buttonWithTitle_target_action_("No", self.target, "noClicked:")
                no.setTag_(number)
                no.setControlSize_(AppKit.NSControlSizeSmall)
                no.setToolTip_(NO_TIP if pair.forms else NO_REPLACE_COMMON_TIP)
                no.setAccessibilityLabel_("No, not what I said")
                views.append(no)
        views.append(ui_design.label("Past dictations stay as they were.", Style.CALLOUT, secondary=True))
        stack = ui_design.vertical(views, spacing=SPACE_XS)
        stack.setEdgeInsets_(AppKit.NSEdgeInsets(*(ui_design.SPACE_L,) * 4))
        size = stack.fittingSize()
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(
            Foundation.NSMakeRect(0, 0, size.width, min(size.height, EXAMPLES_HEIGHT_PT))
        )
        stack.setFrameSize_(size)
        scroll.setDocumentView_(stack)
        scroll.setHasVerticalScroller_(size.height > EXAMPLES_HEIGHT_PT)
        scroll.setDrawsBackground_(False)
        stack.scrollPoint_(Foundation.NSMakePoint(0, size.height))  # Scroll so the first example is at the top.
        controller = AppKit.NSViewController.alloc().init()
        controller.setView_(scroll)
        popover = AppKit.NSPopover.alloc().init()
        popover.setContentViewController_(controller)
        popover.setBehavior_(AppKit.NSPopoverBehaviorTransient)
        self.popover = popover
        window = sender.window()
        if window is not None and window.isVisible():
            popover.showRelativeToRect_ofView_preferredEdge_(sender.bounds(), sender, AppKit.NSRectEdgeMinY)

    def no_clicked(self, number: int) -> None:
        """Handle an example's No by taking out its change and closing the list."""
        written, pairs = self.shown_examples
        if not 0 <= number < len(pairs):
            return
        self._close_popover()
        why = self.model.refuse(written, pairs[number])
        if why:
            self.model.note = why
        self.refresh()

    @staticmethod
    def _example_text(text: str) -> Any:
        field = ui_design.label(text, wrapping=True)
        field.setPreferredMaxLayoutWidth_(EXAMPLES_WIDTH_PT)
        field.setSelectable_(True)
        return field

    def _close_popover(self) -> None:
        if self.popover is not None:
            self.popover.close()
            self.popover = None
        self.shown_examples = ("", ())


def factory(
    store: DictionaryFile,
    reader: history.Reader,
    writer: Submitter,
    *,
    on_dictionary: Callable[[Dictionary], None] = lambda _d: None,
) -> PageFactory:
    def make(_shell: Shell) -> Page:
        def model(page: DictionaryPage) -> DictionaryModel:
            return DictionaryModel(
                store,
                reader,
                writer,
                changed=page.refresh,
                register_undo=page.register_undo,
                on_dictionary=on_dictionary,
            )

        return DictionaryPage(model)

    return make
