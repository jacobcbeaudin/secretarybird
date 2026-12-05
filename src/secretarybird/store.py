"""Keep the history in one owner-only SQLCipher database that is never plaintext on disk, with temp tables in memory."""

from __future__ import annotations

import json
import math
import os
import re
import threading
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import quote

import sqlcipher3

from secretarybird.logs import log
from secretarybird.private import PRIVATE_DIR_MODE, make_private_folder, private_opener
from secretarybird.saving import sync_folder

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator, Sequence

DATA_FOLDER = Path("~/Library/Application Support/Secretarybird").expanduser()
DB_FILE = "secretarybird.db"
SET_ASIDE_PREFIX = "set aside "  # Start Over's folder name is this prefix followed by its time.
NEW_SUFFIX = ".new"  # A new history is built under this name, then linked to DB_FILE.
WAL_SUFFIX = "-wal"
SHM_SUFFIX = "-shm"
BUSY_TIMEOUT_S = 5.0
UNSAVED_LIMIT = 20  # Unsaved dictations kept in memory. Past this limit the oldest is dropped.
KEY_HEX = re.compile(r"[0-9a-f]{64}")
NOT_A_DATABASE = "SQLITE_NOTADB"  # A wrong key and a damaged first page give the same error.
DISK_FULL = "SQLITE_FULL"
PRAGMAS = (
    ("journal_mode", "WAL"),  # Readers never block the writer.
    ("synchronous", "FULL"),  # A commit is durable when it returns.
    ("fullfsync", "ON"),  # Needed because macOS's fsync leaves data in the drive's cache.
    ("checkpoint_fullfsync", "ON"),
    ("foreign_keys", "ON"),
    ("secure_delete", "ON"),  # Zero freed bytes so that a deleted dictation's pages hold nothing.
)  # Applied to every read-write connection, after the key.
SCHEMA_VERSION = 1  # Frozen while released builds hold histories. tests/test_store.py pins SCHEMA's text.
SCHEMA = """
    CREATE TABLE dictations (
        seq    INTEGER PRIMARY KEY,
        id     TEXT NOT NULL UNIQUE,
        text    TEXT NOT NULL,
        changes TEXT NOT NULL CHECK (json_type(changes) = 'array'),
        record  TEXT NOT NULL
            CHECK (json_valid(record) AND json_type(record, '$.text') IS NULL
                   AND json_type(record, '$.changes') IS NULL AND json_type(record, '$.audio') IS NULL),
        audio   BLOB
    ) STRICT;
    CREATE TABLE corrections (
        seq INTEGER PRIMARY KEY,
        dictation TEXT NOT NULL REFERENCES dictations(id),
        start INTEGER NOT NULL,
        end INTEGER NOT NULL,
        heard TEXT NOT NULL,
        written TEXT NOT NULL,
        CHECK (0 <= start AND start < end)
    ) STRICT;
"""  # Audio is the last column, so a select without it never reads the BLOB's pages.
TEXT_FIELDS = frozenset({"text", "changes", "audio"})  # These have their own columns and are never in `record`'s JSON.
SAVE_WAIT_S = 2.0  # Give up after this long so that a quit always ends.

type Connection = sqlcipher3.Connection
Error = cast("type[Exception]", sqlcipher3.Error)
Refused = cast("type[Exception]", sqlcipher3.IntegrityError)  # Raised for a duplicate id or a failed CHECK.


class Key(Protocol):
    def hex(self) -> str: ...


def error_name(error: BaseException) -> str:
    """Return SQLite's name for an error (such as SQLITE_NOTADB), or the exception's type name."""
    return str(getattr(error, "sqlite_errorname", "") or type(error).__name__)


def db_path(folder: Path) -> Path:
    return folder / DB_FILE


def wal_path(folder: Path) -> Path:
    return folder / (DB_FILE + WAL_SUFFIX)


def set_aside(folder: Path, stamp: str) -> Path:
    """Move the history's files into a new private folder beside them. This never deletes a file."""
    aside = folder / f"{SET_ASIDE_PREFIX}{stamp}"
    make_private_folder(aside)
    moved = 0
    for name in (DB_FILE, DB_FILE + WAL_SUFFIX, DB_FILE + SHM_SUFFIX):
        if (folder / name).exists():
            (folder / name).rename(aside / name)
            moved += 1
    sync_folder(folder)
    log.info("history.set_aside", files=moved)
    return aside


def _hex(key: Key) -> str:
    hex_key = key.hex()
    if not KEY_HEX.fullmatch(hex_key):
        raise ValueError("the key is not 64 lowercase hex characters")
    return hex_key


def _opened(connection: Connection, hex_key: str, first: tuple[str, ...], then: tuple[str, ...]) -> Connection:
    """Run the key, then `first`, then a read that fails for a wrong key, then `then`."""
    try:
        connection.execute(f"PRAGMA key = \"x'{hex_key}'\"")
        for statement in first:
            connection.execute(statement)
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        for statement in then:
            connection.execute(statement)
    except BaseException:
        connection.close()
        raise
    return connection


def connect(folder: Path, key: Key, *, write: bool, new: bool = False) -> Connection:
    """Open the history with `key`, read-write or read-only. Use one connection per thread."""
    hex_key = _hex(key)  # Checked because a pragma cannot take a bound parameter.
    uri = f"file:{quote(str(folder / (DB_FILE + NEW_SUFFIX) if new else db_path(folder)))}"
    if not write:
        return _opened(sqlcipher3.connect(f"{uri}?mode=ro", uri=True, isolation_level=None), hex_key, (), ())
    folder.chmod(PRIVATE_DIR_MODE)  # An older version may have made it 0755.
    # mode=rw never creates a file. A missing file gives SQLITE_CANTOPEN rather than an empty database that any key
    # opens.
    connection = sqlcipher3.connect(f"{uri}?mode=rw", uri=True, timeout=BUSY_TIMEOUT_S, isolation_level=None)
    first = ("PRAGMA auto_vacuum = INCREMENTAL",) if new else ()  # This only works before the first page is written.
    return _opened(connection, hex_key, first, tuple(f"PRAGMA {name} = {value}" for name, value in PRAGMAS))


class SchemaError(ValueError):
    """Raised when the history's schema is not the one this version reads."""


def probe(folder: Path, key: Key) -> None:
    """Raise unless `key` opens the history. Open it read-only, because a failed read-write open rewrites the file."""
    connection = connect(folder, key, write=False)
    try:
        (version,) = connection.execute("PRAGMA user_version").fetchone()
    finally:
        connection.close()
    if version != SCHEMA_VERSION:
        raise SchemaError(
            f"The history is from another version of Secretarybird (schema {version}; this one reads "
            f"{SCHEMA_VERSION}). Open it with that version, or quit and move secretarybird.db, -wal and -shm "
            "out of the folder to start a new history."
        )


def create(folder: Path, key: Key) -> None:
    """Build a new history under a separate name, then link it to DB_FILE. This never replaces a file there."""
    make_private_folder(folder)
    aside = folder / (DB_FILE + NEW_SUFFIX)
    for leftover in (aside, aside.with_name(aside.name + WAL_SUFFIX), aside.with_name(aside.name + SHM_SUFFIX)):
        leftover.unlink(missing_ok=True)
    # Make the file owner-only before SQLite opens it. The -wal and -shm files inherit its mode.
    os.close(private_opener(aside, os.O_RDWR | os.O_CREAT))
    connection = connect(folder, key, write=True, new=True)
    try:
        connection.executescript(f"BEGIN IMMEDIATE; {SCHEMA}; PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
    finally:
        connection.close()  # The last close checkpoints the WAL into the file and removes it.
    os.link(aside, db_path(folder))
    aside.unlink()


def clean(value: Any) -> Any:
    """Return `value` in a form that strict JSON can hold."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, str | int):
        return value
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items() if _keeps(v)}
    if isinstance(value, list | tuple):
        return [clean(v) for v in value if _keeps(v)]
    return None


def _keeps(value: object) -> bool:
    return value is None or isinstance(value, str | int | float | dict | list | tuple)


def add_dictation(connection: Connection, record: dict[str, Any], audio: bytes | None) -> None:
    """Write one dictation and its FLAC bytes in one transaction."""
    rest = clean({name: value for name, value in record.items() if name not in TEXT_FIELDS})
    text = str(record.get("text") or "").encode("utf-8", errors="replace").decode("utf-8")  # Replaces a lone surrogate.
    changes = json.dumps(clean(list(record.get("changes") or ())), ensure_ascii=True, allow_nan=False)
    with _transaction(connection):
        connection.execute(
            "INSERT INTO dictations (id, text, changes, record, audio) VALUES (?, ?, ?, ?, ?)",
            (str(record["id"]), text, changes, json.dumps(rest, ensure_ascii=True, allow_nan=False), audio),
        )


@contextmanager
def _transaction(connection: Connection) -> Generator[None]:
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            with suppress(sqlcipher3.Error):
                connection.execute("ROLLBACK")
        raise


class CorrectionError(ValueError):
    """Raised for a correction that cannot be kept. The message never contains the text."""


@dataclass(frozen=True)
class Correction:
    """A fix made in History, with the dictation, offsets into its model text, and the heard and written texts."""

    id: str
    start: int
    end: int
    heard: str = field(repr=False)
    written: str = field(repr=False)


def check(text: str, fix: Correction) -> None:
    """Refuse a correction that does not fit `text` or changes nothing."""
    if not fix.id:
        raise CorrectionError("the dictation id is empty")
    if not 0 <= fix.start < fix.end <= len(text):
        raise CorrectionError("the offsets are outside the dictation's text")
    if text[fix.start : fix.end] != fix.heard:
        raise CorrectionError("the heard words are not at those offsets")
    if not fix.written.strip():
        raise CorrectionError("the written words are empty")
    if fix.written == fix.heard:
        raise CorrectionError("the written words are the heard words")


def add_correction(connection: Connection, fix: Correction) -> None:
    """Check `fix` against its dictation's text and keep it, in one transaction."""
    with _transaction(connection):
        found = connection.execute("SELECT text FROM dictations WHERE id = ?", (fix.id,)).fetchone()
        if found is None:
            raise CorrectionError("no dictation has that id")
        check(found[0], fix)
        connection.execute(
            "INSERT INTO corrections (dictation, start, end, heard, written) VALUES (?, ?, ?, ?, ?)",
            (fix.id, fix.start, fix.end, fix.heard, fix.written),
        )


def delete_dictation(connection: Connection, dictation_id: str) -> bool:
    """Delete a dictation, its corrections and its audio in one transaction. Return whether it existed."""
    with _transaction(connection):
        connection.execute("DELETE FROM corrections WHERE dictation = ?", (dictation_id,))
        found = bool(connection.execute("DELETE FROM dictations WHERE id = ?", (dictation_id,)).rowcount)
        connection.execute("PRAGMA incremental_vacuum").fetchall()  # Remove the freed pages from the file.
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()  # Remove the deleted rows from the -wal file.
    return found


def records(connection: Connection, *, text: bool) -> list[dict[str, Any]]:
    """Return every record, oldest first, with "text" and "changes" when asked. The audio is never included."""
    columns = "id, record, text, changes" if text else "id, record"
    rows = connection.execute(f"SELECT {columns} FROM dictations ORDER BY seq")  # noqa: S608
    return [_record(row, text=text) for row in rows]


def newest(connection: Connection) -> Iterator[dict[str, Any]]:
    """Yield records with "text" and "changes", newest first, one row at a time. The audio is never included."""
    for row in connection.execute("SELECT id, record, text, changes FROM dictations ORDER BY seq DESC"):
        yield _record(row, text=True)


def _record(row: tuple[Any, ...], *, text: bool) -> dict[str, Any]:
    kept = {**json.loads(row[1]), "id": row[0]}
    if text:
        kept["text"], kept["changes"] = row[2], json.loads(row[3])
    return kept


def audio(connection: Connection, dictation_id: str) -> bytes | None:
    found = connection.execute("SELECT audio FROM dictations WHERE id = ?", (dictation_id,)).fetchone()
    return None if found is None or found[0] is None else bytes(found[0])


def corrections(connection: Connection, ids: Sequence[str] | None = None) -> list[Correction]:
    """Return every correction, or only those for `ids`, oldest first."""
    columns = "SELECT dictation, start, end, heard, written FROM corrections"
    if ids is None:
        rows = connection.execute(f"{columns} ORDER BY seq")
    else:
        marks = ", ".join("?" * len(ids))
        rows = connection.execute(f"{columns} WHERE dictation IN ({marks}) ORDER BY seq", tuple(ids))
    return [Correction(*row) for row in rows]


@dataclass
class Unsaved:
    record: dict[str, Any] = field(repr=False)
    audio: bytes | None = field(repr=False)


@dataclass
class Saver:
    """Write dictations for the loop from any thread.

    Dictations that cannot be saved yet stay in memory and are never written to another file.
    """

    folder: Path
    key: Key = field(repr=False)
    unsaved: list[Unsaved] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def save(self, record: dict[str, Any], audio: bytes | None) -> BaseException | None:
        """Save this dictation and every earlier unsaved one. Return the error that held any back, or None."""
        if not self._lock.acquire(timeout=SAVE_WAIT_S):
            return TimeoutError("another save held the history")
        try:
            self.unsaved.append(Unsaved(record, audio))
            if len(self.unsaved) > UNSAVED_LIMIT:
                dropped = self.unsaved.pop(0)
                log.error("history.dropped", dictation=dropped.record.get("id"), why="limit")
            return self._retry()
        finally:
            self._lock.release()

    def _retry(self) -> BaseException | None:
        """Save what is unsaved, oldest first. Drop a dictation the database can never accept instead of retrying it."""
        if not self.unsaved:
            return None
        try:
            connection = connect(self.folder, self.key, write=True)
        except (Error, OSError) as error:
            return error
        refused: BaseException | None = None
        try:
            while self.unsaved:
                first = self.unsaved[0]
                try:
                    add_dictation(connection, first.record, first.audio)
                except (Refused, KeyError, TypeError, ValueError) as error:
                    if not _saved(connection, first):  # A save during a hang may have written it already.
                        log.error("history.dropped", dictation=first.record.get("id"), why=type(error).__name__)
                        refused = refused or error
                except (Error, OSError) as error:
                    return error
                self.unsaved.pop(0)
        finally:
            with suppress(sqlcipher3.Error):
                connection.close()
        return refused

    def forget(self, dictation_id: str) -> bool:
        """Forget an unsaved dictation so no later retry writes it. Return whether one was held."""
        if not self._lock.acquire(timeout=SAVE_WAIT_S):
            raise TimeoutError("another save held the history")
        try:
            kept = [item for item in self.unsaved if item.record.get("id") != dictation_id]
            found, self.unsaved = len(kept) < len(self.unsaved), kept
            return found
        finally:
            self._lock.release()

    def close(self) -> int:
        """Retry one last time at quit. Return how many dictations are lost."""
        turn = self._lock.acquire(timeout=SAVE_WAIT_S)
        try:
            if turn:
                self._retry()
            if lost := len(self.unsaved):
                log.error("history.lost", count=lost)
            return lost
        finally:
            if turn:
                self._lock.release()


def _saved(connection: Connection, item: Unsaved) -> bool:
    try:
        found = connection.execute("SELECT 1 FROM dictations WHERE id = ?", (str(item.record.get("id")),))
        return found.fetchone() is not None
    except Error:
        return False
