from __future__ import annotations

import hashlib
import itertools
import shutil
from typing import TYPE_CHECKING

import pytest

from secretarybird import dbkey, store
from secretarybird.dbkey import KEY_ACCOUNT, PENDING_ACCOUNT, Key, Outcome
from tests import support
from tests.support import FakeKeychain

if TYPE_CHECKING:
    from pathlib import Path

_files = support.only_tmp_files

A = Key(bytes(range(32)))  # made the history
B = Key(bytes(range(100, 132)))  # opens nothing here
ITEMS = ("A", "B", "bad", "absent", "error")  # "error": the read raises
STATES = ("absent", "absent+wal", "opens", "page1-flipped", "truncated", "foreign-wal")
LOCKED = -25308
WAL = store.DB_FILE + store.WAL_SUFFIX
SHM = store.DB_FILE + store.SHM_SUFFIX
KEYS = {"A": A, "B": B}

OPENED_BY = {  # what a read-only probe with each key gives, per present state
    "opens": {"A": "opens", "B": "notadb"},
    "page1-flipped": {"A": "notadb", "B": "notadb"},
    "truncated": {"A": "fails", "B": "notadb"},
    "foreign-wal": {"A": "notadb", "B": "notadb"},
}


def expected(m: str, p: str, d: str, *, app: bool) -> tuple[str, Outcome]:
    """The row and its outcome, for main item `m`, pending item `p` and folder state `d`."""
    if m == "error":
        return "A1", Outcome.CANNOT_OPEN
    if d == "absent+wal":
        return "A2", Outcome.CANNOT_OPEN
    if d == "absent":
        if not app:
            return "A3", Outcome.CANNOT_OPEN
        if m == "bad":
            return "A4", Outcome.CANNOT_OPEN
        return ("A5" if m == "absent" else "A6"), Outcome.FIRST_RUN
    if m in KEYS:
        found = OPENED_BY[d][m]
        if found == "opens":
            return ("A7" if app else "A8"), Outcome.OPEN
        if found == "fails":
            return "A9", Outcome.CANNOT_OPEN
    if p == "error":
        return "A10", Outcome.CANNOT_OPEN
    if p in KEYS:
        found = OPENED_BY[d][p]
        if found == "opens":
            return ("A11", Outcome.OPEN) if app else ("A12", Outcome.CANNOT_OPEN)
        if found == "fails":
            return "A9", Outcome.CANNOT_OPEN
    return ("A13", Outcome.ASK) if app else ("A14", Outcome.CANNOT_OPEN)


def build(folder: Path, key: Key) -> None:
    store.create(folder, key)
    db = store.connect(folder, key, write=True)
    for number in range(12):
        store.add_dictation(db, {"id": f"d-{number}", "text": "a dictation"}, bytes([number]) * 8_000)
    db.close()


@pytest.fixture(scope="module")
def states(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Each folder state, built once; a case copies its files."""
    root = tmp_path_factory.mktemp("states")
    made = {name: root / name for name in STATES}
    for folder in made.values():
        folder.mkdir()
    build(made["opens"], A)
    data = (made["opens"] / store.DB_FILE).read_bytes()
    flipped = bytearray(data)
    flipped[100] ^= 0xFF
    (made["page1-flipped"] / store.DB_FILE).write_bytes(bytes(flipped))
    (made["truncated"] / store.DB_FILE).write_bytes(data[: len(data) // 2])
    other = root / "other"
    other.mkdir()
    build(other, A)
    writer, reader = store.connect(other, A, write=True), store.connect(other, A, write=False)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM dictations").fetchone()  # holds a snapshot: the WAL is kept
    store.add_dictation(writer, {"id": "w", "text": "in the WAL"}, b"x" * 8_000)
    foreign = (other / WAL).read_bytes()
    assert foreign
    (made["foreign-wal"] / store.DB_FILE).write_bytes(data)
    (made["foreign-wal"] / WAL).write_bytes(foreign)
    (made["absent+wal"] / WAL).write_bytes(foreign)
    for name, keys in OPENED_BY.items():  # the fixture is what the table says it is
        for key_name, found in keys.items():
            error = dbkey.opens(made[name], KEYS[key_name])
            seen = "opens" if error is None else "notadb" if dbkey.not_a_database(error) else "fails"
            assert seen == found, (name, key_name)
    return made


def keychain_for(m: str, p: str) -> FakeKeychain:
    items: dict[str, str] = {}
    fail: dict[tuple[str, str], int] = {}
    for account, value in ((KEY_ACCOUNT, m), (PENDING_ACCOUNT, p)):
        if value in KEYS:
            items[account] = KEYS[value].hex()
        elif value == "bad":
            items[account] = "not a key"
        elif value == "error":
            fail[("read", account)] = LOCKED
    keychain = FakeKeychain(items=items)
    keychain.fail = fail
    return keychain


def snapshot(folder: Path) -> dict[str, str]:
    """Each file's hash, without the -shm or an empty -wal (a read-only reader leaves one)."""
    found = {}
    for path in folder.iterdir():
        if path.name == SHM or (path.name == WAL and not path.stat().st_size):
            continue
        found[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def main_opens(folder: Path, keychain: FakeKeychain) -> Key | None:
    """The key in the main item, when it opens the history read-only."""
    value = keychain.value(KEY_ACCOUNT)
    key = Key.from_hex(value) if value is not None else None
    return key if key is not None and dbkey.opens(folder, key) is None else None


def test_every_combination_has_its_rows_outcome_and_every_invariant_holds(
    tmp_path: Path, states: dict[str, Path]
) -> None:
    logged = support.Logged()
    cases = list(itertools.product(ITEMS, ITEMS, STATES, (True, False), (True, False)))
    assert len(cases) * 4 == 2_400  # times the window rule's two inputs
    rows_seen: set[str] = set()
    for number, (m, p, d, app, flag) in enumerate(cases):
        case = tmp_path / str(number)
        shutil.copytree(states[d], case)
        before = snapshot(case)
        keychain = keychain_for(m, p)
        main_before, pending_before = keychain.value(KEY_ACCOUNT), keychain.value(PENDING_ACCOUNT)
        cleared: list[bool] = []
        row, outcome = expected(m, p, d, app=app)
        rows_seen.add(row)
        where = (m, p, d, app, flag, row)
        result = dbkey.start(case, keychain, app=app, rotate=(lambda c=cleared: c.append(True)) if flag else None)
        assert result.outcome is outcome, where
        if d != "absent" and not (row == "A7" and flag):  # no new key over a history, but a rotation's
            assert keychain.value(KEY_ACCOUNT) in {main_before, pending_before}, where
        if outcome in {Outcome.CANNOT_OPEN, Outcome.ASK}:
            assert snapshot(case) == before, where
        if pending_before is not None and keychain.value(PENDING_ACCOUNT) is None:
            assert main_opens(case, keychain) is not None, where  # pending goes only once main opens
        if outcome in {Outcome.OPEN, Outcome.FIRST_RUN}:
            assert result.key is not None, where
            assert main_opens(case, keychain) == result.key, where
        if not app:
            assert keychain.writes == 0, where  # the terminal writes nothing
            assert snapshot(case) == before, where
            assert not cleared, where
        writes = keychain.writes
        again = dbkey.start(case, keychain, app=app)
        if outcome in {Outcome.OPEN, Outcome.FIRST_RUN}:
            assert (again.outcome, again.key) == (Outcome.OPEN, result.key), where
        else:
            assert again.outcome is outcome, where
        left = keychain.value(PENDING_ACCOUNT) is None and ("delete", PENDING_ACCOUNT) in keychain.calls
        assert keychain.writes - writes <= int(left), where  # a first run leaves P; the next start clears it
        writes = keychain.writes
        dbkey.start(case, keychain, app=app)
        assert keychain.writes == writes, where  # no loop: a third start writes nothing
        asked = row == "A7" and flag
        assert cleared == ([True] if asked else []), where
        rotated = asked and p != "error"  # a pending item that cannot be read back is never rekeyed to
        changed = row in {"A5", "A11"} or rotated
        assert result.changed is changed, where
        for confirmed, login_start in itertools.product((True, False), repeat=2):
            saved = dbkey.fingerprint(result.key) if confirmed and result.key is not None else ""
            shown = outcome in {Outcome.OPEN, Outcome.FIRST_RUN} and not confirmed and (not login_start or changed)
            assert dbkey.show_recovery(result, saved, login_start=login_start) is shown, where
        shutil.rmtree(case)
    assert rows_seen == {f"A{n}" for n in range(1, 15)}
    for key in (A, B):
        assert key.hex() not in repr(logged.lines)
