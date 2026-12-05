"""Make the bundled cues and the silent warm-up sound as CAF files in src/secretarybird/assets/cues/.

Usage: pixi run python scripts/make_cues.py [--out DIR]. The cues are original additive tones, and
tests/test_sounds.py checks them.
"""

from __future__ import annotations

import argparse
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import soundfile

RATE = 44100
PEAK_DBFS = -18.0
FADE_S = 0.005
DECAY_TO = 0.5  # A note ends at this fraction of its starting level, so it sounds struck.
# Each harmonic is (multiple, amplitude). The upper harmonics keep A3 audible on laptop speakers.
HARMONICS = ((1, 1.0), (2, 0.3), (3, 0.15))
WARM_S = 0.02

E5, B5, A3 = 659.25, 987.77, 220.0
CUES: dict[str, tuple[tuple[float, float], ...]] = {
    "start": ((E5, 0.040), (B5, 0.040)),
    "stop": ((B5, 0.045), (E5, 0.045)),
    "problem": ((A3, 0.140),),
}  # Each note is (Hz, seconds).
WARM = "warm"
OUT = Path(__file__).resolve().parent.parent / "src" / "secretarybird" / "assets" / "cues"
AFCONVERT = "/usr/bin/afconvert"


def note(hz: float, seconds: float) -> np.ndarray:
    """Return one note with harmonics, decay and fades, scaled to a peak of 1."""
    n = round(seconds * RATE)
    t = np.arange(n) / RATE
    tone = sum(weight * np.sin(2 * np.pi * hz * multiple * t) for multiple, weight in HARMONICS)
    envelope = DECAY_TO ** (t / seconds)
    ramp = round(FADE_S * RATE)
    fade = 0.5 - 0.5 * np.cos(np.pi * np.arange(ramp) / ramp)
    envelope[:ramp] *= fade
    envelope[-ramp:] *= fade[::-1]
    shaped = np.asarray(tone) * envelope
    return shaped / np.max(np.abs(shaped))


def synthesise(name: str) -> np.ndarray:
    if name == WARM:
        return np.zeros(round(WARM_S * RATE), dtype=np.float32)
    samples = np.concatenate([note(hz, seconds) for hz, seconds in CUES[name]])
    return (samples * 10 ** (PEAK_DBFS / 20)).astype(np.float32)


def write(name: str, folder: Path) -> Path:
    caf = folder / f"{name}.caf"
    with tempfile.TemporaryDirectory() as scratch:
        wav = Path(scratch) / f"{name}.wav"
        soundfile.write(wav, synthesise(name), RATE, subtype="PCM_16")
        subprocess.run([AFCONVERT, "-f", "caff", "-d", "LEI16", str(wav), str(caf)], check=True)
    return caf


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUT, help="the folder for the CAF files")
    folder = parser.parse_args().out
    folder.mkdir(parents=True, exist_ok=True)
    for name in (*CUES, WARM):
        print(write(name, folder))


if __name__ == "__main__":
    main()
