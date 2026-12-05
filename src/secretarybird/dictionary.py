"""Apply the personal dictionary in dictionary.toml, which fixes casing and misheard words in the model's text."""

from __future__ import annotations

import gzip
import json
import re
import tomllib
from dataclasses import dataclass, field, replace
from functools import cache, cached_property
from pathlib import Path
from typing import TYPE_CHECKING

from secretarybird import ASSETS, tomlfile

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

DEFAULT_FILE = Path("~/.config/secretarybird/dictionary.toml").expanduser()
VERSION = 1  # Bump this for every new term field, because an older reader refuses unknown keys.
FIX_MAX_WORDS = 6  # The longest heard form, in words.
TERM_KEYS = ("written", "heard", "replace_common")  # In the order they are written to the file.
TIER_CASING = 1
TIER_SPOKEN = 2
JOINED_MAX_WORDS = 4  # The most words joined into one key, as "Fast A P I" joins into "FastAPI".
CANNOT_KEEP = "this file's layout cannot be edited in place without losing its comments; edit it by hand"
ORDINARY_WORDS = ASSETS / "wordlist" / "ordinary-words.txt.gz"  # The SCOWL size 50 list. See LICENSE.txt.

WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'._]*[A-Za-z0-9]|[A-Za-z0-9]")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class DictionaryError(ValueError):
    """Raised when the file or a change cannot be used. The message names the term's number but never its words."""


def words(text: str) -> tuple[str, ...]:
    """Return the lower-cased words of `text`, in the form that match keys use."""
    return tuple(m.group().lower() for m in WORD.finditer(text))


def _tidy(text: str) -> str:
    return " ".join(text.split())


@dataclass(frozen=True)
class Term:
    """A dictionary entry.

    It holds the text to paste, the forms the model writes for it, and whether it may replace common words.
    """

    written: str
    heard: tuple[str, ...] = ()
    replace_common: bool = False


@cache
def ordinary_words() -> frozenset[str]:
    return frozenset(gzip.decompress(ORDINARY_WORDS.read_bytes()).decode("utf-8").split())


def ordinary(run: Iterable[str]) -> bool:
    """Return whether every word in `run` is common English or a numeral."""
    known = ordinary_words()
    return all(word in known or word.isdigit() for word in run)


def _guarded(term: Term, run: tuple[str, ...]) -> bool:
    """Return whether the guard blocks `run` for `term`.

    `apply` and `guarded` use this guard. A run of common words is never replaced unless `replace_common` is set.
    """
    return not term.replace_common and ordinary(run)


def _forms(term: Term) -> tuple[tuple[tuple[str, ...], int], ...]:
    """Return the term's match keys and tiers, in order: its written words, each heard form, then its joined form."""
    own = words(term.written)
    return (
        (own, TIER_CASING if len(own) == 1 else TIER_SPOKEN),
        *((words(form), TIER_SPOKEN) for form in term.heard),
        (("".join(own),), TIER_SPOKEN),
    )


def form_of(term: Term, heard: str) -> str | None:
    """Return the heard form of `term` that `apply` matched as `heard`, or None when the written form matched."""
    run = words(heard)
    keys = (run, ("".join(run),)) if _joined_runs(len(run)) else (run,)
    return next((f for f in term.heard if words(f) in keys), None)


def _joined_runs(n: int) -> bool:
    """Return whether `apply` tries `n` words run together as one key."""
    return 1 < n <= JOINED_MAX_WORDS


def _splits_into_ordinary(joined: str) -> bool:
    """Return whether `joined` splits into a run of common words that `apply` would join, such as "read me"."""
    reach: dict[int, set[int]] = {0: {0}}  # Maps each offset reached to the piece counts that reach it.
    for end in range(1, len(joined) + 1):
        counts = {
            n + 1
            for start, ns in reach.items()
            for n in ns
            if n < JOINED_MAX_WORDS and _ordinary_piece(joined[start:end])
        }
        if counts:
            reach[end] = counts
    return any(_joined_runs(n) for n in reach.get(len(joined), ()))


def _ordinary_piece(piece: str) -> bool:
    return WORD.fullmatch(piece) is not None and ordinary((piece,))


def guarded(term: Term) -> bool:
    """Return whether, with `replace_common` off, the guard blocks some run that `apply` would replace with the term."""
    off = replace(term, replace_common=False)
    return any(_guarded(off, key) or (len(key) == 1 and _splits_into_ordinary(key[0])) for key, _tier in _forms(term))


@dataclass(frozen=True)
class Change:
    """One replacement that `apply` made, with offsets into its input."""

    start: int
    end: int
    heard: str
    written: str
    tier: int


@dataclass(frozen=True)
class Applied:
    text: str
    changes: tuple[Change, ...]


@dataclass(frozen=True)
class _Key:
    term: Term
    tier: int


@dataclass(frozen=True)
class Dictionary:
    """An ordered collection of terms, newest last. Build one with `check`, `parse` or the helper functions."""

    terms: tuple[Term, ...] = ()

    @cached_property
    def _keys(self) -> dict[tuple[str, ...], _Key]:
        keys: dict[tuple[str, ...], _Key] = {}
        for term in self.terms:
            for key, tier in _forms(term)[:-1]:
                keys[key] = _Key(term, tier)
        for term in self.terms:  # Add joined forms last so they never take a key that another term uses.
            key, tier = _forms(term)[-1]
            keys.setdefault(key, _Key(term, tier))
        return keys

    @cached_property
    def _longest(self) -> int:
        return max(JOINED_MAX_WORDS, max((len(key) for key in self._keys), default=0))

    def find(self, written: str) -> Term | None:
        return next((t for t in self.terms if t.written == written), None)


EMPTY = Dictionary()


def _checked(number: int, term: Term) -> Term:
    written = _tidy(term.written)
    if not written:
        raise DictionaryError(f"term {number}: written as is empty")
    if CONTROL.search(written) or not words(written):
        raise DictionaryError(f"term {number}: written as needs a letter or digit and no control characters")
    forms: list[str] = []
    for form in (_tidy(f) for f in term.heard):
        if CONTROL.search(form) or not words(form):
            raise DictionaryError(f"term {number}: a heard form needs a letter or digit")
        if len(words(form)) > FIX_MAX_WORDS:
            raise DictionaryError(f"term {number}: a heard form is longer than {FIX_MAX_WORDS} words")
        if words(form) != words(written) and all(words(form) != words(f) for f in forms):
            forms.append(form)
    return replace(term, written=written, heard=tuple(forms))


def check(terms: Iterable[Term]) -> Dictionary:
    """Return a `Dictionary` of the tidied `terms`. Raise `DictionaryError` for an unusable term or a repeated form."""
    tidy: list[Term] = []
    owner: dict[tuple[str, ...], int] = {}  # Maps each match key to the number of the term that owns it.
    for number, raw in enumerate(terms, start=1):
        term = _checked(number, raw)
        if any(words(t.written) == words(term.written) for t in tidy):
            raise DictionaryError(f"term {number}: already in the dictionary")
        for key in (words(term.written), *(words(f) for f in term.heard)):
            held = owner.setdefault(key, number)
            if held != number:
                raise DictionaryError(f"term {number}: a form is already used by term {held}")
        tidy.append(term)
    return Dictionary(tuple(tidy))


def apply(dictionary: Dictionary, text: str) -> Applied:
    """Return `text` with the longest matching run at each word replaced by its term."""
    keys = dictionary._keys
    if not keys:
        return Applied(text, ())
    spans = [(m.start(), m.end()) for m in WORD.finditer(text)]
    lowered = [text[s:e].lower() for s, e in spans]
    out: list[str] = []
    changes: list[Change] = []
    cursor = i = 0
    while i < len(spans):
        hit: tuple[int, _Key] | None = None
        for n in range(min(dictionary._longest, len(spans) - i), 0, -1):
            if any(text[spans[i + k][1] : spans[i + k + 1][0]].strip(" ") for k in range(n - 1)):
                continue  # The run has punctuation inside it, so it cannot match.
            run = tuple(lowered[i : i + n])
            key = keys.get(run) or (keys.get(("".join(run),)) if _joined_runs(n) else None)
            if key is not None and not _guarded(key.term, run):
                hit = (n, key)
                break
        if hit is None:
            i += 1
            continue
        n, key = hit
        start, end = spans[i][0], spans[i + n - 1][1]
        out += [text[cursor:start], key.term.written]
        if text[start:end] != key.term.written:
            changes.append(Change(start, end, text[start:end], key.term.written, key.tier))
        cursor = end
        i += n
    out.append(text[cursor:])
    return Applied("".join(out), tuple(changes))


def would_change(dictionary: Dictionary, texts: Iterable[str]) -> int:
    return sum(bool(apply(dictionary, text).changes) for text in texts)


def add_term(dictionary: Dictionary, written: str, *, replace_common: bool = False) -> Dictionary:
    """Return the dictionary with `written` added as a term with no heard forms.

    For an existing term, `replace_common` can turn the switch on but never turns it off.
    """
    written = _tidy(written)
    existing = dictionary.find(written)
    if existing is not None:
        return (
            set_replace_common(dictionary, written, replace_common=True)
            if replace_common and not existing.replace_common
            else dictionary
        )
    return check((*dictionary.terms, Term(written, replace_common=replace_common)))


def add_heard(dictionary: Dictionary, written: str, heard: str) -> Dictionary:
    """Return the dictionary with `heard`, the words the model wrote, added as a heard form of `written`."""
    written, heard = _tidy(written), _tidy(heard)
    if len(words(heard)) > FIX_MAX_WORDS:
        raise DictionaryError(f"a heard form is longer than {FIX_MAX_WORDS} words")
    if "".join(words(heard)) == "".join(words(written)):
        return add_term(dictionary, written)
    existing = dictionary.find(written)
    if existing is None:
        return check((*dictionary.terms, Term(written, (heard,))))
    grown = replace(existing, heard=(*existing.heard, heard))
    return check(grown if t is existing else t for t in dictionary.terms)


def set_replace_common(dictionary: Dictionary, written: str, *, replace_common: bool) -> Dictionary:
    return Dictionary(
        tuple(replace(t, replace_common=replace_common) if t.written == written else t for t in dictionary.terms)
    )


def remove(dictionary: Dictionary, written: str) -> Dictionary:
    return Dictionary(tuple(t for t in dictionary.terms if t.written != written))


def _term(number: int, raw: object) -> Term:
    if not isinstance(raw, dict):
        raise DictionaryError(f"term {number}: is not a table")
    unknown = sorted(set(raw) - set(TERM_KEYS))
    if unknown:
        raise DictionaryError(f"term {number}: unknown key {', '.join(unknown)}; the keys are {', '.join(TERM_KEYS)}")
    written = raw.get("written")
    if not isinstance(written, str):
        raise DictionaryError(f"term {number}: written is missing or not a string")
    forms = raw.get("heard", [])
    if not isinstance(forms, list) or not all(isinstance(f, str) for f in forms):
        raise DictionaryError(f"term {number}: heard is not a list of strings")
    replace_common = raw.get("replace_common", False)
    if not isinstance(replace_common, bool):
        raise DictionaryError(f"term {number}: replace_common is not true or false")
    return Term(written, tuple(forms), replace_common=replace_common)


def parse(text: str) -> Dictionary:
    """Parse a TOML text into a `Dictionary`. Raise `DictionaryError` for anything unknown or unusable."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise DictionaryError(f"not TOML: {error}") from None
    unknown = sorted(set(data) - {"version", "term"})
    if unknown:
        raise DictionaryError(f"unknown key {', '.join(unknown)}; the keys are version and term")
    if data.get("version", VERSION) != VERSION:
        raise DictionaryError(f"version must be {VERSION}")
    raw = data.get("term", [])
    if not isinstance(raw, list):
        raise DictionaryError("term must be an array of tables ([[term]])")
    return check(_term(number, item) for number, item in enumerate(raw, start=1))


def _forms_value(forms: Iterable[str]) -> str:
    """Return `forms` as a one-line TOML array."""
    return "[" + ", ".join(json.dumps(f, ensure_ascii=False) for f in forms) + "]"


def _table(term: Term) -> list[str]:
    lines = ["[[term]]", f"written = {json.dumps(term.written, ensure_ascii=False)}"]
    if term.heard:
        lines.append(f"heard = {_forms_value(term.heard)}")
    if term.replace_common:
        lines.append("replace_common = true")
    return lines


def encode(dictionary: Dictionary) -> str:
    lines = [f"version = {VERSION}"]
    for term in dictionary.terms:
        lines += ["", *_table(term)]
    return "\n".join(lines) + "\n"


_TABLE = re.compile(r"^[ \t]*\[")
_COMMENT = re.compile(r"^[ \t]*#")


def edited(text: str, before: Dictionary, after: Dictionary) -> str | None:
    """Return `text` edited in place from `before` to `after` with its comments kept, or None if that is impossible."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    heads = [n for n, line in enumerate(lines) if _TABLE.match(line)]
    if len(heads) != len(before.terms):
        return None
    starts = []
    for head in heads:  # A block starts at the comments above its header.
        start = head
        while start > 0 and _COMMENT.match(lines[start - 1]):
            start -= 1
        starts.append(start)
    tail = len(lines)  # Trailing comments stay at the end of the file.
    while heads and tail > heads[-1] + 1 and (_COMMENT.match(lines[tail - 1]) or not lines[tail - 1].strip()):
        tail -= 1
    ends = [*starts[1:], tail] if starts else []
    blocks = {
        t.written: (t, "".join(lines[s : h + 1]), "".join(lines[h + 1 : e]))
        for t, s, h, e in zip(before.terms, starts, heads, ends, strict=True)
    }
    gone = [w for w in blocks if after.find(w) is None]
    new = [t.written for t in after.terms if t.written not in blocks]
    renamed = {new[0]: gone[0]} if len(gone) == len(new) == 1 else {}
    out = lines[: starts[0] if starts else tail]
    try:
        for term in after.terms:
            block = blocks.get(renamed.get(term.written, term.written))
            if block is None:
                out.append("\n" + "\n".join(_table(term)) + "\n")
                continue
            old, head, body = block
            for key, changed, value in (
                ("written", old.written != term.written, json.dumps(term.written, ensure_ascii=False)),
                ("heard", old.heard != term.heard, _forms_value(term.heard)),
                ("replace_common", old.replace_common != term.replace_common, tomlfile.encode(term.replace_common)),
            ):
                body = tomlfile.edit(body, key, value) if changed else body
            out += [head, body]
        result = "".join(out + lines[tail:])
        return result if parse(result) == after else None
    except (tomlfile.TomlFileError, DictionaryError):
        return None


_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'[^\'\n]*\'')


def has_comments(text: str) -> bool:
    return "#" in _STRING.sub("", text)


@dataclass(frozen=True)
class Saved:
    dictionary: Dictionary
    reloaded: bool


@dataclass
class DictionaryFile:
    """Load and save the dictionary in one file, keeping the last good dictionary while the file does not load."""

    path: Path = DEFAULT_FILE
    dictionary: Dictionary = EMPTY
    error: str | None = None
    _seen: bytes | None = field(default=None, repr=False)

    def _read(self) -> bytes | None:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def _take(self, raw: bytes | None) -> None:
        self._seen = raw
        if raw is None:
            self.dictionary, self.error = EMPTY, None
            return
        try:
            self.dictionary, self.error = parse(raw.decode("utf-8")), None
        except UnicodeDecodeError:
            self.error = f"{self.path}: not UTF-8 text"
        except DictionaryError as error:
            self.error = f"{self.path}: {error}"

    def reload(self) -> Dictionary:
        self._take(self._read())
        return self.dictionary

    def save(self, change: Callable[[Dictionary], Dictionary]) -> Saved:
        """Apply `change` to the file as it is now, so that a hand edit is kept.

        If the file does not load, raise `DictionaryError` and leave the file alone.
        """
        raw = self._read()
        reloaded = raw != self._seen
        if reloaded:
            self._take(raw)
        if self.error is not None:
            raise DictionaryError(self.error)
        changed = change(self.dictionary)
        now = raw.decode("utf-8") if raw is not None else ""
        text = edited(now, self.dictionary, changed) if raw is not None else None
        if text is None and has_comments(now):
            raise DictionaryError(f"{self.path}: {CANNOT_KEEP}")
        text = encode(changed) if text is None else text
        tomlfile.atomic_write(tomlfile.resolve(self.path), text.encode("utf-8"))
        self.dictionary, self._seen = changed, text.encode("utf-8")
        return Saved(changed, reloaded)


@dataclass
class Current:
    """Provide the dictionary each dictation uses.

    The file is read at key-down and parsed only when it has changed. Reading never raises.
    """

    store: DictionaryFile = field(default_factory=DictionaryFile)
    _told: str | None = None

    def read(self) -> tuple[Dictionary, str | None]:
        """Return the dictionary in use, and why the file did not load if that reason is new since the last call."""
        store = self.store
        try:
            raw = store._read()
            if raw != store._seen:
                store._take(raw)
                _ = store.dictionary._keys, ordinary_words()  # Warm the caches now, not after the model call.
        except Exception as error:  # Dictation continues with the last good dictionary.
            store.error = f"{store.path}: could not be read ({type(error).__name__})"
        new = store.error if store.error != self._told else None
        self._told = store.error
        return store.dictionary, new
