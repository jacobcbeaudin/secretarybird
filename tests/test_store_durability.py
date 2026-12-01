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
FIRST_ROW_LIMIT_S = 10.0  # the child imports and opens in well under this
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
    rng = random.Random(20)  # reproducible kill times
    acknowledged: list[str] = []
    start = 0
    for kill in range(KILLS):
        child = subprocess.Popen(
            [sys.executable, "-c", WRITER, str(tmp_path), str(start), str(kill % 2)],  # odd kills land in checkpoints
            stdout=subprocess.PIPE,
            text=True,
        )
        assert child.stdout is not None
        first = child.stdout.readline()  # writing: a kill can land anywhere now
        assert first, "the writer ended before its first row"
        time.sleep(rng.uniform(0.0, 0.3))
        os.kill(child.pid, signal.SIGKILL)
        rest = child.communicate(timeout=FIRST_ROW_LIMIT_S)[0]
        printed = [first.strip(), *rest.split("\n")[:-1]]  # a kill can cut the last line
        acknowledged += printed
        start += len(printed) + 2  # a cut id may be saved unacknowledged: never reuse it
    db = store.connect(tmp_path, KEY, write=True)
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    kept = {row["id"] for row in store.records(db, text=False)}
    assert set(acknowledged) <= kept
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert db.execute("PRAGMA cipher_integrity_check").fetchall() == []
    sizes = db.execute("SELECT DISTINCT length(audio) FROM dictations").fetchall()
    assert sizes == [(BLOB_BYTES,)]
    db.close()
