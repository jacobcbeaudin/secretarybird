from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import override

import pytest

from secretarybird import dbkey, store
from secretarybird.dbkey import KEY_ACCOUNT, PENDING_ACCOUNT, Item, Key, KeychainError, Outcome
from tests import support
from tests.support import FakeKeychain

_files = support.only_tmp_files

REPO = Path(__file__).resolve().parents[1]  # The child process imports tests from here.
OLD = Key(bytes(range(32)))
NEW = Key(bytes(range(50, 82)))
ROWS = 30
BLOB = 8_000
CHILD_LIMIT_S = 20.0
DIED = 9


class Stop(FakeKeychain):
    """Stop the stand-in Keychain before or after its `nth` (call, account).

    In a child process it stops by exiting, and otherwise by raising.
    """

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
# Crash points in a 0.1.0 rotation.
STEPS = {
    "C1": ("after", "add", MAIN, 1),
    "C2": ("after", "read", MAIN, 2),  # The read-back.
    "P1": ("after", "update", MAIN, 1),
    "P2": ("after", "delete", PENDING, 1),
    "X1": ("before", "read", MAIN, 1),  # After the probe, before any write.
    "X2": ("after", "add", MAIN, 1),  # There is no main item, so the restore adds it.
    "X3": ("after", "delete", PENDING, 1),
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
if sequence.startswith("X"):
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
    """Check the next start after the fault: it opens with the main item, no pending item, and every row there."""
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
    recovered(tmp_path, keychain, [])  # Its stop is already past, so the next start runs through.


def stopped_rotation(tmp_path: Path) -> tuple[Path, Path, list[tuple[str, bytes]]]:
    """Set up a 0.1.0 rotation that crashed after the rekey.

    The history uses NEW, but the main Keychain item is still OLD.
    """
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
    if dbkey.start(folder, keychain, app=True).outcome is Outcome.ASK:  # Nothing was written yet.
        assert stop == "X1"
        assert dbkey.restore(folder, keychain, OLD.recovery()).result is dbkey.Restored.OK
    assert recovered(folder, keychain, kept).key == OLD
