"""Estimate whether a cue reached a saved dictation's FLAC recording, and how loud it is there.

Usage: pixi run python scripts/cue_leak.py FLAC --cue start|stop|problem [--at SECONDS] [--window SECONDS]
The script runs a matched filter at every lag and prints one JSON object of numbers, never the audio.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import soundfile
import soxr

from secretarybird.sounds import CUES, Cue

Z_HEARD = 10.0  # Noise alone reached 7.6 in synthetic trials.
CORRELATION_HEARD = 0.15  # Noise alone reached 0.13.
MAD_TO_SIGMA = 1.4826
FLOOR = 1e-12


@dataclass(frozen=True)
class Leak:
    heard: bool
    at_s: float
    gain_db: float  # Relative to the cue file's own level.
    peak_dbfs: float
    correlation: float
    z: float  # Robust z-score of the correlation, from the median and MAD of the other lags.


def load_cue(cue: Cue, rate: int, folder: Path = CUES) -> np.ndarray:
    samples, cue_rate = soundfile.read(folder / f"{cue}.caf", dtype="float64")
    return samples if cue_rate == rate else soxr.resample(samples, cue_rate, rate)


def estimate(
    recording: np.ndarray, rate: int, cue: np.ndarray, at_s: float | None = None, window_s: float = 0.3
) -> Leak:
    """Find `cue` in `recording` and measure how loud it is there.

    Both arrays are mono at `rate`. When `at_s` is given, search only near it.
    """
    n = len(cue)
    first = 0 if at_s is None else max(0, round((at_s - window_s) * rate))
    last = len(recording) - n if at_s is None else min(len(recording) - n, round((at_s + window_s) * rate))
    if last < first:
        raise ValueError("the recording is shorter than the cue at that place")
    span = recording[first : last + n]
    lags = len(span) - n + 1
    size = 1 << int(np.ceil(np.log2(len(span) + n)))
    dot = np.fft.irfft(np.fft.rfft(span, size) * np.conj(np.fft.rfft(cue, size)), size)[:lags]
    energy = np.concatenate([[0.0], np.cumsum(span**2)])
    local = energy[n : n + lags] - energy[:lags]
    cue_energy = float(cue @ cue)
    correlation = dot / np.sqrt(np.maximum(local, FLOOR) * cue_energy)
    best = int(np.argmax(np.abs(correlation)))
    rest = np.delete(np.abs(correlation), np.arange(max(0, best - n), min(lags, best + n)))
    spread = MAD_TO_SIGMA * float(np.median(np.abs(rest - np.median(rest)))) if len(rest) else 0.0
    z = (abs(correlation[best]) - float(np.median(rest))) / spread if spread > 0 else 0.0
    gain = abs(float(dot[best])) / cue_energy
    peak = gain * float(np.max(np.abs(cue)))
    return Leak(
        heard=bool(z >= Z_HEARD and abs(correlation[best]) >= CORRELATION_HEARD),
        at_s=round((first + best) / rate, 4),
        gain_db=round(20 * np.log10(max(gain, FLOOR)), 1),
        peak_dbfs=round(20 * np.log10(max(peak, FLOOR)), 1),
        correlation=round(float(correlation[best]), 4),
        z=round(float(z), 1),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("flac", type=Path)
    parser.add_argument("--cue", type=Cue, choices=list(Cue), required=True)
    parser.add_argument("--at", type=float, default=None, help="seconds into the FLAC where the cue should start")
    parser.add_argument("--window", type=float, default=0.3, help="seconds searched either side of --at")
    args = parser.parse_args()
    samples, rate = soundfile.read(args.flac, dtype="float64", always_2d=True)
    leak = estimate(samples.mean(axis=1), rate, load_cue(args.cue, rate), args.at, args.window)
    print(json.dumps(asdict(leak)))


if __name__ == "__main__":
    main()
