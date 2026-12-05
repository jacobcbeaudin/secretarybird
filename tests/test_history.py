from __future__ import annotations

import ast
import threading
from datetime import UTC, date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import pytest

from secretarybird import history
from secretarybird.dbkey import Key
from secretarybird.dictation import Entry
from secretarybird.dictation import record as loop_record
from secretarybird.history import Dictation, Reader, Recent
from secretarybird.store import Correction
from tests import support

if TYPE_CHECKING:
    from pathlib import Path

_files = support.only_tmp_files

PACIFIC = timezone(timedelta(hours=-8))


def record(ident: str, text: str, when: str = "2026-11-27T10:42:00-08:00", **more: Any) -> dict[str, Any]:
    return {
        "id": ident,
        "time": when,
        "app": {"name": "Slack", "bundle_id": "com.tinyspeck.slackmacgap"},
        "outcome": "pasted",
        "reason": "",
        "text": text,
        "timings_ms": {"release_to_paste": 512.0},
        **more,
    }


def kept(folder: Path, records: list[dict[str, Any]], fixes: tuple[Correction, ...] = ()) -> Reader:
    saver = support.history_in(folder)
    for made in records:
        assert saver.save(made, None) is None
    reader = Reader(folder, support.TEST_KEY)
    for correction in fixes:
        reader.add_correction(correction)
    return reader


def test_the_records_are_read_oldest_first_with_their_fields(tmp_path: Path) -> None:
    reader = kept(
        tmp_path,
        [
            record("a", "We ship the 400 IM fix after lunch"),
            record("b", "café ✓", when="2026-11-27T10:43:00-08:00", outcome="copied"),
        ],
    )
    read = reader.dictations()
    assert read.problems == ()
    first, second = read.items
    assert first == Dictation(
        "a",
        datetime(2026, 11, 27, 10, 42, tzinfo=PACIFIC),
        "Slack",
        "com.tinyspeck.slackmacgap",
        "pasted",
        "",
        "We ship the 400 IM fix after lunch",
        timings_ms={"release_to_paste": 512.0},
    )
    assert (second.text, second.outcome, first.words) == ("café ✓", "copied", 8)


def test_a_read_that_fails_is_one_problem_by_its_error_name_and_never_a_text(tmp_path: Path) -> None:
    assert Reader(tmp_path, support.TEST_KEY).dictations().problems == (
        "the history could not be read: SQLITE_CANTOPEN",
    )
    kept(tmp_path, [record("a", "one secret line")])
    read = Reader(tmp_path, Key(bytes(32))).dictations()
    assert (read.items, read.problems) == ((), ("the history could not be read: SQLITE_NOTADB",))
    assert Reader(tmp_path, Key(bytes(32))).corrections().problems == read.problems


def test_records_with_few_fields_are_read(tmp_path: Path) -> None:
    records = [{"id": "old", "text": "hi", "app": {"name": "Notes"}}, {"id": "older"}]
    old, older = kept(tmp_path, records).dictations().items
    assert (old.app, old.time, old.outcome, old.timings_ms) == ("Notes", None, "", {})
    assert (older.text, older.app) == ("", "")


def fix(start: int, end: int, heard: str, wanted: str, ident: str = "a") -> Correction:
    return Correction(ident, start, end, heard, wanted)


def test_corrections_apply_only_where_the_heard_words_still_are() -> None:
    text = "the former IM fix for decode greedy"
    fixed = history.apply(
        text,
        [
            fix(4, 13, "former IM", "400 IM"),
            fix(22, 35, "decode greedy", "decode_greedy"),
            fix(0, 3, "a", "A"),  # Other words are there now.
            fix(30, 99, "x", "y"),  # This is past the end.
            fix(4, 10, "former", "Former"),  # This overlaps the first.
        ],
    )
    assert fixed.text == "the 400 IM fix for decode_greedy"
    assert [(s.start, s.end, s.heard) for s in fixed.spans] == [(4, 10, "former IM"), (19, 32, "decode greedy")]
    assert [fixed.text[s.start : s.end] for s in fixed.spans] == ["400 IM", "decode_greedy"]
    assert fixed.skipped == 3


def test_the_dictionarys_changes_come_first_and_a_correction_over_one_is_skipped(tmp_path: Path) -> None:
    text = "ship the former IM fix in the read me"
    changes = [{"start": 9, "end": 18, "heard": "former IM", "written": "400 IM", "tier": 2}, {"start": 0}]
    reader = kept(tmp_path, [record("a", text, changes=changes)], (fix(9, 15, "former", "Former"),))
    (made,) = reader.dictations().items
    assert made.text == text  # The model's text, which the offsets point into.
    assert made.changes == (fix(9, 18, "former IM", "400 IM", "a"),)  # A change of another shape is left out.
    shown = history.fixed(made, reader.corrections().items)
    assert (shown.text, shown.skipped) == ("ship the 400 IM fix in the read me", 1)
    assert history.recent_entry(made).text == "ship the 400 IM fix in the read me"  # Paste last pastes what was pasted.


def test_corrections_are_read_and_grouped_by_dictation(tmp_path: Path) -> None:
    reader = kept(tmp_path, [record("a", "one two"), record("b", "two")], (fix(0, 3, "one", "1"),))
    read = reader.corrections()
    assert history.by_dictation(read.items) == {"a": [fix(0, 3, "one", "1")]}
    assert read.problems == ()


def dictation(ident: str, text: str, app: str = "Slack", when: datetime | None = None) -> Dictation:
    return Dictation(ident, when, app, "", "pasted", "", text)


def test_search_matches_text_and_app_ignoring_case() -> None:
    items = [dictation("a", "Ship the 400 IM fix"), dictation("b", "lunch", app="Sublime Text")]
    assert [d.id for d in history.search(items, "  400 im ")] == ["a"]
    assert [d.id for d in history.search(items, "SUBLIME")] == ["b"]
    assert [d.id for d in history.search(items, "")] == ["a", "b"]


def test_days_are_grouped_newest_first_on_the_local_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    import time

    time.tzset()
    try:
        today = date(2026, 11, 27)
        items = [
            dictation("late-yesterday", "x", when=datetime(2026, 11, 27, 7, 30, tzinfo=UTC)),  # 23:30 local time.
            dictation("today", "x", when=datetime(2026, 11, 27, 10, 42, tzinfo=PACIFIC)),
            dictation("undated", "x"),
            dictation("tuesday", "x", when=datetime(2026, 11, 25, 9, 0, tzinfo=PACIFIC)),
            dictation("last-year", "x", when=datetime(2025, 11, 25, 9, 0, tzinfo=PACIFIC)),
        ]
        groups = [(label, [d.id for d in ds]) for label, ds in history.group_by_day(items, today)]
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    assert groups == [
        ("Today", ["today"]),
        ("Yesterday", ["late-yesterday"]),
        ("Wednesday 25 November", ["tuesday"]),
        ("Tuesday 25 November 2025", ["last-year"]),
        ("No date", ["undated"]),
    ]


def test_the_recent_store_keeps_the_newest_with_text_and_their_fixed_words(tmp_path: Path) -> None:
    records = [record(str(n), f"dictation {n}") for n in range(7)] + [record("x", "")]
    reader = kept(tmp_path, records, (fix(10, 11, "6", "six six", "6"),))
    recent = Recent()
    assert recent.seed(reader) == []
    assert [e.id for e in recent.newest()] == ["6", "5", "4", "3", "2"]
    last = recent.last()
    assert last is not None
    assert (last.text, last.words, last.app, last.time) == (
        "dictation six six",
        3,
        "Slack",
        datetime(2026, 11, 27, 10, 42, tzinfo=PACIFIC),
    )
    recent.add(history.recent_entry(dictation("new", "")))  # An entry with no text is not kept.
    recent.add(history.recent_entry(dictation("new", "the newest")))
    assert [e.id for e in recent.newest(2)] == ["new", "6"]
    recent.correct("new", history.recent_entry(dictation("new", "the newest one")))
    found = recent.find("new")
    assert found is not None
    assert found.text == "the newest one"


def test_the_recent_store_reads_only_the_newest_rows_and_their_corrections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = [record(str(n), f"dictation {n}") for n in range(8)] + [record("blank", " \n\t\u3000")]
    reader = kept(tmp_path, records, (fix(0, 9, "dictation", "D", "0"), fix(0, 9, "dictation", "D", "7")))
    asked: list[object] = []
    every = reader.corrections
    monkeypatch.setattr(reader, "dictations", lambda: pytest.fail("read every dictation"))
    monkeypatch.setattr(reader, "corrections", lambda ids=None: asked.append(ids) or every(ids))
    recent = Recent()
    assert recent.seed(reader) == []
    assert [e.id for e in recent.newest()] == ["7", "6", "5", "4", "3"]
    assert recent.newest()[0].text == "D 7"
    assert asked == [["7", "6", "5", "4", "3"]]


def test_the_reader_deletes_a_dictation_and_its_corrections_and_keeps_the_others(tmp_path: Path) -> None:
    saver = support.history_in(tmp_path)
    assert saver.save(record("a", "first words"), b"fLaC a") is None
    assert saver.save(record("b", "second words"), b"fLaC b") is None
    reader = kept(tmp_path, [], (fix(0, 5, "first", "1st"),))
    assert reader.delete_dictation("a")
    assert not reader.delete_dictation("a")
    assert [d.id for d in reader.dictations().items] == ["b"]
    assert reader.corrections().items == ()
    assert support.audio_in(tmp_path, "a") is None
    assert support.audio_in(tmp_path, "b") == b"fLaC b"


def test_the_recent_store_forgets_a_deleted_dictation(tmp_path: Path) -> None:
    recent = Recent()
    recent.seed(kept(tmp_path, [record(str(n), f"dictation {n}") for n in range(3)]))
    recent.forget("2")
    recent.forget("9")
    assert [e.id for e in recent.newest()] == ["1", "0"]
    assert recent.find("2") is None
    last = recent.last()
    assert last is not None
    assert last.id == "1"


def test_the_recent_store_is_safe_across_threads() -> None:
    recent = Recent()
    workers = [
        threading.Thread(
            target=lambda n=n: [recent.add(history.recent_entry(dictation(f"{n}-{i}", "x"))) for i in range(200)]
        )
        for n in range(4)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert len(recent.newest()) == history.RECENT_KEEP


def test_a_dictation_is_made_from_the_loops_own_record() -> None:

    entry = Entry("20261127-104200-ab12", "2026-11-27T10:42:00-08:00", text="hello there", outcome="pasted")
    made = Dictation.from_record(loop_record(entry))
    assert made is not None
    assert (made.id, made.text, made.time) == (
        "20261127-104200-ab12",
        "hello there",
        datetime(2026, 11, 27, 10, 42, tzinfo=PACIFIC),
    )


def test_no_module_writes_a_flac_npy_or_jsonl_file() -> None:
    """Check that no plaintext reaches disk, because audio and records live only in the encrypted history."""
    bundled = {"librispeech-1089-134686-0014.flac"}  # The check's clip.
    for name, source in support.sources().items():
        nodes = ast.walk(ast.parse(source))
        strings = {n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)} - bundled
        assert not {v for v in strings if v.endswith((".flac", ".npy", ".jsonl"))}, name
