"""Encode 16 kHz FLAC audio in memory, write files durably, and hold the data folder's lock."""

from __future__ import annotations

import fcntl
import io
import os
from typing import IO, TYPE_CHECKING

import numpy as np
import soundfile as sf
import soxr

from secretarybird.private import make_private_folder, private_opener

if TYPE_CHECKING:
    from pathlib import Path

SAMPLE_RATE = 16_000  # The sample rate the model takes.
RESAMPLE_QUALITY = "HQ"  # soxr's high-quality setting.
FLAC_SUBTYPE = "PCM_16"  # The format the ASR corpora use.
LOCK_FILE = ".secretarybird.lock"


def flush_to_drive(handle: IO[bytes] | IO[str]) -> None:
    """Flush a file through the drive's cache, which a plain fsync on macOS does not do."""
    handle.flush()
    fcntl.fcntl(handle.fileno(), fcntl.F_FULLFSYNC)


def sync_folder(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def to_16k(samples: np.ndarray, rate: int) -> np.ndarray:
    """Resample to 16 kHz and clip to full scale, because an integer FLAC would wrap a float beyond it."""
    resampled = samples if rate == SAMPLE_RATE else soxr.resample(samples, rate, SAMPLE_RATE, quality=RESAMPLE_QUALITY)
    return np.clip(np.asarray(resampled, dtype=np.float32), -1.0, 1.0)


def flac_in_memory(samples: np.ndarray) -> tuple[bytes, np.ndarray]:
    """Return FLAC bytes and the samples read back from them, so the model hears exactly what is stored."""
    buffer = io.BytesIO()
    sf.write(buffer, samples, SAMPLE_RATE, subtype=FLAC_SUBTYPE, format="FLAC")
    data = buffer.getvalue()
    back, rate = sf.read(io.BytesIO(data), dtype="float32")
    if rate != SAMPLE_RATE or len(back) != len(samples):
        raise ValueError(f"the FLAC read back as {len(back)} samples at {rate} Hz, not {len(samples)} at {SAMPLE_RATE}")
    return data, np.asarray(back, dtype=np.float32)


def hold_lock(folder: Path) -> IO[str] | None:
    """Lock the data folder while the returned file stays open. Return None when another run holds the lock."""
    make_private_folder(folder)
    handle = open(folder / LOCK_FILE, "a", opener=private_opener)  # noqa: SIM115
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle
