"""Gate the dictionary on recordings by term recall, false edits, past dictations changed and apply time.

The script prints counts only and never prints a transcribed text.

Usage: pixi run python scripts/dictionary_gate.py FOLDER TERMS.tsv [--dictionary FILE] [--no-history]
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import soundfile as sf

from secretarybird import dbkey, dictionary, history, store
from secretarybird.macos import keychain as login_keychain
from secretarybird.saving import to_16k

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

GATE_P90_MS = 5.0
AUDIO = (".flac", ".wav")


def recalled(term: str, text: str) -> bool:
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text) is not None


def expected(tsv: Path) -> dict[str, str]:
    """Map each recording's file name to the term it must contain, or "" for a near-miss sentence."""
    with tsv.open(newline="", encoding="utf-8") as file:
        return {row[0]: (row[1] if len(row) > 1 else "").strip() for row in csv.reader(file, delimiter="\t") if row}


def past_texts(folder: Path, keychain: dbkey.Keychain) -> list[str] | str:
    """Return the texts of past dictations, read without changing the history.

    A str result is the reason they could not be read.
    """
    if not store.db_path(folder).exists():
        return []
    started = dbkey.start(folder, keychain, app=False)
    if started.outcome is not dbkey.Outcome.OPEN or started.key is None:
        return started.reason
    read = history.Reader(folder, started.key).dictations()
    return read.problems[0] if read.problems else [d.text for d in read.items]


def model_transcribe() -> Callable[[np.ndarray], str]:
    from secretarybird import engine  # Import here so MLX and the model load only for a real run.

    model = engine.load("float32")
    return lambda samples: engine.transcribe(model, samples)


def main(
    argv: Sequence[str] | None = None,
    keychain: dbkey.Keychain = login_keychain,
    transcribe: Callable[[np.ndarray], str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="The dictionary's gate, in counts only; never a text.")
    parser.add_argument("folder", type=Path, help="the recordings, FLAC or WAV")
    parser.add_argument("terms", type=Path, help="a TSV of file name and expected term (empty: a near-miss)")
    parser.add_argument("--dictionary", type=Path, default=dictionary.DEFAULT_FILE, help="the dictionary file")
    parser.add_argument("--data-folder", type=Path, default=store.DATA_FOLDER, help="the folder with the history")
    parser.add_argument("--no-history", action="store_true", help="skip the past dictations (no Keychain read)")
    args = parser.parse_args(argv)
    terms, problem = dictionary.Current(dictionary.DictionaryFile(args.dictionary)).read()
    if problem is not None:
        print(f"the dictionary did not load: {problem}")
        return 2
    wanted = expected(args.terms)
    files = sorted(p for p in args.folder.iterdir() if p.suffix.lower() in AUDIO and p.name in wanted)
    if not files or len(files) != len(wanted):
        print(f"{len(wanted) - len(files)} of the TSV's {len(wanted)} recordings are not in {args.folder}")
        return 2
    heard = transcribe or model_transcribe()
    before = after = edited = near = 0
    ms: list[float] = []
    for path in files:
        samples, rate = sf.read(path, dtype="float32", always_2d=True)
        text = heard(to_16k(samples.mean(axis=1), rate))
        started = time.perf_counter_ns()
        applied = dictionary.apply(terms, text)
        ms.append((time.perf_counter_ns() - started) / 1e6)
        if term := wanted[path.name]:
            before, after = before + recalled(term, text), after + recalled(term, applied.text)
        else:
            near, edited = near + 1, edited + bool(applied.changes)
    p50, p90 = (float(np.quantile(ms, q, method="inverted_cdf")) for q in (0.5, 0.9))  # Nearest rank, as in the report.
    print(f"terms in the dictionary: {len(terms.terms)}")
    print(f"term recall: {after}/{len(files) - near} with the dictionary, {before} without")
    print(f"false edits on near-miss clips: {edited}/{near}")
    past = [] if args.no_history else past_texts(args.data_folder, keychain)
    if isinstance(past, str):
        print(f"past dictations changed: not read ({past})")
    elif not args.no_history:
        print(f"past dictations changed: {dictionary.would_change(terms, past)}/{len(past)}")
    print(f"apply: p50 {p50:.2f} ms, p90 {p90:.2f} ms")
    passed = after >= before and edited == 0 and p90 < GATE_P90_MS
    print("GATE PASS" if passed else "GATE FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
