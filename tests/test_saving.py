from __future__ import annotations

import io
import os
import stat
from typing import TYPE_CHECKING

import numpy as np
import pytest
import soundfile as sf

from secretarybird import private, saving

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PERMISSIVE_UMASK = 0o000  # Under this umask, a mode left to the umask comes out as 0777 or 0666.
STRICT_UMASK = 0o777  # Under this umask, a mode left to the umask comes out as 0000.


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture(params=[PERMISSIVE_UMASK, STRICT_UMASK], ids=["permissive umask", "strict umask"])
def umask(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[None]:
    """Set the umask after `tmp_path` is made, so only what the test creates sees it."""
    assert tmp_path.is_dir()
    before = os.umask(request.param)
    yield
    os.umask(before)


def tone(seconds: float, rate: int) -> np.ndarray:
    t = np.arange(round(seconds * rate)) / rate
    return (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)


def test_a_flac_is_encoded_and_read_back_in_memory_and_the_model_hears_the_bytes(tmp_path: Path) -> None:
    samples = saving.to_16k(tone(3.0, 48_000), 48_000)
    data, heard = saving.flac_in_memory(samples)
    assert data[:4] == b"fLaC"
    assert len(heard) == len(samples) == 48_000
    assert np.array_equal(heard, sf.read(io.BytesIO(data), dtype="float32")[0])
    assert sf.info(io.BytesIO(data)).subtype == "PCM_16"
    assert np.max(np.abs(heard - samples)) <= 2**-15  # The error stays within half a 16-bit step.
    assert list(tmp_path.iterdir()) == []


def test_samples_beyond_full_scale_are_clipped_not_wrapped() -> None:
    assert np.max(saving.to_16k(np.full(160, 1.5, dtype=np.float32), 16_000)) == 1.0


def test_a_second_run_on_the_same_data_folder_is_refused(tmp_path: Path) -> None:
    first = saving.hold_lock(tmp_path)
    assert first is not None
    assert saving.hold_lock(tmp_path) is None
    first.close()
    second = saving.hold_lock(tmp_path)
    assert second is not None
    second.close()


@pytest.mark.usefixtures("umask")
def test_the_folder_and_the_lock_it_creates_are_owner_only(tmp_path: Path) -> None:
    data = tmp_path / "home" / "data"
    lock = saving.hold_lock(data)
    assert lock is not None
    lock.close()
    assert [mode(tmp_path / "home"), mode(data)] == [private.PRIVATE_DIR_MODE] * 2
    assert mode(data / saving.LOCK_FILE) == private.PRIVATE_FILE_MODE


def test_a_lock_that_exists_keeps_its_mode(tmp_path: Path) -> None:
    (tmp_path / saving.LOCK_FILE).write_text("")
    (tmp_path / saving.LOCK_FILE).chmod(0o644)
    lock = saving.hold_lock(tmp_path)
    assert lock is not None
    lock.close()
    assert mode(tmp_path / saving.LOCK_FILE) == 0o644
