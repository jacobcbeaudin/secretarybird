"""Run `secretarybird check`, a self-check of this Mac.

The check never posts a key and never touches the clipboard, the Keychain or the user's data.
"""

from __future__ import annotations

import importlib.metadata
import os
import platform
import re
import string
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import soundfile as sf

from secretarybird import ASSETS, REPOSITORY, dbkey, engine, store
from secretarybird.dictation import clock_ns
from secretarybird.indicator import NullIndicator
from secretarybird.logs import log
from secretarybird.macos import grants, runloop
from secretarybird.microphone import FIRST_FRAME_LIMIT_S, NS_PER_S, Microphone, MicrophoneError, levels
from secretarybird.standins import dictate_clip

if TYPE_CHECKING:
    from collections.abc import Callable

    from secretarybird.settings import Settings

# LibriSpeech test-clean 1089-134686-0014 (Panayotov, Chen, Povey, Khudanpur; openslr.org/12, CC BY 4.0)
CLIP = ASSETS / "librispeech-1089-134686-0014.flac"
CLIP_REFERENCE = "he tried to think how it could be"
PIXI_LOCK = REPOSITORY / "pixi.lock"
MIC_LISTEN_S = 0.5
# The microphone is reported this way because its name is never logged.
DEFAULT_INPUT = "the default input"
# This project writes the messages of these errors, and they say what to do next without naming a device.
OWN_ERRORS = (engine.ModelError, MicrophoneError)
PRIVACY = "System Settings > Privacy & Security"


def words(text: str) -> str:
    return " ".join(text.lower().translate(str.maketrans("", "", string.punctuation)).split())


def locked_versions(text: str, environment: str) -> tuple[str | None, dict[str, str], dict[str, set[str]]]:
    """Return the Python version, package versions and wheel platform tags that pixi.lock gives one environment."""
    urls: set[str] = set()
    versions: dict[str, str] = {}
    platforms: dict[str, set[str]] = {}
    section = env = url = name = ""
    for line in text.splitlines():
        if line and not line.startswith((" ", "-")):
            section = line.rstrip(":")
        elif section == "environments" and re.fullmatch(r"  \S+:", line):
            env = line.strip().rstrip(":")
        elif section == "environments" and env == environment and (found := re.match(r"\s+- \w+: (.+)", line)):
            urls.add(found.group(1))
        elif section == "packages" and (found := re.match(r"- (?:pypi|conda): (.+)", line)):
            url, name = found.group(1), ""
        elif section == "packages" and (found := re.match(r"  name: (.+)", line)):
            name = found.group(1).strip()
        elif section == "packages" and name and url in urls and (found := re.match(r"  version: (.+)", line)):
            versions[name] = found.group(1).strip().strip("'\"")
            if url.endswith(".whl"):
                platforms[name] = set(url.removesuffix(".whl").rsplit("-", 1)[-1].split(".")) - {"any"}
    python = next((str(m.group(1)) for u in sorted(urls) if (m := re.search(r"/python-(\d+\.\d+\.\d+)-", u))), None)
    return python, versions, platforms


def stale_wheels(locked: dict[str, set[str]]) -> list[str]:
    """Return the installed wheels built for a different platform than the locked one, whatever their version.

    `pixi install --locked` keeps an installed wheel whose version matches, so a lock that moves MLX from
    its macOS 26 wheel to its macOS 14 wheel leaves the 26 wheel in place.
    """
    stale = []
    for name, platforms in locked.items():
        if not platforms:
            continue
        try:
            wheel = importlib.metadata.distribution(name).read_text("WHEEL") or ""
        except importlib.metadata.PackageNotFoundError:
            continue
        installed = {t.rsplit("-", 1)[-1] for t in re.findall(r"^Tag: (\S+)", wheel, re.MULTILINE)} - {"any"}
        if installed != platforms:
            stale.append(f"{name} wheel {'.'.join(sorted(installed))} (locked {'.'.join(sorted(platforms))})")
    return stale


@dataclass(frozen=True)
class Result:
    passed: bool
    value: str


def passed(value: str) -> Result:
    return Result(passed=True, value=value)


def failed(value: str) -> Result:
    return Result(passed=False, value=value)


def libraries() -> list[str]:
    listed = [re.split(r"[^\w.-]", r)[0] for r in importlib.metadata.requires("secretarybird") or []]
    return list(dict.fromkeys(["mlx", "mlx-metal", *listed]))


def check_environment() -> Result:
    if (app := runloop.own_app_path()) is not None:  # A release bundle ships its packages but not pixi.lock.
        return passed(f"{app.name}: a release bundle, not a checkout: skipped")
    if not PIXI_LOCK.is_file():
        return failed("no pixi.lock beside the code (not a checkout)")
    python, versions, platforms = locked_versions(
        PIXI_LOCK.read_text(), os.environ.get("PIXI_ENVIRONMENT_NAME") or "default"
    )
    names = libraries()
    wrong = [f"Python {platform.python_version()} (locked {python})"] if python != platform.python_version() else []
    for name in names:
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            installed = "missing"
        if installed != versions.get(name):
            wrong.append(f"{name} {installed} (locked {versions.get(name, 'not in the lock')})")
    if stale := stale_wheels(platforms):
        return failed(", ".join(wrong + stale) + " -> run `pixi reinstall --locked` in the repository")
    if wrong:
        return failed(", ".join(wrong) + " -> run `pixi install --locked` in the repository")
    shown = ", ".join(f"{n} {versions[n]}" for n in names[:2])
    return passed(f"Python {python}, {shown} and {len(names) - 2} more, as locked")


def check_store() -> Result:
    """Write and read back an encrypted history in a temporary folder, never with the Keychain's key."""
    with tempfile.TemporaryDirectory(prefix="secretarybird-check-") as folder:
        place, key = Path(folder), dbkey.Key.new()
        store.create(place, key)
        db = store.connect(place, key, write=True)
        try:
            store.add_dictation(db, {"id": "check", "text": CLIP_REFERENCE}, CLIP.read_bytes())
            same = store.audio(db, "check") == CLIP.read_bytes() and store.records(db, text=True)[0]["text"]
            (version,) = db.execute("PRAGMA cipher_version").fetchone()
        finally:
            db.close()
        if dbkey.opens(place, dbkey.Key.new()) is None:
            return failed("a history opened with the wrong key")
    if same != CLIP_REFERENCE:
        return failed("a row did not read back as written")
    return passed(f"SQLCipher {version}: an encrypted history is written and read back; a wrong key does not open it")


def check_microphone() -> Result:
    """Open the default input, listen briefly and close it. The audio is discarded."""
    recording = Microphone(clock_ns).open(NullIndicator())
    try:
        deadline = clock_ns() + round(FIRST_FRAME_LIMIT_S * NS_PER_S)
        while recording.first_frame_ns is None and clock_ns() < deadline:
            time.sleep(0.01)
        if recording.first_frame_ns is not None:
            time.sleep(MIC_LISTEN_S)
    finally:
        closing = clock_ns()
        recording.close()
        closed_ms = (clock_ns() - closing) / 1e6
    if recording.first_frame_ns is None:
        return failed(f"{DEFAULT_INPUT}: no audio within {FIRST_FRAME_LIMIT_S:g} s")
    level = levels(recording.samples())
    first = (recording.first_frame_ns - recording.opened_ns) / 1e6
    heard = f"{DEFAULT_INPUT} at {recording.rate} Hz: first audio after {first:.0f} ms"
    if not level.peak:
        return failed(f"{heard}, but every sample is zero (Microphone access is probably not granted)")
    kept = f"{len(recording.blocks)} blocks, level {level.rms_dbfs} dBFS"
    return passed(f"{heard}, {kept}; closed in {closed_ms:.0f} ms")


def check_permissions(*, microphone: bool) -> Result:
    app = grants.responsible_app()
    granted = {
        "Microphone": microphone,
        "Input Monitoring": grants.input_monitoring_granted(),
        "Accessibility": grants.accessibility_granted(),
    }
    said = ", ".join(f"{name} {'granted' if ok else 'MISSING'}" for name, ok in granted.items())
    fixes = [f"{PRIVACY} > {name}: turn on {app}" for name, ok in granted.items() if not ok]
    if fixes:
        return failed(f"{said} (macOS asks about {app}) -> {'; '.join(fixes)}; then quit and reopen {app}")
    return passed(f"{said} (macOS asks about {app})")


def run_check(settings: Settings) -> int:
    started = clock_ns()
    results: list[Result] = []

    def attempt(name: str, step: Callable[[], Result]) -> Result:
        try:
            result = step()
        except Exception as error:
            # Any other error's message is left out because it could name the microphone or quote text.
            said = f": {error}" if isinstance(error, OWN_ERRORS) else ""
            result = failed(f"{type(error).__name__}{said}")
        results.append(result)
        (log.info if result.passed else log.error)("check.result", name=name, passed=result.passed, value=result.value)
        return result

    loaded: list[engine.Engine] = []
    samples, _ = sf.read(CLIP, dtype="float32")

    def load() -> Result:
        load_started = clock_ns()
        loaded.append(engine.LocalEngine.load(settings.precision))
        return passed(f"{engine.REPO} at {settings.precision}, offline, {(clock_ns() - load_started) / 1e9:.1f} s")

    def transcription() -> Result:
        text = loaded[0].transcribe(samples)
        return (passed if words(text) == CLIP_REFERENCE else failed)(repr(text))

    def pipeline() -> Result:
        entry = dictate_clip(samples, loaded[0].transcribe, loaded[0].warm, settings)
        stages = ", ".join(f"{k} {v:.0f} ms" for k, v in entry.timings_ms.items())
        good = entry.outcome == "pasted" and words(entry.text) == CLIP_REFERENCE
        said = f"{entry.outcome}: {entry.reason}" if entry.reason else entry.outcome
        return (passed if good else failed)(f"{said} ({stages})")

    attempt("environment", check_environment)
    attempt("model", load)
    attempt("transcription", transcription)
    attempt("dictation", pipeline)
    attempt("history", check_store)
    heard = attempt("microphone", check_microphone)
    attempt("permissions", lambda: check_permissions(microphone=heard.passed))
    failures = sum(not r.passed for r in results)
    log.info("check.total", seconds=round((clock_ns() - started) / 1e9, 1))
    (log.error if failures else log.info)("check.verdict", failures=failures)
    return 0 if not failures else 1
