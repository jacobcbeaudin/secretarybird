"""Read past dictations and their corrections for the History page, the menu bar and Paste last."""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import islice
from typing import TYPE_CHECKING, Any

from secretarybird import store

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path

    from secretarybird.store import Correction

RECENT_KEEP = 5
TODAY = "Today"
YESTERDAY = "Yesterday"
UNDATED = "No date"
DAY_FORMAT = "%A %-d %B"  # For example, "Tuesday 25 November".
DAY_FORMAT_OTHER_YEAR = "%A %-d %B %Y"


@dataclass(frozen=True)
class Dictation:
    id: str
    time: datetime | None
    app: str  # The frontmost app's name, or an empty string.
    bundle_id: str
    outcome: str
    reason: str
    text: str = field(repr=False)  # The model's text. Dictionary changes and corrections index into it.
    duration_ms: float = 0.0  # The length of the audio.
    timings_ms: Mapping[str, float] = field(default_factory=dict)
    changes: tuple[Correction, ...] = field(default=(), repr=False)  # The dictionary's changes, stored as corrections.

    @property
    def words(self) -> int:
        return len(self.text.split())

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Dictation | None:
        ident, text = record.get("id"), record.get("text", "")
        if not isinstance(ident, str) or not isinstance(text, str):
            return None
        app = record.get("app")
        name, bundle = "", ""
        if isinstance(app, dict):
            name, bundle = str(app.get("name") or ""), str(app.get("bundle_id") or "")
        timings, duration = record.get("timings_ms"), record.get("duration_ms")
        return cls(
            id=ident,
            time=parse_time(record.get("time")),
            app=name,
            bundle_id=bundle,
            outcome=str(record.get("outcome") or ""),
            reason=str(record.get("reason") or ""),
            text=text,
            duration_ms=float(duration) if isinstance(duration, int | float) else 0.0,
            timings_ms=dict(timings) if isinstance(timings, dict) else {},
            changes=tuple(_changes(ident, record.get("changes"))),
        )


def _changes(ident: str, found: object) -> Iterable[Correction]:
    """Yield the record's dictionary changes as corrections, leaving out any malformed change."""
    for change in found if isinstance(found, list) else ():
        if isinstance(change, dict):
            start, end, heard, written = (change.get(k) for k in ("start", "end", "heard", "written"))
            if isinstance(start, int) and isinstance(end, int) and isinstance(heard, str) and isinstance(written, str):
                yield store.Correction(ident, start, end, heard, written)


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@dataclass(frozen=True)
class Lines[T]:
    """Hold the items one read returned, and its problems when it failed."""

    items: tuple[T, ...] = ()
    problems: tuple[str, ...] = ()


class Reader:
    """Read and edit the history for the pages, opening a new connection for each call.

    Call it off the main thread, because a year of history can be gigabytes.
    """

    def __init__(self, folder: Path, key: store.Key) -> None:
        self.folder, self._key = folder, key

    def dictations(self) -> Lines[Dictation]:
        """Return every dictation, oldest first."""
        found = self._read(lambda db: store.records(db, text=True))
        if isinstance(found, str):
            return Lines(problems=(found,))
        items = [Dictation.from_record(record) for record in found]
        return Lines(tuple(d for d in items if d is not None))

    def newest(self, count: int) -> Lines[Dictation]:
        """Return the newest `count` dictations that have text, newest first."""

        def read(db: store.Connection) -> list[Dictation]:
            items = (Dictation.from_record(record) for record in store.newest(db))
            return list(islice((d for d in items if d is not None and d.text.strip()), count))

        found = self._read(read)
        return Lines(problems=(found,)) if isinstance(found, str) else Lines(tuple(found))

    def corrections(self, ids: Sequence[str] | None = None) -> Lines[Correction]:
        found = self._read(lambda db: store.corrections(db, ids))
        return Lines(problems=(found,)) if isinstance(found, str) else Lines(tuple(found))

    def add_correction(self, fix: Correction) -> None:
        db = store.connect(self.folder, self._key, write=True)
        try:
            store.add_correction(db, fix)
        finally:
            db.close()

    def delete_dictation(self, dictation_id: str) -> bool:
        db = store.connect(self.folder, self._key, write=True)
        try:
            return store.delete_dictation(db, dictation_id)
        finally:
            db.close()

    def _read[T](self, read: Callable[[store.Connection], T]) -> T | str:
        try:
            db = store.connect(self.folder, self._key, write=False)
        except (store.Error, OSError) as error:
            return f"the history could not be read: {store.error_name(error)}"
        try:
            return read(db)
        except store.Error as error:
            return f"the history could not be read: {store.error_name(error)}"
        finally:
            db.close()


@dataclass(frozen=True)
class Span:
    """Describe a corrected stretch of the fixed text and the words that were heard there."""

    start: int
    end: int
    heard: str = field(repr=False)


@dataclass(frozen=True)
class Fixed:
    text: str = field(repr=False)
    spans: tuple[Span, ...] = ()
    skipped: int = 0  # The number of corrections that no longer fit the text.


def apply(text: str, corrections: Iterable[Correction]) -> Fixed:
    """Return `text` with each correction that still fits it applied.

    When corrections overlap, the first one wins.
    """
    taken: list[Correction] = []
    skipped = 0
    for fix in corrections:
        fits = 0 <= fix.start < fix.end <= len(text) and text[fix.start : fix.end] == fix.heard
        if not fits or any(fix.start < t.end and t.start < fix.end for t in taken):
            skipped += 1
            continue
        taken.append(fix)
    out, spans, at, shift = [], [], 0, 0
    for fix in sorted(taken, key=lambda f: f.start):
        out.append(text[at : fix.start] + fix.written)
        start = fix.start + shift
        spans.append(Span(start, start + len(fix.written), fix.heard))
        shift += len(fix.written) - (fix.end - fix.start)
        at = fix.end
    out.append(text[at:])
    return Fixed("".join(out), tuple(spans), skipped)


def fixed(dictation: Dictation, corrections: Iterable[Correction] = ()) -> Fixed:
    """Return the text as pasted, which includes the dictionary's changes, with the user's corrections applied."""
    return apply(dictation.text, (*dictation.changes, *corrections))


def by_dictation(corrections: Iterable[Correction]) -> dict[str, list[Correction]]:
    found: dict[str, list[Correction]] = {}
    for fix in corrections:
        found.setdefault(fix.id, []).append(fix)
    return found


def search(dictations: Iterable[Dictation], query: str) -> list[Dictation]:
    """Return the dictations whose text or app contains `query`, ignoring case. An empty query matches all."""
    needle = query.strip().casefold()
    return [d for d in dictations if not needle or needle in d.text.casefold() or needle in d.app.casefold()]


def day_label(day: date | None, today: date) -> str:
    if day is None:
        return UNDATED
    if day == today:
        return TODAY
    if day == today - timedelta(days=1):
        return YESTERDAY
    return day.strftime(DAY_FORMAT if day.year == today.year else DAY_FORMAT_OTHER_YEAR)


def local_day(moment: datetime | None) -> date | None:
    """Return the local date of `moment`. A naive time is treated as local time."""
    if moment is None:
        return None
    return (moment.astimezone() if moment.tzinfo is not None else moment).date()


def _moment(time: datetime | None) -> float:
    return time.timestamp() if time is not None else 0.0


def group_by_day(dictations: Iterable[Dictation], today: date) -> list[tuple[str, list[Dictation]]]:
    """Group dictations under day labels, newest first, with undated dictations last."""
    items = list(dictations)
    dated = sorted((d for d in items if d.time is not None), key=lambda d: _moment(d.time), reverse=True)
    ordered = [*dated, *(d for d in items if d.time is None)]
    groups: list[tuple[str, list[Dictation]]] = []
    for item in ordered:
        label = day_label(local_day(item.time), today)
        if not groups or groups[-1][0] != label:
            groups.append((label, []))
        groups[-1][1].append(item)
    return groups


@dataclass(frozen=True)
class RecentEntry:
    id: str
    time: datetime | None
    app: str
    words: int
    text: str = field(repr=False)


def recent_entry(dictation: Dictation, corrections: Iterable[Correction] = ()) -> RecentEntry:
    text = fixed(dictation, corrections).text
    return RecentEntry(dictation.id, dictation.time, dictation.app, len(text.split()), text)


class Recent:
    """Keep the newest dictations that have text.

    A worker thread seeds it, the loop adds to it, and the main thread reads it.
    """

    def __init__(self, keep: int = RECENT_KEEP) -> None:
        self._entries: deque[RecentEntry] = deque(maxlen=keep)
        self._lock = threading.Lock()

    def seed(self, reader: Reader) -> list[str]:
        """Fill from the history's newest rows, and return the problems the reader found."""
        read = reader.newest(self._entries.maxlen or RECENT_KEEP)
        fixes = reader.corrections([d.id for d in read.items])
        corrections = by_dictation(fixes.items)
        entries = [recent_entry(d, corrections.get(d.id, ())) for d in reversed(read.items)]
        with self._lock:
            self._entries.extend(entries)
        return [*read.problems, *fixes.problems]

    def add(self, entry: RecentEntry) -> None:
        if not entry.text.strip():
            return
        with self._lock:
            self._entries.append(entry)

    def correct(self, dictation_id: str, entry: RecentEntry) -> None:
        with self._lock:
            self._entries = deque(
                (entry if e.id == dictation_id else e for e in self._entries), maxlen=self._entries.maxlen
            )

    def forget(self, dictation_id: str) -> None:
        with self._lock:
            self._entries = deque((e for e in self._entries if e.id != dictation_id), maxlen=self._entries.maxlen)

    def last(self) -> RecentEntry | None:
        with self._lock:
            return self._entries[-1] if self._entries else None

    def newest(self, count: int = RECENT_KEEP) -> list[RecentEntry]:
        with self._lock:
            return list(reversed(self._entries))[:count]

    def find(self, dictation_id: str) -> RecentEntry | None:
        with self._lock:
            return next((e for e in self._entries if e.id == dictation_id), None)
