"""The file writer: edit a key's own line, verify with the loader, write atomically."""

from __future__ import annotations

import contextlib
import os
import queue
import re
import tempfile
import threading
import tomllib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from secretarybird.logs import log
from secretarybird.private import PRIVATE_FILE_MODE, make_private_folder
from secretarybird.saving import flush_to_drive, sync_folder

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

CLOSE_LIMIT_S = 5.0  # a hung write must not hang the quit
RELOAD_TRIES = 3  # changed under the writer this often in a row: give up
ENCODING = "utf-8"
TEMP_SUFFIX = ".tmp"
CANNOT_EDIT = "The file has a form this page cannot edit; change it by hand."

_KEY_LINE = re.compile(r"^(?P<head>[ \t]*(?P<key>[A-Za-z0-9_-]+)[ \t]*=[ \t]*)(?P<rest>.*?)(?P<end>\r?\n?)$")
_TABLE_LINE = re.compile(r"^[ \t]*\[")
_ESCAPES = {"\\": "\\\\", '"': '\\"', "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}
_CONTROL_MAX = 0x1F  # TOML escapes these, and DEL
_DELETE = 0x7F
_SURROGATES = range(0xD800, 0xE000)


class TomlFileError(Exception):
    """A write that did not happen, and why."""


class Outcome(StrEnum):
    WRITTEN = "written"
    RELOADED = "reloaded"  # changed outside; the change was made again on its new text


@dataclass(frozen=True)
class Snapshot:
    target: Path  # symlinks followed
    data: bytes
    exists: bool

    @property
    def text(self) -> str:
        try:
            return self.data.decode(ENCODING)
        except UnicodeDecodeError as error:
            raise TomlFileError(f"{self.target} is not UTF-8 text (byte {error.start})") from None


def resolve(path: Path) -> Path:
    return Path(os.path.realpath(path))


def read(path: Path) -> Snapshot:
    """The file's bytes; a missing file is empty."""
    target = resolve(path)
    try:
        return Snapshot(target, target.read_bytes(), exists=True)
    except FileNotFoundError:
        return Snapshot(target, b"", exists=False)
    except OSError as error:
        raise TomlFileError(f"{target} could not be read: {error.strerror or type(error).__name__}") from None


# encoding and the line edit


def encode(value: object, decimals: int | None = None) -> str:
    """A value as TOML: a bool, an integer, a float rounded to `decimals`, or a basic string."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(round(value, decimals) if decimals is not None else value)
    if isinstance(value, str | Path):
        return _basic_string(str(value))
    raise TomlFileError(f"a {type(value).__name__} cannot be written to the file")


def _basic_string(text: str) -> str:
    out = []
    for char in text:
        code = ord(char)
        if code in _SURROGATES:
            raise TomlFileError("the text holds a character TOML cannot store")
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif code <= _CONTROL_MAX or code == _DELETE:
            out.append(f"\\u{code:04X}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def _value_end(rest: str) -> int:
    """Where the value on a key's line ends, before any comment; -1 when no prefix parses."""
    ends = [i for i, char in enumerate(rest) if char == "#"] + [len(rest)]
    for end in ends:
        with contextlib.suppress(tomllib.TOMLDecodeError):
            tomllib.loads(f"v = {rest[:end]}")
            return len(rest[:end].rstrip())
    return -1


def edit(text: str, key: str, encoded: str) -> str:
    """`text` with the top-level `key` set to `encoded`, its line edited in place or appended; comments stay."""
    lines = text.splitlines(keepends=True)
    top = next((n for n, line in enumerate(lines) if _TABLE_LINE.match(line)), len(lines))
    for n in range(top):
        match = _KEY_LINE.match(lines[n])
        if match is None or match["key"] != key:
            continue
        rest = match["rest"]
        end = _value_end(rest)
        if end < 0:
            raise TomlFileError(CANNOT_EDIT)
        lines[n] = f"{match['head']}{encoded}{rest[end:]}{match['end'] or ''}"
        return "".join(lines)
    before = "".join(lines[:top])
    if before and not before.endswith("\n"):
        before += "\n"
    return before + f"{key} = {encoded}\n" + "".join(lines[top:])


def _expected(value: object, decimals: int | None) -> object:
    if isinstance(value, float) and not isinstance(value, bool) and decimals is not None:
        return round(value, decimals)
    return value


def atomic_write(target: Path, data: bytes, unchanged: Callable[[], bool] = lambda: True) -> bool:
    """Never half-written; `unchanged` is asked just before the rename, and False stops the write."""
    make_private_folder(target.parent)
    fd, temp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=TEMP_SUFFIX, dir=target.parent)  # made 0600
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            os.fchmod(handle.fileno(), PRIVATE_FILE_MODE)
            flush_to_drive(handle)
        if not unchanged():
            Path(temp).unlink()
            return False
        Path(temp).replace(target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            Path(temp).unlink()
        raise
    sync_folder(target.parent)
    return True


def write(
    path: Path,
    changes: Mapping[str, object],
    parse: Callable[[str], Mapping[str, object]],
    decimals: Mapping[str, int] | None = None,
) -> Outcome:
    """Set `changes` in the TOML file, verified by its loader `parse`. Not on the main thread: `Writer` runs it."""
    places = decimals or {}
    outcome = Outcome.WRITTEN
    for _ in range(RELOAD_TRIES):
        snapshot = read(path)
        text = snapshot.text
        try:
            before = dict(parse(text))
        except ValueError as error:  # SettingsError and the like
            raise TomlFileError(f"{snapshot.target} does not load, so it is not changed: {error}") from None
        unknown = sorted(set(changes) - set(before))
        if unknown:
            raise TomlFileError(f"not a setting of this file: {', '.join(unknown)}")
        new = text
        for key, value in changes.items():
            new = edit(new, key, encode(value, places.get(key)))
        expected = {**before, **{key: _expected(value, places.get(key)) for key, value in changes.items()}}
        try:
            after = dict(parse(new))
        except ValueError:
            raise TomlFileError(CANNOT_EDIT) from None
        if after != expected:
            raise TomlFileError(CANNOT_EDIT)

        def unchanged(snapshot: Snapshot = snapshot) -> bool:
            return read(path) == snapshot

        if atomic_write(snapshot.target, new.encode(ENCODING), unchanged):
            return outcome
        outcome = Outcome.RELOADED
    raise TomlFileError(f"{resolve(path)} kept changing while it was written; try again")


class Writer:
    """The process's one file writer: jobs run in order on its thread; results reach `done` through `on_main`."""

    _STOP = object()

    def __init__(self, on_main: Callable[[Callable[[], None]], None], name: str = "file-writer") -> None:
        self._on_main = on_main
        self._jobs: queue.Queue[Any] = queue.Queue()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    def submit(self, job: Callable[[], object], done: Callable[[object], None]) -> None:
        self._jobs.put((job, done))

    def close(self) -> None:
        self._jobs.put(self._STOP)
        self._thread.join(CLOSE_LIMIT_S)
        if self._thread.is_alive():
            log.warning("file_writer.close_timed_out", limit_s=CLOSE_LIMIT_S)

    def _run(self) -> None:
        while (item := self._jobs.get()) is not self._STOP:
            job, done = item
            try:
                result = job()
            except Exception as error:  # handed to the caller
                result = error
            self._on_main(lambda done=done, result=result: done(result))
