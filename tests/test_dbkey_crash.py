from __future__ import annotations

import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import override

import pytest

from secretarybird import dbkey, store
from secretarybird.dbkey import KEY_ACCOUNT, PENDING_ACCOUNT, Item, Key, KeychainError, Outcome
from tests import support
from tests.support import FakeKeychain

_files = support.only_tmp_files

REPO = Path(__file__).resolve().parents[1]  # the child imports tests from here
OLD = Key(bytes(range(32)))
NEW = Key(bytes(range(50, 82)))
ROWS = 30
BLOB = 8_000
CHILD_LIMIT_S = 20.0
R4_KILLS = 5
DIED = 9


class Stop(FakeKeychain):
    """The stand-in Keychain, stopped (exit in a child, else a raise) before or after its `nth` (call, account)."""

    def __init__(self, path: Path | None, stop: tuple[str, str, str, int], *, exits: bool, **kwargs: object) -> None:
        super().__init__(path, **kwargs)  # ty: ignore[invalid-argument-type]
        self.stop, self.exits, self.seen = stop, exits, 0

    def _end(self) -> None:
        if self.exits:
            print("stopped", flush=True)
            os._exit(DIED)
        raise KeychainError(-1)

    def _at(self, when: str, call: str, account: str) -> None:
        stop_when, stop_call, stop_account, nth = self.stop
        if (call, account) == (stop_call, stop_account):
            if when == "before":
                self.seen += 1
            if stop_when == when and self.seen == nth:
                self._end()

    @override
    def read(self, account: str) -> Item | None:
        self._at("before", "read", account)
        found = super().read(account)
        self._at("after", "read", account)
        return found

    @override
    def add(self, account: str, value: str) -> None:
        self._at("before", "add", account)
        super().add(account, value)
        self._at("after", "add", account)

    @override
    def update(self, account: str, value: str) -> None:
        self._at("before", "update", account)
        super().update(account, value)
        self._at("after", "update", account)

    @override
    def delete(self, account: str) -> None:
        self._at("before", "delete", account)
        super().delete(account)
        self._at("after", "delete", account)


MAIN, PENDING = KEY_ACCOUNT, PENDING_ACCOUNT
# each step's end, as the Keychain call around it; R1 ends in the flag's write, R4 is the SIGKILL test
STEPS = {
    "C1": ("after", "add", MAIN, 1),
    "C2": ("after", "read", MAIN, 2),  # the read-back
    "P1": ("after", "update", MAIN, 1),
    "P2": ("after", "delete", PENDING, 1),
    "X1": ("before", "read", MAIN, 1),  # after the probe, before any write
    "X2": ("after", "add", MAIN, 1),  # no main item: the restore adds it
    "X3": ("after", "delete", PENDING, 1),
    "R2": ("before", "add", PENDING, 1),
    "R3": ("after", "read", PENDING, 1),  # added and read back, before the rekey
    "R5": ("before", "update", MAIN, 1),  # rekeyed and checked: the file is under the new key
    "R6": ("after", "update", MAIN, 1),
    "R7": ("after", "delete", PENDING, 2),  # the first delete is step 4's, before the rotation
}

CHILD = """
import os, sys
from pathlib import Path
from secretarybird import dbkey, store
from tests.test_dbkey_crash import DIED, Stop
folder, keychain_file, sequence = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
when, call, account, nth = sys.argv[4].split("|")
keychain = Stop(keychain_file, (when, call, account, int(nth)), exits=True)
if sequence in ("C3", "C4"):  # the link's two sides
    real = os.link
    def link(*args):
        if sequence == "C4":
            real(*args)
        print("stopped", flush=True)
        os._exit(DIED)
    store.os.link = link
def flag():
    (folder.parent / "flag").write_text("off")
    if sequence == "R1":
        print("stopped", flush=True)
        os._exit(DIED)
    print("R1", flush=True)
if sequence.startswith("R"):
    dbkey.start(folder, keychain, app=True, rotate=flag)
elif sequence.startswith("X"):
    dbkey.restore(folder, keychain, sys.argv[5])
else:
    dbkey.start(folder, keychain, app=True)
print("done", flush=True)
os._exit(DIED if sequence == "C5" else 0)
"""


def history(folder: Path, key: Key) -> list[tuple[str, bytes]]:
    folder.mkdir(exist_ok=True)
    store.create(folder, key)
    db = store.connect(folder, key, write=True)
    for number in range(ROWS):
        store.add_dictation(db, {"id": f"d-{number}", "text": "a dictation"}, bytes([number]) * BLOB)
    db.close()
    return rows(folder, key)


def rows(folder: Path, key: Key) -> list[tuple[str, bytes]]:
    db = store.connect(folder, key, write=False)
    try:
        return [(r[0], bytes(r[1])) for r in db.execute("SELECT id, audio FROM dictations ORDER BY seq")]
    finally:
        db.close()


NONE = "after|none|none|0"


def child(folder: Path, keychain: Path, sequence: str, *extra: str) -> subprocess.Popen[str]:
    stop = "|".join(map(str, STEPS[sequence])) if sequence in STEPS else NONE
    return subprocess.Popen(
        [sys.executable, "-c", CHILD, str(folder), str(keychain), sequence, stop, *extra],
        stdout=subprocess.PIPE,
        text=True,
        cwd=REPO,
    )


def recovered(folder: Path, keychain: FakeKeychain, kept: list[tuple[str, bytes]]) -> dbkey.Started:
    """The next start after the fault: open with the main item, no pending one, every row there."""
    started = dbkey.start(folder, keychain, app=True)
    assert started.outcome in {Outcome.OPEN, Outcome.FIRST_RUN}, started
    assert started.key is not None
    assert keychain.value(KEY_ACCOUNT) == started.key.hex()
    assert keychain.value(PENDING_ACCOUNT) is None
    assert rows(folder, started.key) == kept
    db = store.connect(folder, started.key, write=False)
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    db.close()
    again = dbkey.start(folder, keychain, app=True)
    assert (again.outcome, again.key) == (Outcome.OPEN, started.key)
    return started


def died_at(process: subprocess.Popen[str]) -> None:
    out = process.communicate(timeout=CHILD_LIMIT_S)[0].split()
    assert process.returncode == DIED, out
    assert "stopped" in out or out[-1] == "done", out


@pytest.mark.parametrize("stop", ["C1", "C2", "C3", "C4", "C5"])
def test_a_crash_at_any_creation_step_leaves_a_start_that_builds_or_opens(tmp_path: Path, stop: str) -> None:
    folder, keychain_file = tmp_path / "data", tmp_path / "keychain.json"
    folder.mkdir()
    FakeKeychain(keychain_file, items={})
    died_at(child(folder, keychain_file, stop))
    started = recovered(folder, FakeKeychain(keychain_file), [])
    assert started.key is not None


@pytest.mark.parametrize("stop", ["C1", "C2"])
def test_a_failure_at_a_creation_step_leaves_a_start_that_builds_or_opens(tmp_path: Path, stop: str) -> None:
    keychain = Stop(None, STEPS[stop], exits=False)
    assert dbkey.start(tmp_path, keychain, app=True).outcome is Outcome.CANNOT_OPEN
    recovered(tmp_path, keychain, [])  # its stop is past: the next start runs through


def stopped_rotation(tmp_path: Path) -> tuple[Path, Path, list[tuple[str, bytes]]]:
    """A rotation stopped after the rekey: the history under NEW, the main item still OLD."""
    folder, keychain_file = tmp_path / "data", tmp_path / "keychain.json"
    kept = history(folder, NEW)
    FakeKeychain(keychain_file, items={KEY_ACCOUNT: OLD.hex(), PENDING_ACCOUNT: NEW.hex()})
    return folder, keychain_file, kept


@pytest.mark.parametrize("stop", ["P1", "P2"])
@pytest.mark.parametrize("exits", [True, False], ids=["killed", "raised"])
def test_a_stop_at_either_promotion_step_ends_with_the_new_key_as_main(
    tmp_path: Path, stop: str, *, exits: bool
) -> None:
    folder, keychain_file, kept = stopped_rotation(tmp_path)
    if exits:
        died_at(child(folder, keychain_file, stop))
    else:
        dbkey.start(folder, Stop(keychain_file, STEPS[stop], exits=False), app=True)
    assert recovered(folder, FakeKeychain(keychain_file), kept).key == NEW


@pytest.mark.parametrize("stop", ["X1", "X2", "X3"])
@pytest.mark.parametrize("exits", [True, False], ids=["killed", "raised"])
def test_a_stop_at_any_restore_step_asks_again_or_opens(tmp_path: Path, stop: str, *, exits: bool) -> None:
    folder, keychain_file = tmp_path / "data", tmp_path / "keychain.json"
    kept = history(folder, OLD)
    FakeKeychain(keychain_file, items={PENDING_ACCOUNT: NEW.hex()})
    if exits:
        died_at(child(folder, keychain_file, stop, OLD.recovery()))
    else:
        dbkey.restore(folder, Stop(keychain_file, STEPS[stop], exits=False), OLD.recovery())
    keychain = FakeKeychain(keychain_file)
    if dbkey.start(folder, keychain, app=True).outcome is Outcome.ASK:  # nothing was written yet
        assert stop == "X1"
        assert dbkey.restore(folder, keychain, OLD.recovery()).result is dbkey.Restored.OK
    assert recovered(folder, keychain, kept).key == OLD


@pytest.mark.parametrize("stop", ["R1", "R2", "R3", "R5", "R6", "R7"])
@pytest.mark.parametrize("exits", [True, False], ids=["killed", "raised"])
def test_a_stop_at_any_rotation_step_leaves_the_history_whole_under_the_main_key(
    tmp_path: Path, stop: str, *, exits: bool
) -> None:
    folder, keychain_file = tmp_path / "data", tmp_path / "keychain.json"
    kept = history(folder, OLD)
    FakeKeychain(keychain_file, items={KEY_ACCOUNT: OLD.hex()})
    if exits:
        died_at(child(folder, keychain_file, stop))
        assert (tmp_path / "flag").read_text() == "off"  # R1 ran first: the flag is off whatever came after
    elif stop != "R1":
        dbkey.start(folder, Stop(keychain_file, STEPS[stop], exits=False), app=True, rotate=lambda: None)
    recovered(folder, FakeKeychain(keychain_file), kept)


def test_kills_inside_the_rekey_leave_old_or_new_never_neither(tmp_path: Path) -> None:
    rng = random.Random(4)  # reproducible kill times
    for kill in range(R4_KILLS):
        folder, keychain_file = tmp_path / f"data{kill}", tmp_path / f"keychain{kill}.json"
        kept = history(folder, OLD)
        FakeKeychain(keychain_file, items={KEY_ACCOUNT: OLD.hex()})
        process = child(folder, keychain_file, "R4")
        assert process.stdout is not None
        while process.stdout.readline().strip() != "R1":
            pass
        time.sleep(rng.uniform(0.0, 0.03))
        os.kill(process.pid, signal.SIGKILL)
        process.communicate(timeout=CHILD_LIMIT_S)
        recovered(folder, FakeKeychain(keychain_file), kept)


READER = """
import sys
from pathlib import Path
from secretarybird import dbkey, store
from tests.support import FakeKeychain
folder, keychain = Path(sys.argv[1]), FakeKeychain(Path(sys.argv[2]))
while not (folder.parent / "stop").exists():
    key = dbkey.Key.from_hex(keychain.value(dbkey.KEY_ACCOUNT) or "")
    try:
        db = store.connect(folder, key, write=False)
        print("rows", db.execute("SELECT count(*) FROM dictations").fetchone()[0], flush=True)
        db.close()
    except store.Error as error:
        print(store.error_name(error), flush=True)
"""


def test_a_reader_in_a_loop_during_ten_rotations_sees_rows_or_not_a_database_only(tmp_path: Path) -> None:
    folder, keychain_file = tmp_path / "data", tmp_path / "keychain.json"
    kept = history(folder, OLD)
    keychain = FakeKeychain(keychain_file, items={KEY_ACCOUNT: OLD.hex()})
    reader = subprocess.Popen(
        [sys.executable, "-c", READER, str(folder), str(keychain_file)], stdout=subprocess.PIPE, text=True, cwd=REPO
    )
    assert reader.stdout is not None
    assert reader.stdout.readline().startswith("rows")
    keys = []
    for _ in range(10):
        started = dbkey.start(folder, keychain, app=True, rotate=lambda: None)
        assert (started.outcome, started.changed, started.card) == (Outcome.OPEN, True, None)  # R5 passed
        keys.append(started.key)
    (tmp_path / "stop").write_text("")
    seen = set(reader.communicate(timeout=CHILD_LIMIT_S)[0].splitlines())
    assert seen <= {f"rows {ROWS}", store.NOT_A_DATABASE}
    assert len(set(keys)) == 10
    assert recovered(folder, keychain, kept).key == keys[-1]


def test_a_reader_holding_a_read_transaction_across_the_rekey_does_not_break_its_check(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    kept = history(folder, OLD)
    keychain = FakeKeychain(items={KEY_ACCOUNT: OLD.hex()})
    reader = store.connect(folder, OLD, write=False)
    reader.execute("BEGIN")
    assert reader.execute("SELECT count(*) FROM dictations").fetchone() == (ROWS,)
    started = dbkey.start(folder, keychain, app=True, rotate=lambda: None)
    assert (started.changed, started.card) == (True, None)
    reader.close()
    recovered(folder, keychain, kept)
