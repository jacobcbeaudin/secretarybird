from __future__ import annotations

import os
import random
import signal
import subprocess
import sys
import time
from typing import TYPE_CHECKING

from secretarybird import store

if TYPE_CHECKING:
    from pathlib import Path

KEY = bytes(range(32))
KILLS = 20
BLOB_BYTES = 150_000
KILLED_EXIT_LIMIT_S = 10.0  # A killed writer ends and closes its output in well under this time.
WRITER = """
import os, sys
from pathlib import Path
from secretarybird import store
folder, start, checkpoint = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3] == "1"
db = store.connect(folder, bytes(range(32)), write=True)
if checkpoint:
    db.execute("PRAGMA wal_autocheckpoint = 1")
blob = os.urandom(150_000)
number = start
while True:
    ident = f"d-{number}"
    store.add_dictation(db, {"id": ident, "text": "a saved dictation"}, blob)
    print(ident, flush=True)
    number += 1
"""


def test_every_acknowledged_row_survives_twenty_kills_and_the_file_stays_whole(tmp_path: Path) -> None:
    store.create(tmp_path, KEY)
    rng = random.Random(20)  # A fixed seed makes the kill times reproducible.
    acknowledged: list[str] = []
    start = 0
    for kill in range(KILLS):
        child = subprocess.Popen(
            # On odd kills, the writer checkpoints often so the kill can land in a checkpoint.
            [sys.executable, "-c", WRITER, str(tmp_path), str(start), str(kill % 2)],
            stdout=subprocess.PIPE,
            text=True,
        )
        assert child.stdout is not None
        first = child.stdout.readline()  # The writer is now writing, so a kill can land anywhere.
        assert first, "the writer ended before its first row"
        time.sleep(rng.uniform(0.0, 0.3))
        os.kill(child.pid, signal.SIGKILL)
        rest = child.communicate(timeout=KILLED_EXIT_LIMIT_S)[0]
        printed = [first.strip(), *rest.split("\n")[:-1]]  # Drop the last line, because a kill can cut it short.
        acknowledged += printed
        start += len(printed) + 2  # A cut-off id may have been saved without being acknowledged, so never reuse it.
    db = store.connect(tmp_path, KEY, write=True)
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    kept = {row["id"] for row in store.records(db, text=False)}
    assert set(acknowledged) <= kept
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert db.execute("PRAGMA cipher_integrity_check").fetchall() == []
    sizes = db.execute("SELECT DISTINCT length(audio) FROM dictations").fetchall()
    assert sizes == [(BLOB_BYTES,)]
    db.close()
