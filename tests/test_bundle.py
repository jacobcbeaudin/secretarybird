from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Generator

pytestmark = pytest.mark.skipif(
    os.environ.get("SECRETARYBIRD_BUNDLE_TESTS") != "1",
    reason="builds and opens an app: set SECRETARYBIRD_BUNDLE_TESTS=1",
)

REPO = Path(__file__).resolve().parents[1]
BUILD_APP = REPO / "packaging" / "build_app.sh"
LSREGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
APP_WORKTREE = REPO.parent / "secretarybird-app"
INSTALLED_APP = Path.home() / "Applications" / "Secretarybird.app"
APP = "Secretarybird.app"
LOG = "secretarybird.log"
ENV = REPO / ".pixi" / "envs" / "default"
DYLIB = ".pixi/envs/default/lib/libpython3.12.dylib"
LOG_ROTATE_BYTES = 5 * 1024 * 1024  # Matches the launcher's constant of the same name.
LOG_MODE = 0o600
OLD_LOG_MODE = 0o644  # A log left by an older build was readable by all.
EXIT_NO_PYTHON = 70  # Matches the launcher's constant of the same name.
ICONSET_IMAGES = 10  # Five point sizes at 1x and 2x.
LARGEST_ICON_PX = 1024
RUN_LIMIT_S = 60  # A bundle that has not exited by then has hung.
STUB_LINGER_S = 1.0  # The stub lingers because `open -W` fails to wait on a process that exits before it attaches.
STUB_LINE = "stub: Python ran inside the bundle"
STUB = f"""
import faulthandler, json, os, sys, time
print({STUB_LINE!r})
print(json.dumps({{
    "prefix": sys.prefix,
    "cwd": os.getcwd(),
    "offline": os.environ.get("HF_HUB_OFFLINE"),
    "faulthandler": faulthandler.is_enabled(),
    "executable": os.environ.get("PYTHONEXECUTABLE"),
}}))
time.sleep({STUB_LINGER_S})
"""
EXPECTED_PLIST = {
    "CFBundleIdentifier": "local.secretarybird.dev",
    "CFBundleName": "Secretarybird",
    "CFBundleDisplayName": "Secretarybird",
    "CFBundleExecutable": "Secretarybird",
    "CFBundleIconFile": "AppIcon",
    "LSUIElement": True,
    "LSMultipleInstancesProhibited": True,
    "LSAppNapIsDisabled": True,
    "LSMinimumSystemVersion": "14.0",
    "SBNoAlert": True,
}
PRESENT_KEYS = (
    "NSMicrophoneUsageDescription",
    "NSAudioCaptureUsageDescription",
    "CFBundleShortVersionString",
    "CFBundleVersion",
)


def run(*argv: str | Path, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(a) for a in argv], capture_output=True, text=True, check=check, timeout=RUN_LIMIT_S)


def build(out: Path, *extra: str | Path) -> Path:
    run("/bin/bash", BUILD_APP, "--dev", out, *extra)
    return out / APP


def discard(app: Path) -> None:
    run(LSREGISTER, "-u", app, check=False)
    shutil.rmtree(app.parent, ignore_errors=True)


@pytest.fixture(scope="module")
def stub_app(tmp_path_factory: pytest.TempPathFactory) -> Generator[Path]:
    """Build a dev bundle whose SBPythonArgs run a stub that prints a line and exits 0."""
    out = tmp_path_factory.mktemp("bundle")
    stub = out / "stub.py"
    stub.write_text(STUB)
    app = build(out, "--", stub)
    yield app
    discard(app)


@pytest.fixture(scope="module")
def broken_app(tmp_path_factory: pytest.TempPathFactory) -> Generator[Path]:
    """Build a dev bundle whose SBRepoPath has no pixi env, so libpython cannot load."""
    out = tmp_path_factory.mktemp("broken")
    app = build(out, "--repo-path", out / "no-repo")
    yield app
    discard(app)


def plist(app: Path) -> dict[str, object]:
    shown = run("/usr/bin/plutil", "-convert", "json", "-o", "-", app / "Contents" / "Info.plist")
    return {str(key): value for key, value in json.loads(shown.stdout).items()}


def open_and_wait(app: Path) -> None:
    run("/usr/bin/open", "-g", "-j", "-W", app)


def test_signature_is_ad_hoc_and_valid(stub_app: Path) -> None:
    run("/usr/bin/codesign", "--verify", "--strict", stub_app)
    shown = run("/usr/bin/codesign", "-dv", stub_app).stderr
    assert "Signature=adhoc" in shown
    assert "Identifier=local.secretarybird.dev" in shown
    assert "runtime" not in shown


def test_info_plist_has_every_key(stub_app: Path) -> None:
    keys = plist(stub_app)
    for key, value in EXPECTED_PLIST.items():
        assert keys[key] == value, key
    for key in PRESENT_KEYS:
        assert keys[key], key
    assert keys["SBRepoPath"] == str(REPO)
    assert keys["SBLogPath"] == str(stub_app.parent / LOG)
    assert keys["SBPythonArgs"] == [str(stub_app.parent / "stub.py")]


def test_icon_has_every_size(stub_app: Path, tmp_path: Path) -> None:
    iconset = tmp_path / "AppIcon.iconset"
    run("/usr/bin/iconutil", "-c", "iconset", stub_app / "Contents" / "Resources" / "AppIcon.icns", "-o", iconset)
    images = sorted(iconset.iterdir())
    assert len(images) == ICONSET_IMAGES
    largest = run("/usr/bin/sips", "-g", "pixelWidth", iconset / "icon_512x512@2x.png").stdout
    assert f"pixelWidth: {LARGEST_ICON_PX}" in largest


def test_open_runs_python_in_the_bundle(stub_app: Path) -> None:
    log = stub_app.parent / LOG
    log.unlink(missing_ok=True)
    open_and_wait(stub_app)
    lines = log.read_text().splitlines()
    assert STUB_LINE in lines
    seen = json.loads(lines[lines.index(STUB_LINE) + 1])
    assert Path(seen["prefix"]).resolve() == ENV.resolve()
    assert Path(seen["cwd"]).resolve() == REPO
    assert seen["offline"] == "1"
    assert seen["faulthandler"] is True
    assert seen["executable"] == str(ENV / "bin" / "python3.12")
    assert stat.S_IMODE(log.stat().st_mode) == LOG_MODE


def test_log_rotates_at_the_limit(stub_app: Path) -> None:
    log = stub_app.parent / LOG
    old = stub_app.parent / f"{LOG}.1"
    old.write_text("an older rotation, replaced\n")
    log.write_bytes(b"x" * LOG_ROTATE_BYTES)
    log.chmod(OLD_LOG_MODE)
    open_and_wait(stub_app)
    assert old.stat().st_size == LOG_ROTATE_BYTES
    assert STUB_LINE in log.read_text().splitlines()
    assert stat.S_IMODE(log.stat().st_mode) == LOG_MODE


def test_missing_python_exits_and_names_the_dylib(broken_app: Path) -> None:
    executable = broken_app / "Contents" / "MacOS" / "Secretarybird"
    ran = run(executable, check=False)
    assert ran.returncode == EXIT_NO_PYTHON
    logged = (broken_app.parent / LOG).read_text()
    assert str(broken_app.parent / "no-repo" / DYLIB) in logged
    assert "alert skipped: SBNoAlert" in logged


@pytest.mark.skipif(APP_WORKTREE.resolve() == REPO, reason="in the app worktree a local build would really run")
@pytest.mark.parametrize("argv", [(), ("--repo-path", str(REPO)), ("--", "-c", "pass")])
def test_local_build_refuses_outside_the_app_worktree(argv: tuple[str, ...]) -> None:
    before = INSTALLED_APP.stat().st_mtime if INSTALLED_APP.exists() else None
    refused = run("/bin/bash", BUILD_APP, *argv, check=False)
    assert refused.returncode != 0
    assert "build_app.sh:" in refused.stderr
    assert (INSTALLED_APP.stat().st_mtime if INSTALLED_APP.exists() else None) == before
