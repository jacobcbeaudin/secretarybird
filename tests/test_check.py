from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING

import numpy as np
import pytest
from structlog.testing import capture_logs

from secretarybird import REPOSITORY, check
from secretarybird.settings import Settings

if TYPE_CHECKING:
    from pathlib import Path


def test_the_checkout_matches_its_lock() -> None:
    assert check.PIXI_LOCK == REPOSITORY / "pixi.lock"
    assert check.check_environment().passed


def test_code_outside_a_checkout_says_so_in_one_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "PIXI_LOCK", tmp_path / "pixi.lock")
    assert check.check_environment() == check.failed("no pixi.lock beside the code (not a checkout)")


def test_a_release_bundle_skips_the_lock_comparison(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "PIXI_LOCK", tmp_path / "pixi.lock")
    monkeypatch.setattr(check.runloop, "own_app_path", lambda: tmp_path / "Secretarybird.app")
    assert check.check_environment() == check.passed("Secretarybird.app: a release bundle, not a checkout: skipped")


class FakeDistribution:
    def __init__(self, *tags: str, version: str = "0.32.4") -> None:
        self.version = version
        self.wheel = "Wheel-Version: 1.0\nRoot-Is-Purelib: false\n" + "".join(f"Tag: {t}\n" for t in tags)

    def read_text(self, filename: str) -> str | None:
        return self.wheel if filename == "WHEEL" else None


def installed(monkeypatch: pytest.MonkeyPatch, **wheels: FakeDistribution) -> None:
    real = check.importlib.metadata.distribution
    monkeypatch.setattr(check.importlib.metadata, "distribution", lambda name: wheels.get(name) or real(name))


LOCK = """environments:
  default:
    packages:
      osx-arm64:
      - pypi: https://example.org/mlx-0.32.4-cp312-cp312-macosx_14_0_arm64.whl
      - pypi: https://example.org/h11-0.16.0-py3-none-any.whl
packages:
- pypi: https://example.org/mlx-0.32.4-cp312-cp312-macosx_14_0_arm64.whl
  name: mlx
  version: 0.32.4
- pypi: https://example.org/h11-0.16.0-py3-none-any.whl
  name: h11
  version: 0.16.0
"""


def test_the_lock_gives_each_wheel_its_platform_tags_and_none_for_a_pure_python_wheel() -> None:
    _, versions, platforms = check.locked_versions(LOCK, "default")
    assert versions == {"mlx": "0.32.4", "h11": "0.16.0"}
    assert platforms == {"mlx": {"macosx_14_0_arm64"}, "h11": set()}


def test_a_wheel_built_for_the_locked_platform_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    installed(monkeypatch, mlx=FakeDistribution("cp312-cp312-macosx_14_0_arm64"))
    assert check.stale_wheels({"mlx": {"macosx_14_0_arm64"}}) == []


def test_a_pure_python_wheel_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    installed(monkeypatch, h11=FakeDistribution("cp312-cp312-macosx_26_0_arm64"))
    assert check.stale_wheels({"h11": set()}) == []


def test_a_same_version_wheel_for_another_platform_fails_and_says_reinstall(monkeypatch: pytest.MonkeyPatch) -> None:
    installed(monkeypatch, mlx=FakeDistribution("cp312-cp312-macosx_26_0_arm64"))
    result = check.check_environment()
    assert not result.passed
    assert "mlx wheel macosx_26_0_arm64 (locked macosx_14_0_arm64)" in result.value
    assert result.value.endswith("run `pixi reinstall --locked` in the repository")


@dataclass
class FakeRecording:
    first_frame_ns: int | None
    device: str = "Alex's AirPods"
    rate: int = 48000
    opened_ns: int = 0
    blocks: list[np.ndarray] = field(default_factory=lambda: [np.full(480, 0.25, dtype=np.float32)])

    def close(self) -> None:
        pass

    def samples(self) -> np.ndarray:
        return np.concatenate(self.blocks)


@pytest.mark.parametrize("first_frame_ns", [1_000_000, None])
def test_the_microphone_check_reports_the_default_input_and_never_the_devices_name(
    first_frame_ns: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    recording = FakeRecording(first_frame_ns)
    monkeypatch.setattr(check, "Microphone", lambda _now: SimpleNamespace(open=lambda _indicator: recording))
    monkeypatch.setattr(check, "FIRST_FRAME_LIMIT_S", 0.01)
    monkeypatch.setattr(check, "MIC_LISTEN_S", 0)
    result = check.check_microphone()
    assert result.passed == (first_frame_ns is not None)
    assert result.value.startswith("the default input")
    assert "AirPods" not in result.value


def test_a_step_that_raises_is_reported_by_its_type_and_never_its_message(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> check.Result:
        raise RuntimeError("no input device (Alex's AirPods)")

    for step in ("check_environment", "check_store", "check_microphone", "check_permissions"):
        monkeypatch.setattr(check, step, refuse)
    monkeypatch.setattr(check.engine.LocalEngine, "load", refuse)
    with capture_logs() as lines:
        assert check.run_check(Settings()) == 1
    values = {line["name"]: line["value"] for line in lines if line["event"] == "check.result"}
    assert values["microphone"] == "RuntimeError"
    assert "AirPods" not in str(lines)


def test_a_step_that_raises_one_of_this_projects_errors_keeps_its_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_args: object, **_kwargs: object) -> check.Result:
        raise check.engine.ModelError("open Secretarybird.app once to download it")

    def unplugged(*_args: object, **_kwargs: object) -> check.Result:
        raise check.MicrophoneError("no input device (PortAudioError)")

    def fine(*_args: object, **_kwargs: object) -> check.Result:
        return check.passed("fine")

    for step in ("check_environment", "check_store", "check_permissions"):
        monkeypatch.setattr(check, step, fine)
    monkeypatch.setattr(check, "check_microphone", unplugged)
    monkeypatch.setattr(check.engine.LocalEngine, "load", missing)
    with capture_logs() as lines:
        assert check.run_check(Settings()) == 1
    values = {line["name"]: line["value"] for line in lines if line["event"] == "check.result"}
    assert values["model"] == "ModelError: open Secretarybird.app once to download it"
    assert values["microphone"] == "MicrophoneError: no input device (PortAudioError)"
    assert values["transcription"] == "IndexError"


def test_the_history_check_builds_writes_and_reads_an_encrypted_history_in_a_temporary_folder() -> None:
    result = check.check_store()
    assert result.passed, result.value
    assert "SQLCipher 4." in result.value
