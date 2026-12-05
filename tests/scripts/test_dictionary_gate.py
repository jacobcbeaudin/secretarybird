"""Test the counts, verdict and history read of scripts/dictionary_gate.py, and that no line prints a text."""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING

import numpy as np
import pytest
import soundfile as sf

from scripts import dictionary_gate
from secretarybird import dbkey, dictionary
from secretarybird.dictionary import Term
from tests import support
from tests.support import FakeKeychain

if TYPE_CHECKING:
    from pathlib import Path

RATE = 44_100  # This is not 16 kHz, so the gate must resample as a dictation does.
SAID = {
    "t0.wav": ("Today I swam the former IM in five minutes.", "400 IM"),
    # The dictionary holds this edit back because "pie test" is ordinary words.
    "t1.flac": ("Run pie test on the module.", "pytest"),
    "c0.wav": ("The former manager left in June.", ""),
    "c1.wav": ("I am going to the store after lunch.", ""),
}
PAST = "We ship the former IM fix after lunch."


@pytest.fixture(autouse=True)
def no_latency_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn off the latency verdict, which fails under load. test_dictionary's speed test covers latency."""
    monkeypatch.setattr(dictionary_gate, "GATE_P90_MS", math.inf)


def setup(tmp_path: Path, terms: list[Term]) -> list[str]:
    """Write the recordings, TSV, dictionary and a one-dictation history, and return the gate's arguments."""
    folder = tmp_path / "recordings"
    folder.mkdir()
    for n, name in enumerate(SAID):
        sf.write(folder / name, np.full(RATE // 10 * (n + 1), 0.1, dtype=np.float32), RATE)
    (tmp_path / "terms.tsv").write_text("".join(f"{name}\t{term}\n" for name, (_, term) in SAID.items()))
    (tmp_path / "dictionary.toml").write_text(dictionary.encode(dictionary.check(terms)))
    assert support.history_in(tmp_path / "data").save({"id": "d-1", "text": PAST}, None) is None
    return [str(folder), str(tmp_path / "terms.tsv"), "--dictionary", str(tmp_path / "dictionary.toml")]


# Return each recording's text, picked by the recording's length.
def stand_in_model(samples: np.ndarray) -> str:
    return list(SAID.values())[round(len(samples) / 1600) - 1][0]


def run(
    args: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str], keychain: FakeKeychain | None = None
) -> tuple[int, list[str]]:
    keychain = keychain or FakeKeychain(items={dbkey.KEY_ACCOUNT: support.TEST_KEY.hex()})
    code = dictionary_gate.main([*args, "--data-folder", str(tmp_path / "data")], keychain, stand_in_model)
    out = capsys.readouterr().out
    assert not [text for text, _ in [*SAID.values(), (PAST, "")] if text in out]
    return code, out.splitlines()


def test_the_gate_prints_counts_only_and_passes_when_recall_holds_and_no_near_miss_changes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = setup(tmp_path, [Term("400 IM", ("former IM",)), Term("pytest", ("pie test",))])
    code, lines = run(args, tmp_path, capsys)
    assert code == 0
    assert lines[:4] == [
        "terms in the dictionary: 2",
        "term recall: 1/2 with the dictionary, 0 without",
        "false edits on near-miss clips: 0/2",
        "past dictations changed: 1/1",
    ]
    assert lines[4].startswith("apply: p50 ")
    assert lines[-1] == "GATE PASS"


def test_a_stall_in_apply_never_fails_the_gate_under_test(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    apply = dictionary.apply

    def stalled(terms: dictionary.Dictionary, text: str) -> dictionary.Applied:
        time.sleep(0.01)  # Simulate a scheduler stall, as under load.
        return apply(terms, text)

    monkeypatch.setattr(dictionary, "apply", stalled)
    code, lines = run(setup(tmp_path, [Term("400 IM", ("former IM",))]), tmp_path, capsys)
    assert (code, lines[-1]) == (0, "GATE PASS")


def test_a_near_miss_the_dictionary_changes_fails_the_gate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, lines = run(setup(tmp_path, [Term("Former", replace_common=True)]), tmp_path, capsys)
    assert (code, lines[2], lines[-1]) == (1, "false edits on near-miss clips: 1/2", "GATE FAIL")


def test_without_the_history_the_keychain_is_never_read(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args, keychain = setup(tmp_path, [Term("400 IM", ("former IM",))]), FakeKeychain()
    code, lines = run([*args, "--no-history"], tmp_path, capsys, keychain)
    assert (code, keychain.calls) == (0, [])
    assert not [line for line in lines if line.startswith("past dictations")]


def test_a_dictionary_that_does_not_load_or_a_missing_recording_stops_before_the_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = setup(tmp_path, [])
    (tmp_path / "dictionary.toml").write_text("version = 2\n")
    assert run(args, tmp_path, capsys)[0] == 2
    (tmp_path / "dictionary.toml").write_text("version = 1\n")
    (tmp_path / "recordings" / "c1.wav").unlink()
    code, lines = run(args, tmp_path, capsys)
    assert (code, lines) == (2, [f"1 of the TSV's 4 recordings are not in {tmp_path / 'recordings'}"])
