from __future__ import annotations

import hashlib
import io
import json
import os
import random
import re
import stat
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
import sqlcipher3

from secretarybird import store
from secretarybird.saving import FLAC_SUBTYPE
from secretarybird.store import Correction, CorrectionError, Saver
from tests import support

_files = support.only_tmp_files

KEY = bytes(range(32))
OTHER = bytes(range(1, 33))
RATE = 16_000
SENTINEL = "Zebra quartz sentinel 7731 dictated words"
TEXT = "We ship the former IM fix after lunch."
START = TEXT.index("former IM")
FIX = Correction("d-1", START, START + len("former IM"), "former IM", "400 IM")


def flac(seconds: float, seed: int) -> tuple[bytes, np.ndarray]:
    """Return FLAC bytes of seeded noise at 16 kHz and 16-bit, and the samples they decode to."""
    samples = np.random.default_rng(seed).uniform(-0.5, 0.5, round(seconds * RATE)).astype(np.float32)
    buffer = io.BytesIO()
    sf.write(buffer, samples, RATE, subtype=FLAC_SUBTYPE, format="FLAC")
    data = buffer.getvalue()
    back, _ = sf.read(io.BytesIO(data), dtype="float32")
    return data, back


def record(ident: str, text: str = TEXT, **fields: object) -> dict[str, Any]:
    return {"id": ident, "time": "2026-11-27T10:15:00+00:00", "outcome": "pasted", "text": text, **fields}


def made(folder: Path) -> store.Connection:
    store.create(folder, KEY)
    return store.connect(folder, KEY, write=True)


def files(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir()}


def seeded_record(rng: random.Random, number: int) -> dict[str, Any]:
    words = ["héllo", "naïve", "日本語", "emoji 🎙", 'quote " and \\', "tab\tnew\nline", "", "plain"]
    value: Any = rng.choice([None, True, False, rng.randint(-5, 10**9), rng.random() * 1000, rng.choice(words)])
    return record(
        f"20261127-101500-{number:08x}",
        " ".join(rng.choice(words) for _ in range(rng.randint(0, 12))),
        app={"name": rng.choice(words), "bundle_id": "com.example.app"},
        reason=rng.choice(words),
        duration_ms=rng.random() * 5000,
        timings_ms={"release_to_paste": rng.random() * 900},
        levels={"peak": rng.random(), "rms_dbfs": -rng.random() * 60},
        extra=value,
        joined=rng.choice([True, False]),
        changes=[{"start": 0, "end": 2, "heard": rng.choice(words), "written": rng.choice(words), "tier": 2}]
        if rng.random() < 0.5
        else [],
    )


def test_a_dictation_and_its_audio_read_back_field_for_field_and_byte_for_byte(tmp_path: Path) -> None:
    db = made(tmp_path)
    rng = random.Random(7)  # Seeded so it is reproducible. It is not a secret.
    sounds = [(None, None), flac(0.1, 1), flac(3.0, 2), flac(300.0, 3)]
    kept = []
    for number in range(200):
        data, samples = sounds[number % len(sounds)] if number < len(sounds) else sounds[number % 2]
        item = seeded_record(rng, number)
        store.add_dictation(db, item, data)
        kept.append((item, data, samples))
    back = store.records(db, text=True)
    assert back == [item for item, _, _ in kept]
    for item, data, samples in kept:
        assert store.audio(db, item["id"]) == data
        if data is not None and samples is not None:
            decoded, _ = sf.read(io.BytesIO(store.audio(db, item["id"]) or b""), dtype="float32")
            assert np.array_equal(decoded, samples)  # The model hears exactly what is stored.


def test_a_record_never_holds_its_text_changes_or_audio_and_a_reader_without_text_gets_none(tmp_path: Path) -> None:
    db = made(tmp_path)
    changes = [{"start": 12, "end": 21, "heard": "former IM", "written": "400 IM", "tier": 2}]
    store.add_dictation(db, record("d-1", audio="audio/d-1.flac", changes=changes), b"fLaC")
    (row,) = store.records(db, text=False)
    assert not {"text", "changes", "audio"} & set(row)
    (stored,) = db.execute("SELECT record FROM dictations").fetchone()
    assert not {"text", "changes"} & set(json.loads(stored))
    assert store.records(db, text=True)[0]["changes"] == changes
    for key in ("text", "changes", "audio"):
        with pytest.raises(sqlcipher3.IntegrityError):
            db.execute(
                "INSERT INTO dictations (id, text, changes, record) VALUES ('d-2', '', '[]', ?)",
                (json.dumps({key: "x"}),),
            )


def test_create_makes_the_one_schema_with_incremental_vacuum_and_a_probe_refuses_any_other(tmp_path: Path) -> None:
    db = made(tmp_path)
    assert db.execute("PRAGMA user_version").fetchone() == (store.SCHEMA_VERSION,)
    assert db.execute("PRAGMA auto_vacuum").fetchone() == (2,)  # 2 means incremental.
    store.probe(tmp_path, KEY)
    db.execute(f"PRAGMA user_version = {store.SCHEMA_VERSION + 1}")
    db.close()
    with pytest.raises(store.SchemaError, match=r"move secretarybird\.db, -wal and -shm out of the folder"):
        store.probe(tmp_path, KEY)


def test_start_over_sets_the_history_aside_whole_and_never_deletes_it(tmp_path: Path) -> None:
    made(tmp_path).close()
    store.wal_path(tmp_path).write_bytes(b"wal")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.name.startswith(store.DB_FILE)}
    aside = store.set_aside(tmp_path, "2026-11-28 18.30.00")
    assert aside == tmp_path / "set aside 2026-11-28 18.30.00"
    assert {p.name: p.read_bytes() for p in aside.iterdir()} == before
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(store.DB_FILE)]
    assert stat.S_IMODE(aside.stat().st_mode) == 0o700
    store.probe(aside, KEY)  # The set-aside history still opens with its own key.


# The schema version and the hash of its text.
FROZEN_SCHEMA = (1, "d9d0e5776a634e9df3965993fc5c7501ce347e5b9703e45c0e9b340f058ac2fe")


def test_schema_1_is_frozen_for_release_builds() -> None:
    # A history opens only with its own schema.
    # Change this pin only together with a step-up from 1 that ships with it.
    schema = hashlib.sha256(" ".join(store.SCHEMA.split()).encode()).hexdigest()
    assert (store.SCHEMA_VERSION, schema) == FROZEN_SCHEMA


def test_a_nan_level_or_a_value_json_cannot_hold_is_cleaned_and_the_dictation_kept_whole(tmp_path: Path) -> None:
    db = made(tmp_path)
    data = flac(0.1, 5)[0]
    bad = record("d-1", levels={"peak": float("nan"), "rms_dbfs": float("-inf"), "clipped": 3}, odd=object())
    store.add_dictation(db, bad, data)
    (row,) = store.records(db, text=True)
    assert (row["text"], row["levels"]) == (TEXT, {"peak": None, "rms_dbfs": None, "clipped": 3})
    assert "odd" not in row
    assert store.audio(db, "d-1") == data


def test_a_dictation_the_file_can_never_take_is_dropped_and_holds_back_nothing(tmp_path: Path) -> None:
    store.create(tmp_path, KEY)
    saver = Saver(tmp_path, KEY)
    logged = support.Logged()
    assert saver.save({"text": SENTINEL}, None) is not None  # Without an id, the record can never be a row.
    assert saver.unsaved == []
    assert saver.save(record("d-2"), None) is None
    assert [r["id"] for r in store.records(store.connect(tmp_path, KEY, write=False), text=False)] == ["d-2"]
    assert ("error", "history.dropped", {"dictation": None, "why": "KeyError"}) in logged.lines
    assert SENTINEL not in repr(logged.lines)


def test_a_save_that_cannot_get_its_turn_gives_up_and_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store.create(tmp_path, KEY)
    monkeypatch.setattr(store, "SAVE_WAIT_S", 0.05)
    saver = Saver(tmp_path, KEY)
    saver._lock.acquire()
    try:
        assert isinstance(saver.save(record("d-1"), None), TimeoutError)
        assert saver.close() == 0
    finally:
        saver._lock.release()


@pytest.mark.parametrize("umask", [0o022, 0o077])
def test_every_connection_runs_the_pragmas_and_every_file_is_owner_only(tmp_path: Path, umask: int) -> None:
    folder = tmp_path / "Secretarybird"
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)  # Older versions made the folder with this mode.
    old = os.umask(umask)
    try:
        db = made(folder)
        store.add_dictation(db, record("d-1"), b"x")
    finally:
        os.umask(old)
    read = {name: db.execute(f"PRAGMA {name}").fetchone()[0] for name, _ in store.PRAGMAS}
    pragmas = {
        "journal_mode": "wal",
        "synchronous": 2,
        "fullfsync": 1,
        "checkpoint_fullfsync": 1,
        "foreign_keys": 1,
        "secure_delete": 1,
    }
    assert read == pragmas
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    for name in (store.DB_FILE, store.DB_FILE + "-wal", store.DB_FILE + "-shm"):
        assert stat.S_IMODE((folder / name).stat().st_mode) == 0o600, name


def test_create_links_a_built_file_into_place_and_never_replaces_one(tmp_path: Path) -> None:
    (tmp_path / (store.DB_FILE + store.NEW_SUFFIX)).write_bytes(b"left by a crash")
    store.create(tmp_path, KEY)
    assert files(tmp_path) == {store.DB_FILE}  # The leftover is gone, and the WAL was checkpointed at the close.
    before = (tmp_path / store.DB_FILE).read_bytes()
    with pytest.raises(FileExistsError):
        store.create(tmp_path, OTHER)
    assert (tmp_path / store.DB_FILE).read_bytes() == before
    store.probe(tmp_path, KEY)


def test_a_crash_before_the_link_leaves_no_file_at_the_real_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*_args: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(store.os, "link", crash)
    with pytest.raises(KeyboardInterrupt):
        store.create(tmp_path, KEY)
    assert not (tmp_path / store.DB_FILE).exists()


def test_a_write_connection_never_creates_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(sqlcipher3.OperationalError) as raised:
        store.connect(tmp_path, KEY, write=True)
    assert store.error_name(raised.value) == "SQLITE_CANTOPEN"
    assert files(tmp_path) == set()


def test_a_wrong_key_is_not_a_database_and_a_read_only_probe_changes_neither_file(tmp_path: Path) -> None:
    db = made(tmp_path)
    store.add_dictation(db, record("d-1"), b"x")
    held = store.connect(tmp_path, KEY, write=False)  # An open reader keeps the WAL from being checkpointed away.
    db.close()
    wal = tmp_path / (store.DB_FILE + store.WAL_SUFFIX)
    before = ((tmp_path / store.DB_FILE).read_bytes(), wal.read_bytes())
    with pytest.raises(sqlcipher3.DatabaseError) as raised:
        store.probe(tmp_path, OTHER)
    assert store.error_name(raised.value) == store.NOT_A_DATABASE
    assert ((tmp_path / store.DB_FILE).read_bytes(), wal.read_bytes()) == before
    held.close()


def test_a_key_that_is_not_64_hex_is_refused_before_any_pragma(tmp_path: Path) -> None:
    class Bad:
        def hex(self) -> str:
            return "'; ATTACH 'x' AS y; --"

    store.create(tmp_path, KEY)
    with pytest.raises(ValueError, match="64 lowercase hex"):
        store.connect(tmp_path, Bad(), write=False)


def test_a_correction_is_checked_against_its_dictation_and_reads_back(tmp_path: Path) -> None:
    db = made(tmp_path)
    store.add_dictation(db, record("d-1"), None)
    store.add_correction(db, FIX)
    assert store.corrections(db) == [FIX]


@pytest.mark.parametrize(
    ("fix", "named"),
    [
        (Correction("d-9", START, START + 9, "former IM", "400 IM"), "no dictation has that id"),
        (Correction("d-1", START, START + 99, "former IM", "400 IM"), "outside the dictation's text"),
        (Correction("d-1", START + 1, START + 10, "former IM", "400 IM"), "heard words are not at those offsets"),
        (Correction("d-1", START, START + 9, "former IM", "  "), "written words are empty"),
        (Correction("d-1", START, START + 9, "former IM", "former IM"), "written words are the heard words"),
    ],
)
def test_a_correction_that_does_not_fit_is_refused_and_keeps_nothing(
    tmp_path: Path, fix: Correction, named: str
) -> None:
    db = made(tmp_path)
    store.add_dictation(db, record("d-1"), None)
    with pytest.raises(CorrectionError, match=named) as raised:
        store.add_correction(db, fix)
    assert "former" not in str(raised.value)
    assert not db.in_transaction
    assert store.corrections(db) == []


def test_a_correction_with_no_dictation_id_is_refused() -> None:
    with pytest.raises(CorrectionError, match="dictation id is empty"):
        store.check(TEXT, Correction("", START, START + 9, "former IM", "400 IM"))


def test_a_delete_takes_the_dictation_its_corrections_and_audio_and_leaves_the_others(tmp_path: Path) -> None:
    db = made(tmp_path)
    audio, _ = flac(3.0, 4)
    store.add_dictation(db, record("d-0"), b"fLaC")
    store.add_dictation(db, record("d-1"), audio)
    store.add_dictation(db, record("d-2"), None)
    store.add_correction(db, FIX)
    store.add_correction(db, replace(FIX, id="d-2"))
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    assert store.delete_dictation(db, "d-1")
    assert [r["id"] for r in store.records(db, text=True)] == ["d-0", "d-2"]
    assert store.audio(db, "d-1") is None
    assert store.audio(db, "d-0") == b"fLaC"
    assert store.corrections(db) == [replace(FIX, id="d-2")]
    assert db.execute("PRAGMA freelist_count").fetchone()[0] == 0  # The audio's pages have left the file.
    assert db.execute("PRAGMA page_count").fetchone()[0] < pages
    assert store.wal_path(tmp_path).stat().st_size == 0  # There is no copy of them in the -wal either.
    assert not db.in_transaction


def test_deleting_an_unknown_id_changes_nothing(tmp_path: Path) -> None:
    db = made(tmp_path)
    store.add_dictation(db, record("d-1"), b"fLaC")
    store.add_correction(db, FIX)
    assert not store.delete_dictation(db, "d-9")
    assert [r["id"] for r in store.records(db, text=False)] == ["d-1"]
    assert store.corrections(db) == [FIX]


class FailsOn:
    """Wrap a connection so a statement starting with `failing` raises, as a full disk would."""

    def __init__(self, db: store.Connection, failing: str) -> None:
        self.db, self.failing = db, failing

    @property
    def in_transaction(self) -> bool:
        return bool(self.db.in_transaction)

    def execute(self, sql: str, *args: Any) -> Any:
        if sql.startswith(self.failing):
            raise sqlcipher3.OperationalError("database or disk is full")
        return self.db.execute(sql, *args)


def test_a_delete_is_one_transaction_so_a_failure_keeps_the_corrections_too(tmp_path: Path) -> None:
    db = made(tmp_path)
    store.add_dictation(db, record("d-1"), b"fLaC")
    store.add_correction(db, FIX)
    with pytest.raises(sqlcipher3.OperationalError):
        store.delete_dictation(FailsOn(db, "DELETE FROM dictations"), "d-1")
    assert not db.in_transaction
    assert store.corrections(db) == [FIX]
    assert store.audio(db, "d-1") == b"fLaC"


def test_forget_lets_an_unsaved_dictation_go_so_no_retry_writes_it(tmp_path: Path) -> None:
    store.create(tmp_path, KEY)
    (tmp_path / store.DB_FILE).chmod(0o400)
    saver = Saver(tmp_path, KEY)
    saver.save(record("d-1"), None)
    saver.save(record("d-2"), None)
    assert saver.forget("d-1")
    assert not saver.forget("d-9")
    writable_again(tmp_path)
    assert saver.close() == 0
    db = store.connect(tmp_path, KEY, write=False)
    assert [r["id"] for r in store.records(db, text=False)] == ["d-2"]


def no_new_files(folder: Path) -> tuple[set[str], set[str]]:
    return files(folder), files(Path(tempfile.gettempdir()))


def failure_then_both_saved(folder: Path, saver: Saver, cause: str, fix: Any) -> None:
    logged = support.Logged()
    before = no_new_files(folder)
    error = saver.save(record("d-1", SENTINEL), flac(3.0, 1)[0])
    assert error is not None
    assert store.error_name(error) == cause
    assert [u.record["id"] for u in saver.unsaved] == ["d-1"]
    fix()
    assert saver.save(record("d-2", SENTINEL), None) is None
    assert saver.unsaved == []
    db = store.connect(folder, KEY, write=False)
    assert [r["id"] for r in store.records(db, text=False)] == ["d-1", "d-2"]
    db.close()
    after = no_new_files(folder)
    assert after[0] - before[0] <= {store.DB_FILE + "-wal", store.DB_FILE + "-shm"}
    assert not {name for name in after[1] - before[1] if "secretarybird" in name.lower()}
    assert SENTINEL not in repr(logged.lines)


def test_a_full_disk_keeps_the_dictation_in_memory_and_the_next_save_writes_both_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.create(tmp_path, KEY)
    real, capped = store.connect, [True]

    def connect(*args: Any, **kwargs: Any) -> store.Connection:
        connection = real(*args, **kwargs)
        if capped:
            (pages,) = connection.execute("PRAGMA page_count").fetchone()
            connection.execute(f"PRAGMA max_page_count = {pages + 2}")  # Act as a disk with two pages left.
        return connection

    monkeypatch.setattr(store, "connect", connect)
    failure_then_both_saved(tmp_path, Saver(tmp_path, KEY), store.DISK_FULL, capped.clear)


def test_a_held_writer_gives_busy_and_the_next_save_writes_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.create(tmp_path, KEY)
    monkeypatch.setattr(store, "BUSY_TIMEOUT_S", 0.05)
    other = store.connect(tmp_path, KEY, write=True)
    other.execute("BEGIN IMMEDIATE")
    failure_then_both_saved(tmp_path, Saver(tmp_path, KEY), "SQLITE_BUSY", lambda: other.execute("ROLLBACK"))
    other.close()


def writable_again(folder: Path) -> None:
    """Make the file, and the -wal and -shm that took its read-only mode, writable again."""
    for path in folder.glob(f"{store.DB_FILE}*"):
        path.chmod(0o600)


def test_a_read_only_file_gives_readonly_and_the_next_save_writes_both(tmp_path: Path) -> None:
    store.create(tmp_path, KEY)
    (tmp_path / store.DB_FILE).chmod(0o400)
    failure_then_both_saved(tmp_path, Saver(tmp_path, KEY), "SQLITE_READONLY", lambda: writable_again(tmp_path))


def test_past_the_limit_the_oldest_unsaved_goes_and_the_quit_counts_the_rest(tmp_path: Path) -> None:
    store.create(tmp_path, KEY)
    (tmp_path / store.DB_FILE).chmod(0o400)
    saver = Saver(tmp_path, KEY)
    logged = support.Logged()
    for number in range(store.UNSAVED_LIMIT + 2):
        assert saver.save(record(f"d-{number}", SENTINEL), None) is not None
    assert saver.unsaved[0].record["id"] == "d-2"
    assert len(saver.unsaved) == store.UNSAVED_LIMIT
    assert saver.close() == store.UNSAVED_LIMIT
    assert ("error", "history.lost", {"count": store.UNSAVED_LIMIT}) in logged.lines
    assert logged.events().count("history.dropped") == 2
    assert SENTINEL not in repr(logged.lines)


def test_an_id_saved_already_is_saved_not_lost(tmp_path: Path) -> None:
    store.create(tmp_path, KEY)
    saver = Saver(tmp_path, KEY)
    logged = support.Logged()
    assert saver.save(record("d-1"), None) is None
    assert saver.save(record("d-1"), None) is None  # First a hang's save, then the dictation's own save.
    assert saver.save(record("d-2"), None) is None
    assert saver.close() == 0
    assert "history.dropped" not in logged.events()


def test_the_quit_saves_what_the_last_retry_can(tmp_path: Path) -> None:
    store.create(tmp_path, KEY)
    (tmp_path / store.DB_FILE).chmod(0o400)
    saver = Saver(tmp_path, KEY)
    saver.save(record("d-1"), None)
    writable_again(tmp_path)
    assert saver.close() == 0
    db = store.connect(tmp_path, KEY, write=False)
    assert [r["id"] for r in store.records(db, text=False)] == ["d-1"]


def test_a_save_from_another_thread_takes_its_turn_and_writes(tmp_path: Path) -> None:
    store.create(tmp_path, KEY)
    saver = Saver(tmp_path, KEY)
    threads = [threading.Thread(target=saver.save, args=(record(f"d-{n}"), b"x")) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    db = store.connect(tmp_path, KEY, write=False)
    assert sorted(r["id"] for r in store.records(db, text=False)) == [f"d-{n}" for n in range(8)]


def test_one_writer_a_corrections_writer_and_four_readers_run_together(tmp_path: Path) -> None:
    store.create(tmp_path, KEY)
    errors: list[BaseException] = []
    waits: list[float] = []
    stop = threading.Event()
    blob = flac(1.0, 9)[0]

    def guarded(work: Any) -> Any:
        def run() -> None:
            try:
                work()
            except BaseException as error:
                errors.append(error)

        return run

    def writer() -> None:
        saver = Saver(tmp_path, KEY)
        for number in range(300):
            started = time.monotonic()
            assert saver.save(record(f"d-{number}"), blob) is None
            waits.append(time.monotonic() - started)
        stop.set()

    def corrector() -> None:
        db = store.connect(tmp_path, KEY, write=True)
        done = 0
        while done < 100 and not stop.is_set():
            found = db.execute("SELECT id FROM dictations ORDER BY seq DESC LIMIT 1").fetchone()
            if found is not None and not db.execute("SELECT 1 FROM corrections WHERE dictation = ?", found).fetchone():
                store.add_correction(db, Correction(found[0], START, START + 9, "former IM", "400 IM"))
                done += 1
            time.sleep(0.001)

    def reader() -> None:
        db = store.connect(tmp_path, KEY, write=False)
        while not stop.is_set():
            store.records(db, text=True)
            store.corrections(db)

    threads = [threading.Thread(target=guarded(w)) for w in (writer, corrector, reader, reader, reader, reader)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert errors == []
    assert max(waits) < store.BUSY_TIMEOUT_S / 10


def test_a_connection_used_on_another_thread_raises(tmp_path: Path) -> None:
    db = made(tmp_path)
    raised: list[BaseException] = []

    def use() -> None:
        try:
            db.execute("SELECT 1")
        except sqlcipher3.ProgrammingError as error:
            raised.append(error)

    thread = threading.Thread(target=use)
    thread.start()
    thread.join()
    assert len(raised) == 1


def test_no_file_holds_the_text_the_audio_or_a_sqlite_header(tmp_path: Path) -> None:
    data = flac(3.0, 4)[0]
    db = made(tmp_path)
    reader = store.connect(tmp_path, KEY, write=False)
    store.add_dictation(db, record("d-1", SENTINEL), data)
    store.add_correction(db, Correction("d-1", 0, 5, SENTINEL[:5], "Zebras"))
    markers = (SENTINEL.encode(), SENTINEL.encode("utf-16-le"), b"fLaC", b"SQLite format 3", data[:64])
    for phase in ("open", "closed"):
        found = sorted(files(tmp_path))
        assert set(found) <= {store.DB_FILE, store.DB_FILE + "-wal", store.DB_FILE + "-shm"}
        for name in found:
            content = (tmp_path / name).read_bytes()
            assert not [m for m in markers if m in content], (phase, name)
        if phase == "open":
            reader.close()
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.close()


def test_only_the_store_imports_sqlcipher_or_names_the_file_and_nothing_imports_stdlib_sqlite() -> None:
    sources = support.sources()
    assert {n for n, s in sources.items() if "sqlcipher3" in support.imported_names(s)} == {"store"}
    assert {n for n, s in sources.items() if "sqlite3" in support.imported_names(s)} == set()
    named = {n for n, s in sources.items() if re.search(rf'(?<!ACCOUNT = )"{re.escape(store.DB_FILE)}"', s)}
    assert named == {"store"}  # dbkey's KEY_ACCOUNT is the Keychain item's name, not the file's name.
    assert {n for n, s in sources.items() if "DB_FILE" in s} == {"store"}
