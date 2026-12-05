from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, override

import AppKit

from secretarybird import dictionary, history, tomlfile
from secretarybird.dictionary import Dictionary, DictionaryFile, Term
from secretarybird.macos import runloop
from secretarybird.ui import dictionary as ui_dictionary
from secretarybird.ui import shell as ui_window
from secretarybird.ui.dictionary import (
    EDITING_OFF_LINE,
    FOOTNOTE,
    RELOADED_LINE,
    DictionaryModel,
    DictionaryPage,
    State,
    matches,
    revert,
)
from tests import support
from tools.demo import dictionary as dictionary_demo
from tools.demo import ui as demo

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

_files = support.only_tmp_files
SENTINEL = "SENTINEL-zebra-quartz"
SPIN_LIMIT_S = 5.0  # The real writer and worker answer well within this.
SCREEN_S = 0.5

TERMS = (
    Term("400 IM", ("former IM",)),
    Term("NeMo", ("nemo",)),
    Term("README", ("read me",)),
    Term("Linear"),
)
TEXTS = (
    "We ship the former IM fix after lunch.",
    "Open the read me and check the linear ramp.",
    "Nemo has a greedy path.",
    "Nothing to see here.",
)


class SyncWriter:
    """Stand in for the writer's `submit` by running each job at once on the calling thread."""

    def submit(self, job: Callable[[], object], done: Callable[[object], None]) -> None:
        try:
            result = job()
        except Exception as error:  # The real writer does the same.
            result = error
        done(result)


@dataclass
class Stand:
    model: DictionaryModel
    path: Path
    log: support.Logged
    undos: list[tuple[Callable[[], None], str]] = field(default_factory=list)
    heard: list[Dictionary] = field(default_factory=list)


def write_texts(folder: Path, texts: tuple[str, ...] = TEXTS) -> None:
    saver = support.history_in(folder)
    for n, text in enumerate(texts):
        assert saver.save({"id": f"d{n}", "text": text}, None) is None


def stand(tmp_path: Path, terms: tuple[Term, ...] = TERMS, *, text: str | None = None) -> Stand:
    path = tmp_path / "dictionary.toml"
    path.write_text(text if text is not None else dictionary.encode(dictionary.check(terms)))
    write_texts(tmp_path)
    log = support.Logged()
    undos: list[tuple[Callable[[], None], str]] = []
    heard: list[Dictionary] = []
    model = DictionaryModel(
        DictionaryFile(path),
        history.Reader(tmp_path, support.TEST_KEY),
        SyncWriter(),
        run=SyncWriter().submit,
        register_undo=lambda undo, name: undos.append((undo, name)),
        on_dictionary=heard.append,
    )
    model.open()
    return Stand(model, path, log, undos, heard)


def written(model: DictionaryModel) -> list[str]:
    return [row.term.written for row in model.rows()]


def test_the_page_reads_the_file_newest_first_with_the_guard_and_the_base_rate(tmp_path: Path) -> None:
    s = stand(tmp_path)
    model = s.model
    assert model.state is State.READY
    assert written(model) == ["Linear", "README", "NeMo", "400 IM"]
    assert {r.term.written: r.guarded for r in model.rows()} == {
        "Linear": True,
        "README": True,
        "NeMo": True,  # "ne mo" is two ordinary words.
        "400 IM": False,
    }
    assert {r.term.written: r.matches for r in model.rows()} == {"Linear": 1, "README": 1, "NeMo": 1, "400 IM": 1}
    assert model.subtitle() == "4 terms · changes 2 of 4 past dictations"  # The live preview.
    lines = [text for text, _ in model.lines()]
    assert lines == [FOOTNOTE]  # One footnote, with no Held line and no preview line.
    assert s.heard == [model.dictionary]


def test_matches_counts_each_term_as_allowed_and_the_whole_as_saved() -> None:
    saved = dictionary.check(TERMS)
    counted = matches(saved, TEXTS)
    assert counted.counts == {"400 IM": 1, "NeMo": 1, "README": 1, "Linear": 1}
    assert counted.would_change == 2  # "former IM" and "Nemo". The held terms change nothing yet.
    assert counted.of == len(TEXTS)
    (example,) = counted.examples["README"]
    assert (example.before, example.after) == (TEXTS[1], "Open the README and check the linear ramp.")


def test_every_example_shows_and_its_no_names_what_made_the_change() -> None:
    texts = ("The former IM fix.", "Another former IM.", "The linear ramp.", "Nemo again.", "The read me.")
    counted = matches(dictionary.check(TERMS), texts)
    # The examples are not capped.
    assert [e.forms for e in counted.examples["400 IM"]] == [("former IM",), ("former IM",)]
    assert [e.forms for e in counted.examples["README"]] == [("read me",)]
    (linear,) = counted.examples["Linear"]
    assert not linear.refusable  # Held, so Allow is already off and there is nothing to take out.
    (nemo,) = counted.examples["NeMo"]
    # The change is casing by the written form of a word that is not ordinary, so it comes from the term itself.
    assert not nemo.refusable
    allowed_linear = matches(dictionary.check((Term("Linear", replace_common=True),)), texts).examples["Linear"]
    assert [(e.forms, e.replace_common_off) for e in allowed_linear] == [((), True)]


def test_no_takes_the_form_or_allow_out_of_the_file_and_keeps_its_comments(tmp_path: Path) -> None:
    terms = (Term("400 IM", ("former IM", "four hundred I M")), Term("Linear", replace_common=True))
    s = stand(tmp_path, text="# mine\n" + dictionary.encode(dictionary.check(terms)))
    model = s.model
    (wrong,) = model.examples("400 IM")
    assert model.refuse("400 IM", wrong) == ""
    (linear,) = model.examples("Linear")
    assert model.refuse("Linear", linear) == ""
    text = s.path.read_text()
    assert text.startswith("# mine\n")
    assert dictionary.parse(text).terms == (Term("400 IM", ("four hundred I M",)), Term("Linear"))
    assert model.examples("400 IM") == ()  # The file is the only state, so the count no longer finds it.
    undo, name = s.undos[0]
    assert name == "Not What I Said"
    undo()
    assert dictionary.parse(s.path.read_text()).terms[0].heard == ("former IM", "four hundred I M")
    assert s.path.read_text().startswith("# mine\n")


def test_revert_undoes_only_the_terms_an_edit_touched_and_puts_them_back_in_place() -> None:
    before = dictionary.check(TERMS)
    after = ui_dictionary.remove_all(before, ["NeMo"])
    since = dictionary.add_term(after, "Pixi")  # Another save made in the meantime.
    undone = revert(since, before, after)
    assert [t.written for t in undone.terms] == ["400 IM", "NeMo", "README", "Linear", "Pixi"]
    renamed = ui_dictionary.rename(before, "NeMo", "Nemo2")
    assert [t.written for t in revert(renamed, before, renamed).terms] == [t.written for t in TERMS]
    assert revert(revert(renamed, before, renamed), renamed, before) == renamed  # Redo.


def test_add_rename_sounds_like_and_remove_reach_the_file(tmp_path: Path) -> None:
    s = stand(tmp_path)
    model = s.model
    assert model.start_draft() == ""
    assert model.rows()[0].draft
    assert model.commit_draft("Pixi") == ""
    assert not model.drafting
    assert model.rename("Pixi", "pixi") == ""
    assert model.set_forms("pixi", ["pixie", " "]) == ""
    assert model.remove(["400 IM"]) == ""
    on_disk = dictionary.parse(s.path.read_text())
    assert [t.written for t in on_disk.terms] == ["NeMo", "README", "Linear", "pixi"]
    assert on_disk.find("pixi") == Term("pixi", ("pixie",))
    assert [name for _, name in s.undos] == ["Add Term", "Edit Written As", "Edit Heard As", "Remove Term"]
    assert model.subtitle().startswith("4 terms · changes ")


def test_with_the_real_writer_a_save_runs_off_the_main_thread_and_answers_on_it(tmp_path: Path) -> None:
    import threading  # Only this test looks at threads.

    answered: list[Callable[[], None]] = []
    s = stand(tmp_path)
    s.model.writer = tomlfile.Writer(answered.append, name="test-writer")
    seen: list[str] = []
    real_save = s.model.store.save

    def save(change: Any) -> Any:
        seen.append(threading.current_thread().name)
        return real_save(change)

    s.model.store.save = save
    try:
        assert s.model.commit_draft("Pixi") == ""
        deadline = time.monotonic() + 2.0
        while not answered and time.monotonic() < deadline:
            time.sleep(0.01)
        [answer] = answered
        answer()
    finally:
        s.model.writer.close()
    assert seen == ["test-writer"]
    assert dictionary.parse(s.path.read_text()).find("Pixi") is not None
    assert s.heard[-1].find("Pixi") is not None  # The answer reached the page.


def test_an_empty_new_row_is_dropped_and_a_refused_edit_says_why_in_the_pages_words(tmp_path: Path) -> None:
    s = stand(tmp_path)
    model = s.model
    model.start_draft()
    assert model.commit_draft("  ") == ""
    assert not model.drafting
    model.start_draft()
    assert model.commit_draft("readme") == "Already in the dictionary"
    assert model.drafting  # The row stays, outlined, until the user fixes it.
    assert model.rename("NeMo", "") == "Written as is empty"
    too_long = " ".join(["word"] * (dictionary.FIX_MAX_WORDS + 1))
    assert model.set_forms("NeMo", [too_long]) == f"A heard form is longer than {dictionary.FIX_MAX_WORDS} words"
    assert dictionary.parse(s.path.read_text()) == dictionary.check(TERMS)  # Nothing refused was written.


def test_a_written_form_that_is_an_ordinary_word_is_held_until_allow(tmp_path: Path) -> None:
    s = stand(tmp_path)
    model = s.model
    linear = model.rows()[0]
    assert (linear.term.written, linear.guarded, linear.term.replace_common) == ("Linear", True, False)
    assert dictionary.apply(model.dictionary, "the linear ramp").text == "the linear ramp"
    assert model.set_replace_common("Linear", replace_common=True) == ""
    assert dictionary.parse(s.path.read_text()).find("Linear") == Term("Linear", replace_common=True)
    assert dictionary.apply(model.dictionary, "the linear ramp").text == "the Linear ramp"


def test_a_file_that_does_not_load_turns_editing_off_and_is_kept_byte_for_byte(tmp_path: Path) -> None:
    broken = '[[term]]\nwritten = "NeMo"\nspelling = "x"\n'
    s = stand(tmp_path, text=broken)
    model = s.model
    assert model.state is State.FILE_ERROR
    assert model.lines()[0] == (
        f"{s.path}: term 1: unknown key spelling; the keys are written, heard, replace_common",
        True,
    )
    assert (EDITING_OFF_LINE, True) in model.lines()
    assert model.start_draft() == EDITING_OFF_LINE
    assert model.remove(["NeMo"]) == EDITING_OFF_LINE
    assert s.path.read_text() == broken


def test_a_file_that_breaks_after_it_loaded_refuses_the_save_and_shows_the_last_good_terms(tmp_path: Path) -> None:
    s = stand(tmp_path)
    s.path.write_text("not toml [")
    assert s.model.remove(["NeMo"]) == ""  # Taken on screen, then the save finds the file broken.
    assert s.model.state is State.FILE_ERROR
    assert s.model.note.startswith("Not saved: ")
    assert "NeMo" in written(s.model)
    assert s.path.read_text() == "not toml ["


def test_a_hand_edit_while_the_page_is_open_is_reloaded_and_the_change_made_to_it(tmp_path: Path) -> None:
    s = stand(tmp_path)
    s.path.write_text(dictionary.encode(dictionary.add_term(dictionary.check(TERMS), "Pixi")))
    assert s.model.remove(["NeMo"]) == ""
    assert s.model.note == RELOADED_LINE
    assert [t.written for t in dictionary.parse(s.path.read_text()).terms] == ["400 IM", "README", "Linear", "Pixi"]
    assert "Pixi" in written(s.model)


def test_every_page_edit_and_its_undo_keep_the_files_comments(tmp_path: Path) -> None:
    text = dictionary.encode(dictionary.check(TERMS)).replace("\n[[term]]", "\n# a term\n[[term]]")
    s = stand(tmp_path, text="# mine\n" + text)
    kept = s.path.read_text().count("#")
    assert s.model.set_replace_common("README", replace_common=True) == ""
    assert s.model.rename("NeMo", "NeMo 2") == ""
    assert s.model.set_forms("400 IM", ["former IM", "for IM"]) == ""
    assert s.model.remove(["Linear"]) == ""
    assert s.path.read_text().count("#") == kept - 1  # The removed term's own comment went with it.
    for undo, _name in list(reversed(s.undos)):
        undo()
    assert s.path.read_text().count("#") == kept - 1  # An undone remove writes the term back without its comment.
    assert dictionary.parse(s.path.read_text()) == dictionary.check(TERMS)
    assert not any("comments" in line for line, _signal in s.model.lines())


def test_undo_and_redo_go_through_the_file(tmp_path: Path) -> None:
    s = stand(tmp_path)
    s.model.remove(["NeMo", "README"])
    undo, name = s.undos.pop()
    assert name == "Remove Terms"
    undo()
    assert [t.written for t in dictionary.parse(s.path.read_text()).terms] == [t.written for t in TERMS]
    redo, _ = s.undos.pop()  # The undo registered its own undo, which is Redo.
    redo()
    assert [t.written for t in dictionary.parse(s.path.read_text()).terms] == ["400 IM", "Linear"]


def test_search_and_sort(tmp_path: Path) -> None:
    model = stand(tmp_path).model
    model.search("former")
    assert written(model) == ["400 IM"]
    model.search("")
    model.sort(ui_dictionary.WRITTEN, ascending=True)
    assert written(model) == ["400 IM", "Linear", "NeMo", "README"]
    model.sort(ui_dictionary.NEWEST, ascending=False)
    assert written(model)[0] == "Linear"


def test_hiding_drops_the_past_texts_and_a_count_that_comes_back_late_is_dropped(tmp_path: Path) -> None:
    s = stand(tmp_path)
    model = s.model
    assert model.texts is not None
    late: list[Callable[[], None]] = []
    model.run = lambda job, done: late.append(lambda: done(job()))
    model.set_replace_common("README", replace_common=True)  # A recount starts and waits.
    model.close()
    assert (model.texts, model.matches) == (None, None)
    late[0]()
    assert (model.texts, model.matches) == (None, None)


def test_no_text_reaches_the_log_when_the_read_or_the_save_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = stand(tmp_path)
    model = s.model

    def fail() -> Any:
        raise ValueError(SENTINEL)

    monkeypatch.setattr(model.reader, "dictations", fail)
    model.close()
    model.open()
    monkeypatch.setattr(model.store, "save", lambda _change, **_kw: fail())  # A failure the job does not expect.
    model.remove(["NeMo"])
    assert s.log.lines == [
        ("error", "ui.error", {"where": "dictionary.matches", "error_type": "ValueError"}),
        ("error", "ui.error", {"where": "dictionary.save", "error_type": "ValueError"}),
    ]
    assert SENTINEL not in repr(s.log.lines)
    assert SENTINEL not in repr(model.lines())


def page_for(s: Stand) -> DictionaryPage:
    page = DictionaryPage(lambda _page: s.model)
    s.model.changed = page.refresh
    s.model.register_undo = page.register_undo
    page.view()
    page.refresh()
    return page


def cell(page: DictionaryPage, column: str, row: int) -> Any:
    """Return the control centred in a cell view."""
    return page.control_at(page.table.columnWithIdentifier_(column), row)


def texts_under(view: Any) -> list[str]:
    found = [str(view.stringValue())] if view.isKindOfClass_(AppKit.NSTextField) else []
    for sub in view.subviews():
        found += texts_under(sub)
    return found


def buttons_under(view: Any, title: str) -> list[Any]:
    found = [view] if view.isKindOfClass_(AppKit.NSButton) and str(view.title()) == title else []
    for sub in view.subviews():
        found += buttons_under(sub, title)
    return found


def test_the_table_has_four_columns_and_a_common_word_term_offers_replace_anyway(tmp_path: Path) -> None:
    page = page_for(stand(tmp_path))
    table = page.table
    titles = [str(c.title()) for c in table.tableColumns()]
    assert titles == ["Written as", "Heard as", "Common word", "Used in"]
    assert table.rowHeight() == ui_dictionary.ui_design.ROW_DICTIONARY_PT
    assert table.numberOfRows() == len(TERMS)
    assert cell(page, ui_dictionary.WRITTEN, 1).stringValue() == "README"
    assert list(cell(page, ui_dictionary.HEARD, 1).objectValue()) == ["read me"]
    replace_common = cell(page, ui_dictionary.COMMON, 1)
    assert (replace_common.title(), replace_common.state()) == ("Replace anyway", AppKit.NSControlStateValueOff)
    assert replace_common.toolTip() == "A common word: replaced only when you allow it."
    assert not cell(page, ui_dictionary.COMMON, 3).isKindOfClass_(AppKit.NSButton)  # 400 IM has nothing there.
    assert cell(page, ui_dictionary.MATCHES, 1).title() == "1"
    words = texts_under(page.view())
    assert FOOTNOTE in words
    assert not [w for w in words if "Held" in w]


def test_every_cell_is_centred_on_its_row_and_the_columns_fit_the_narrowest_content(tmp_path: Path) -> None:
    page = page_for(stand(tmp_path))
    table = page.table
    centres = []
    for ident in (ui_dictionary.WRITTEN, ui_dictionary.HEARD, ui_dictionary.COMMON, ui_dictionary.MATCHES):
        control = cell(page, ident, 1)
        control.superview().layoutSubtreeIfNeeded()
        frame = control.frame()
        centres.append(frame.origin.y + frame.size.height / 2)
    holder = control.superview().frame()
    assert all(abs(c - holder.size.height / 2) <= 1 for c in centres), centres
    narrowest = ui_window.CONTENT_MIN_PT - 2 * ui_dictionary.ui_design.MARGIN
    slack = AppKit.NSTableColumnAutoresizingMask
    mins = sum(c.minWidth() if c.resizingMask() & slack else c.width() for c in table.tableColumns())
    assert mins <= narrowest


def test_the_cells_edit_the_model(tmp_path: Path) -> None:
    s = stand(tmp_path)
    page = page_for(s)
    replace_common = cell(page, ui_dictionary.COMMON, 1)
    replace_common.setState_(AppKit.NSControlStateValueOn)
    page.target.replaceCommonClicked_(replace_common)
    assert s.model.dictionary.find("README") == Term("README", ("read me",), replace_common=True)
    field_ = cell(page, ui_dictionary.WRITTEN, 2)
    field_.setStringValue_("NeMo")  # Row 2 is NeMo already, so there is nothing to save.
    page.target.writtenEdited_(field_)
    field_ = cell(page, ui_dictionary.WRITTEN, 2)
    field_.setStringValue_("README")
    page.target.writtenEdited_(field_)
    assert page.invalid == {(ui_dictionary.WRITTEN, "NeMo"): "Already in the dictionary"}
    outlined = cell(page, ui_dictionary.WRITTEN, 2)
    assert (outlined.toolTip(), outlined.layer().borderWidth()) == ("Already in the dictionary", 1.0)


def test_delete_and_the_context_menu_remove_and_cmd_z_puts_back(tmp_path: Path) -> None:
    s = stand(tmp_path)
    page = page_for(s)
    page.table.selectRowIndexes_byExtendingSelection_(AppKit.NSIndexSet.indexSetWithIndex_(0), False)
    delete = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(  # noqa: E501
        AppKit.NSEventTypeKeyDown,
        (0, 0),
        0,
        0,
        0,
        None,
        "\x7f",
        "\x7f",
        False,  # Not a repeat.
        ui_dictionary.DELETE_KEYS[0],
    )
    page.table.keyDown_(delete)
    support.spin(0.01)  # The undo manager groups by run-loop turn, so one turn is one Cmd-Z.
    assert written(s.model) == ["README", "NeMo", "400 IM"]
    assert page.table.menu().itemArray()[0].title() == "Remove"
    page.table.selectRowIndexes_byExtendingSelection_(AppKit.NSIndexSet.indexSetWithIndex_(2), False)
    page.target.removeClicked_(None)
    support.spin(0.01)
    assert written(s.model) == ["README", "NeMo"]
    manager = page.undo_manager()
    assert manager.undoActionName() == "Remove Term"
    manager.undo()
    support.spin(0.01)
    manager.undo()
    support.spin(0.01)
    assert written(s.model) == ["Linear", "README", "NeMo", "400 IM"]
    manager.redo()
    assert written(s.model) == ["README", "NeMo", "400 IM"]


def test_the_empty_state_and_the_no_match_state(tmp_path: Path) -> None:
    s = stand(tmp_path, terms=())
    page = page_for(s)
    assert page.table.enclosingScrollView().isHidden()
    assert "No terms yet" in texts_under(page.view())
    (tmp_path / "other").mkdir()
    s2 = stand(tmp_path / "other")
    page = page_for(s2)
    page.search("zzz")
    assert "No term matches" in texts_under(page.view())


def test_a_click_on_matches_builds_the_before_and_after_list(tmp_path: Path) -> None:
    page = page_for(stand(tmp_path))
    page.target.matchesClicked_(cell(page, ui_dictionary.MATCHES, 1))
    shown = texts_under(page.popover.contentViewController().view())
    assert shown == [
        ui_dictionary.EXAMPLES_QUESTION,
        "Before",
        TEXTS[1],
        "After",
        "Open the README and check the linear ramp.",
        "Past dictations stay as they were.",
    ]
    (no,) = buttons_under(page.popover.contentViewController().view(), "No")
    page.target.noClicked_(no)
    assert page.popover is None
    assert dictionary.parse(page.model.store.path.read_text()).find("README") == Term("README")
    page.hidden()
    assert page.popover is None
    assert page.model.texts is None


def test_a_file_error_shows_its_line_and_no_cell_is_editable(tmp_path: Path) -> None:
    s = stand(tmp_path, text="not toml [")
    page = page_for(s)
    assert any(t.startswith(f"{s.path}: not TOML") for t in texts_under(page.view()))
    s.model.dictionary = dictionary.check(TERMS)  # As if these were the last good terms before the file broke.
    page.refresh()
    assert not cell(page, ui_dictionary.WRITTEN, 0).isEditable()
    assert not cell(page, ui_dictionary.HEARD, 0).isEditable()


def spin_until(done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + SPIN_LIMIT_S
    while not done() and time.monotonic() < deadline:
        support.spin(0.02)
    assert done()


@support.screen
def test_the_page_shows_on_screen_and_closes(tmp_path: Path) -> None:
    runloop.use_accessory_policy()
    shell = ui_window.Shell(
        {"dictionary": dictionary_demo.demo_page(tmp_path)},
        demo.stand_in_actions(lambda: None),
    )
    try:
        shell.show_automatically("dictionary")
        end = time.monotonic() + SCREEN_S
        runloop.run_main_loop(lambda: time.monotonic() >= end)
        assert shell.is_open
        page = shell.page()
        assert isinstance(page, DictionaryPage)
        assert page.table.numberOfRows() == len(dictionary_demo.DEMO_TERMS)
    finally:
        shell.close()
    runloop.run_main_loop(lambda: True)
    assert not shell.is_open


def test_the_subtitle_counts_terms_and_once_counted_what_they_would_change(tmp_path: Path) -> None:
    one = stand(tmp_path, TERMS[:1])
    assert one.model.subtitle() == "1 term · changes 1 of 4 past dictations"
    one.model.matches = None
    assert one.model.subtitle() == "1 term"


def test_a_count_that_beats_the_files_read_waits_for_it(tmp_path: Path) -> None:
    s = stand(tmp_path)
    queued: list[Callable[[], None]] = []

    class QueuedWriter(SyncWriter):
        @override
        def submit(self, job: Callable[[], object], done: Callable[[object], None]) -> None:
            queued.append(lambda: SyncWriter.submit(self, job, done))

    model = s.model
    model.writer = QueuedWriter()
    model.close()
    model.state = State.LOADING
    model.open()  # The count runs at once, and the read waits on the writer.
    assert model.matches is None
    queued.pop()()
    assert model.matches is not None
    assert model.matches.counts["400 IM"] == 1
