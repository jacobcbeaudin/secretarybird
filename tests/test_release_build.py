from __future__ import annotations

import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import sysconfig
from pathlib import Path
from string import Template
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Generator

pytestmark = pytest.mark.skipif(
    os.environ.get("SECRETARYBIRD_BUNDLE_TESTS") != "1",
    reason="builds, signs and opens an app: set SECRETARYBIRD_BUNDLE_TESTS=1",
)

REPO = Path(__file__).resolve().parents[1]
RELEASE = REPO / "packaging" / "release"
BUILD = RELEASE / "build_release.sh"
BUNDLE_PY = RELEASE / "bundle.py"
LSREGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
APP = "Secretarybird.app"
LOG = "secretarybird.log"
READ_ME = "Read Me.txt"
DMG_FORMAT = "ULFO"  # The fastest format. The release's ULMO only compresses harder.
BUILD_LIMIT_S = 600
RUN_LIMIT_S = 120
SITE = Path("Contents") / "Resources" / "python" / "lib" / "python3.12" / "site-packages"
DEV_BUNDLE_ID = "local.secretarybird.releasedev"
MIN_MACOS = "14.0"
MODEL_REPO = "mlx-community/parakeet-tdt-0.6b-v2"
MODEL_REVISION = "8ae155301e23d820d82aa60d24817c900e69e487"
EXCLUDED_IMPORTS = ("librosa", "numba", "llvmlite", "scipy", "sklearn", "rich", "pygments")
EXCLUDED_DISTS = (
    *("librosa", "numba", "llvmlite", "scipy", "scikit_learn", "rich", "pygments"),
    *("pytest", "ruff", "ty", "prek"),
)
ADHOC = "-"
IDENTITY = os.environ.get("SECRETARYBIRD_RELEASE_IDENTITY", ADHOC)
KEYCHAIN = os.environ.get("SECRETARYBIRD_RELEASE_KEYCHAIN", "")
AUDIO = "com.apple.security.device.audio-input"
LIBRARY_VALIDATION = "com.apple.security.cs.disable-library-validation"  # Ad-hoc only, because it has no Team ID.
ENTITLEMENTS = (AUDIO, LIBRARY_VALIDATION) if IDENTITY == ADHOC else (AUDIO,)
REFUSED_ENTITLEMENTS = ("com.apple.security.cs.allow-unsigned-executable-memory", "com.apple.security.cs.allow-jit")
STUB_LINE = "stub: the release bundle ran"
STUB_TEMPLATE = Template("""
import ctypes, importlib.util, io, json, sys, time

import Foundation
import mlx.core as mx
import numpy as np
import sounddevice
import soundfile
import soxr
import structlog

from secretarybird import check, engine  # what `secretarybird check` imports

dyld = ctypes.CDLL(None)
dyld._dyld_image_count.restype = ctypes.c_uint32
dyld._dyld_get_image_name.restype = ctypes.c_char_p
dyld._dyld_get_image_name.argtypes = [ctypes.c_uint32]
images = [dyld._dyld_get_image_name(i).decode() for i in range(dyld._dyld_image_count())]
flac = io.BytesIO()
soundfile.write(flac, soxr.resample(np.zeros(48000, np.float32), 48000, 16000), 16000, format="FLAC", subtype="PCM_16")
# the app's two libffi callbacks under the hardened runtime: PortAudio's cffi one and a PyObjC block
pa_callback = sounddevice._ffi.callback("PaStreamCallback")(lambda *_args: 0)
fired = []
timer = Foundation.NSTimer.timerWithTimeInterval_repeats_block_(0.0, False, lambda _timer: fired.append(True))
Foundation.NSRunLoop.currentRunLoop().addTimer_forMode_(timer, Foundation.NSDefaultRunLoopMode)
Foundation.NSRunLoop.currentRunLoop().runUntilDate_(Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.2))
print($line)
print(json.dumps({
    "cffi_callback": pa_callback is not None,
    "pyobjc_block": fired == [True],
    "prefix": sys.prefix,
    "path": [p for p in sys.path if p],
    "images": images,
    "modules": sorted(m for m in sys.modules if m.split(".")[0] in $excluded),
    "installed": [n for n in $excluded if importlib.util.find_spec(n) is not None],
    "parakeet": "parakeet_mlx" in sys.modules,
    "gpu": str(mx.default_device()),
    "metal": mx.metal.is_available(),
    "flac_bytes": flac.tell(),
    "portaudio": sounddevice.get_portaudio_version()[1],
    "structlog": structlog.__version__,
    "dont_write_bytecode": sys.dont_write_bytecode,
}))
time.sleep(1.0)  # `open -W` fails to wait on a process that exits before it attaches
""")
STUB = STUB_TEMPLATE.substitute(line=repr(STUB_LINE), excluded=repr(EXCLUDED_IMPORTS))
SYSTEM_PREFIXES = ("/usr/lib/", "/System/")
SMOKE_ARGS = ("-P", "-s")  # The launcher's default flags. The launcher sets every PYTHON* variable itself.
SMOKE_LINE = "smoke: "
SMOKE_TEMPLATE = Template("""
import json, os, runpy, sys
from pathlib import Path

from secretarybird import check

bundle = os.path.realpath(Path(sys.prefix).parents[1])  # <app>/Contents
results = {}
said = check.log


class Kept:
    \"\"\"check's logger, keeping each step's result.\"\"\"

    def __getattr__(self, level):
        def write(event, **fields):
            if event == "check.result":
                results[fields["name"]] = [fields["passed"], fields["value"]]
            return getattr(said, level)(event, **fields)

        return write


check.log = Kept()
# not run: opening the microphone can show the Microphone dialog; permissions reads its result
check.check_microphone = lambda: check.passed("not run")
check.check_permissions = lambda *, microphone: check.passed("not run")
sys.argv = ["secretarybird", "check", "--config", str(Path(__file__).with_name("settings.toml"))]
try:
    runpy.run_module("secretarybird", run_name="__main__", alter_sys=True)
except SystemExit as stop:
    code = stop.code
files = {n: getattr(m, "__file__", None) for n, m in list(sys.modules.items()) if n != "__main__"}
print($line + json.dumps({
    "code": code,
    "results": results,
    "outside": sorted(f"{n}: {f}" for n, f in files.items() if f and not os.path.realpath(f).startswith(bundle)),
    "path": [p for p in sys.path if p and not os.path.realpath(p).startswith(bundle)],
    "excluded": sorted(n for n in sys.modules if n.split(".")[0] in $excluded),
}))
""")
SMOKE = SMOKE_TEMPLATE.substitute(line=repr(SMOKE_LINE), excluded=repr(EXCLUDED_IMPORTS))
SMOKE_PASSED = ("environment", "model", "transcription", "dictation", "history")
SMOKE_NOT_RUN = ("microphone", "permissions")


def run(*argv: str | Path, check: bool = True, limit: float = RUN_LIMIT_S) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(a) for a in argv], capture_output=True, text=True, check=check, timeout=limit)


def build_dev(out: Path, script: str, *flags: str) -> Generator[Path]:
    """Yield a dev build in `out` whose SBPythonArgs run `script`, which is written beside it. Remove it afterwards."""
    path = out / "stub.py"
    path.write_text(script)
    args = ["--identity", IDENTITY, "--out", out, "--dev", "--dmg-format", DMG_FORMAT]
    args += ["--keychain", KEYCHAIN] if KEYCHAIN else []
    for arg in (*flags, path):
        args += ["--python-arg", arg]
    ran = run("/bin/bash", BUILD, *args, check=False, limit=BUILD_LIMIT_S)
    assert ran.returncode == 0, ran.stderr[-4000:]
    yield out
    run(LSREGISTER, "-u", out / APP, check=False)
    shutil.rmtree(out, ignore_errors=True)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Generator[Path]:
    """Yield one dev build's folder, which holds Secretarybird.app, the DMG, the stub and the log."""
    yield from build_dev(tmp_path_factory.mktemp("release"), STUB, "-P", "-s", "-B")


@pytest.fixture(scope="module")
def hub() -> Path:
    """Return the Hugging Face cache that holds the pinned model, or skip, because the test never downloads it."""
    home = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface")
    cache = Path(os.environ.get("HF_HUB_CACHE") or home / "hub")
    snapshot = cache / f"models--{MODEL_REPO.replace('/', '--')}" / "snapshots" / MODEL_REVISION
    if not snapshot.is_dir():
        pytest.skip(f"{MODEL_REPO} at {MODEL_REVISION[:7]} is not in {cache}: `hf download` it to run the smoke test")
    return cache


@pytest.fixture(scope="module")
def smoke_built(hub: Path, tmp_path_factory: pytest.TempPathFactory) -> Generator[Path]:
    """Yield a dev build whose Python runs `secretarybird check` on a throwaway settings file."""
    del hub  # Requested first, so a missing model skips before the build.
    yield from build_dev(tmp_path_factory.mktemp("smoke"), SMOKE, *SMOKE_ARGS)


@pytest.fixture(scope="module")
def app(built: Path) -> Path:
    return built / APP


def test_signature_is_hardened_and_valid(app: Path) -> None:
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    shown = run("/usr/bin/codesign", "-dv", app).stderr
    assert f"Identifier={DEV_BUNDLE_ID}" in shown
    if IDENTITY == ADHOC:
        assert "Signature=adhoc" in shown
        assert "flags=0x10002(adhoc,runtime)" in shown
    else:
        assert "flags=0x10000(runtime)" in shown
        assert "Timestamp=" in shown
    dylib = run("/usr/bin/codesign", "-dv", app / "Contents/Resources/python/lib/libpython3.12.dylib").stderr
    assert "runtime" in dylib


def test_entitlements_are_audio_and_library_validation_only(app: Path) -> None:
    shown = run("/usr/bin/codesign", "-d", "--entitlements", "-", "--xml", app).stdout
    granted = plistlib.loads(shown.encode())
    assert sorted(granted) == sorted(ENTITLEMENTS)
    assert not set(REFUSED_ENTITLEMENTS) & set(granted)


def test_every_load_path_stays_inside_the_bundle_and_no_image_needs_a_newer_macos(app: Path) -> None:
    min_macos = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())["LSMinimumSystemVersion"]
    audited = run(sys.executable, "-I", BUNDLE_PY, "audit", app, min_macos, check=False)
    assert audited.returncode == 0, audited.stderr
    assert ", 0 load paths outside" in audited.stdout


def test_nothing_in_the_bundle_is_writable_by_group_or_others(app: Path) -> None:
    writable = [p for p in app.rglob("*") if not p.is_symlink() and p.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH)]
    assert writable == []


def test_the_env_is_runtime_only(app: Path) -> None:
    site = app / SITE
    names = {p.name.split("-")[0].lower() for p in site.glob("*.dist-info")}
    assert not names & set(EXCLUDED_DISTS)
    assert not [n for n in EXCLUDED_IMPORTS if (site / n).exists()]
    assert not list((app / "Contents/Resources/python/lib").glob("libreadline*"))
    assert not list(site.glob("*.pth"))
    assert (site / "secretarybird" / "engine.py").is_file()
    assert [p.name for p in (app / "Contents/Resources/python/bin").iterdir()] == ["python3.12"]


def test_info_plist_names_the_floor_and_no_repo(app: Path) -> None:
    keys = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert keys["CFBundleIdentifier"] == DEV_BUNDLE_ID
    assert keys["LSMinimumSystemVersion"] == MIN_MACOS
    assert keys["LSUIElement"] is True
    assert keys["SBNoAlert"] is True
    assert "SBRepoPath" not in keys
    assert keys["SBSourceCommit"]
    assert keys["CFBundleVersion"] == keys["CFBundleShortVersionString"]  # Updaters need a number, not a hash.
    assert keys["SBPythonArgs"][-1] == str(app.parent / "stub.py")


def test_opens_and_imports_without_librosa_or_anything_outside(app: Path) -> None:
    log = app.parent / LOG
    log.unlink(missing_ok=True)
    run("/usr/bin/open", "-g", "-j", "-W", app)
    lines = log.read_text().splitlines()
    assert STUB_LINE in lines, lines[-20:]
    seen = json.loads(lines[lines.index(STUB_LINE) + 1])
    inside = str(app.resolve())
    assert seen["prefix"].startswith(inside)
    assert [p for p in seen["path"] if not p.startswith(inside)] == []
    assert [i for i in seen["images"] if not i.startswith((inside, *SYSTEM_PREFIXES))] == []
    assert seen["modules"] == []
    assert seen["installed"] == []
    assert seen["parakeet"] is True
    assert seen["metal"] is True
    assert seen["gpu"].startswith("Device(gpu")
    assert seen["flac_bytes"] > 0
    assert seen["dont_write_bytecode"] is True
    assert seen["cffi_callback"] is True
    assert seen["pyobjc_block"] is True
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)  # Nothing was written into the sealed bundle.


def test_acknowledgements_credit_the_model_and_the_lgpl_libraries(app: Path) -> None:
    page = (app / "Contents/Resources/Credits.html").read_text()
    assert "CC BY 4.0" in page
    assert "<td>mlx</td>" in page
    text = (app / "Contents/Resources/Acknowledgements.md").read_text()
    for needed in (
        "Parakeet TDT 0.6B v2",
        "NVIDIA",
        "mlx-community",
        "CC BY 4.0",
        MODEL_REVISION,
        "libsndfile",
        "libsoxr",
        "LGPL",
        "PyObjC",
        "MLX",
        "| numpy |",
        "SQLCipher",
        "OpenSSL",
    ):
        assert needed in text, needed
    assert "$" not in text.split("## Python packages")[0]  # Every placeholder was filled.
    assert "## Missing licence files\n\nNone." in text
    assert (app / "Contents/Resources/Licenses/conda/python").is_dir()
    assert (app / "Contents/Resources/Licenses/sqlcipher3/OpenSSL.txt").is_file()
    assert (app / SITE / "secretarybird" / "assets" / "model.toml").is_file()  # It is sealed with the code.


def test_dmg_holds_the_app_beside_applications(built: Path, tmp_path: Path) -> None:
    dmg = next(built.glob("Secretarybird-*.dmg"))
    run("/usr/bin/codesign", "--verify", dmg)
    mount = tmp_path / "volume"
    mount.mkdir()
    run("/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mount, dmg)
    try:
        assert sorted(p.name for p in mount.iterdir() if not p.name.startswith(".")) == ["Applications", READ_ME, APP]
        assert "never your dictated words" in (mount / READ_ME).read_text()
        assert (mount / "Applications").readlink() == Path("/Applications")
        run("/usr/bin/codesign", "--verify", "--deep", "--strict", mount / APP)
    finally:
        run("/usr/bin/hdiutil", "detach", mount, check=False)


def test_smoke_check_runs_inside_the_sealed_bundle(smoke_built: Path, hub: Path, tmp_path: Path) -> None:
    """Run `secretarybird check` through the launcher.

    The check covers the model, a dictation on stand-ins and an encrypted history. HOME is a throwaway folder, so
    the data folder, settings and state are never the owner's. The check makes its own key and never reads the
    Keychain. The microphone and permissions steps are not run (see SMOKE).
    """
    app = smoke_built / APP
    home = tmp_path / "home"
    (home / "tmp").mkdir(parents=True)
    cache = home / ".cache" / "huggingface"
    cache.mkdir(parents=True)
    (cache / "hub").symlink_to(hub)  # Use the default cache, because the launcher drops every HF_ setting.
    (smoke_built / "settings.toml").write_text("")  # Use the defaults.
    log = smoke_built / LOG
    log.unlink(missing_ok=True)
    env = {
        "HOME": str(home),
        "TMPDIR": str(home / "tmp"),
        "PATH": "/usr/bin:/bin",
        "HF_HUB_CACHE": str(tmp_path / "planted"),  # A model swap, which the launcher must drop.
        "PYTHONPATH": sysconfig.get_paths()["purelib"],  # The dev env's packages, which the launcher must drop.
        "PYTHONHOME": sys.prefix,
    }
    executable = app / "Contents" / "MacOS" / "Secretarybird"
    ran = subprocess.run([executable], env=env, capture_output=True, text=True, check=False, timeout=RUN_LIMIT_S)
    lines = log.read_text().splitlines()
    smoke = [line.removeprefix(SMOKE_LINE) for line in lines if line.startswith(SMOKE_LINE)]
    assert ran.returncode == 0, lines[-40:]
    assert smoke, lines[-40:]
    seen = json.loads(smoke[-1])
    results = {name: tuple(result) for name, result in seen["results"].items()}
    assert sorted(results) == sorted((*SMOKE_PASSED, *SMOKE_NOT_RUN))
    assert {name: value for name, (ok, value) in results.items() if not ok} == {}
    assert results["environment"][1].endswith("a release bundle, not a checkout: skipped")
    assert seen["code"] == 0
    assert seen["outside"] == []
    assert seen["path"] == []
    assert seen["excluded"] == []
    made = {home / "tmp", home / ".cache", cache, cache / "hub"}
    assert set(home.rglob("*")) == made  # No data folder, settings or state was written, not even a throwaway one.
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)  # Nothing was written into the sealed bundle.
