from __future__ import annotations

from typing import TYPE_CHECKING

from secretarybird import REPOSITORY, check

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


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


def test_the_history_check_builds_writes_and_reads_an_encrypted_history_in_a_temporary_folder() -> None:
    result = check.check_store()
    assert result.passed, result.value
    assert "SQLCipher 4." in result.value
