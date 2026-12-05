"""Provide shared test helpers: the home-folder file guard, stand-ins, the screen-test mark and source scans."""

from __future__ import annotations

import ast
import json
import os
import re
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import structlog
from structlog.testing import LogCapture

import secretarybird
from secretarybird import store
from secretarybird.dbkey import Item, Key, KeychainError
from secretarybird.dictation import clock_ns
from secretarybird.store import Saver

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

PACKAGE = Path(secretarybird.__file__).parent
REPO = PACKAGE.parent.parent
HOME = os.path.realpath(Path.home())
GUARDED_EVENTS = frozenset(
    {"open", "os.listdir", "os.scandir", "os.mkdir", "os.rename", "os.replace", "os.remove", "os.rmdir", "os.chmod"}
)  # Audit events whose first argument is a path.
BY_NAME = re.compile(r"secretarybird(\.\w+)+")  # Matches a module named in full, as when it is imported by name.

RENDERS = "UI_RENDERS"  # Set this to a folder to keep the page tests' renders as PNGs.
APPEARANCES = {"light": "NSAppearanceNameAqua", "dark": "NSAppearanceNameDarkAqua"}

screen = pytest.mark.skipif(
    os.environ.get("SECRETARYBIRD_SCREEN_TESTS") != "1", reason="shows a window: set SECRETARYBIRD_SCREEN_TESTS=1"
)


def keep_render(view: Any, name: str) -> list[Path]:
    """Keep `view` drawn offscreen in light and dark as <name>-<mode>.png, when UI_RENDERS is set."""
    folder = os.environ.get(RENDERS)
    if folder is None:
        return []
    appkit: Any = __import__("AppKit")
    kept = []
    for mode, appearance in APPEARANCES.items():
        named = appkit.NSAppearance.appearanceNamed_(getattr(appkit, appearance))
        view.setAppearance_(named)
        view.layoutSubtreeIfNeeded()
        rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
        view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
        rep = _on_window_colour(appkit, rep, named)
        path = Path(folder) / f"{name}-{mode}.png"
        png = rep.representationUsingType_properties_(appkit.NSBitmapImageFileTypePNG, {})
        png.writeToFile_atomically_(str(path), True)
        kept.append(path)
    view.setAppearance_(None)
    return kept


def views_under(view: Any) -> list[Any]:  # `view` is an NSView.
    found = [view]
    for sub in view.subviews():
        found.extend(views_under(sub))
    return found


# `rep` is an NSBitmapImageRep and `appearance` is an NSAppearance.
def _on_window_colour(appkit: Any, rep: Any, appearance: Any) -> Any:
    """Return the render drawn over the window's background colour."""
    size = rep.size()
    alpha, planar = True, False
    out = appkit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(  # noqa: E501
        None, rep.pixelsWide(), rep.pixelsHigh(), 8, 4, alpha, planar, appkit.NSDeviceRGBColorSpace, 0, 0
    )
    out.setSize_(size)
    context = appkit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(out)

    def draw() -> None:
        appkit.NSGraphicsContext.saveGraphicsState()
        appkit.NSGraphicsContext.setCurrentContext_(context)
        srgb = appkit.NSColorSpace.sRGBColorSpace()
        appkit.NSColor.windowBackgroundColor().colorUsingColorSpace_(srgb).setFill()
        appkit.NSBezierPath.fillRect_(((0, 0), size))
        over = appkit.NSCompositingOperationSourceOver  # drawInRect_ alone copies the pixels and wipes out the fill.
        whole = ((0, 0), size)
        rep.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(whole, ((0, 0), (0, 0)), over, 1.0, True, None)
        appkit.NSGraphicsContext.restoreGraphicsState()

    appearance.performAsCurrentDrawingAppearance_(draw)
    return out


@dataclass
class _Guard:
    allowed: tuple[str, ...] = ()
    active: bool = False
    seen: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


_GUARD = _Guard()
_installed = [False]


def _outside(path: object) -> str | None:
    """Return the path when it is in the home folder but outside the allowed roots, else None."""
    if not isinstance(path, str | bytes | os.PathLike):
        return None  # This is a file descriptor, whose path was checked when it was opened.
    try:
        # Path.resolve would make a system call, which an audit hook must not do.
        name = os.path.abspath(os.fsdecode(path))  # noqa: PTH100
    except (TypeError, ValueError):
        return None
    if name != HOME and not name.startswith(HOME + os.sep):
        return None
    if any(name == root or name.startswith(root + os.sep) for root in _GUARD.allowed):
        return None
    return name


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if not _GUARD.active or event not in GUARDED_EVENTS or not args:
        return
    paths = args[:2] if event in {"os.rename", "os.replace"} else args[:1]
    for path in paths:
        if (name := _outside(path)) is not None:
            with _GUARD.lock:
                _GUARD.seen.append(f"{event} {name}")
            raise PermissionError(f"a UI test touched {name}, outside the temporary folder")


def allowed_roots(*extra: Path) -> tuple[str, ...]:
    roots = {REPO, Path(sys.prefix), Path(tempfile.gettempdir()), *extra}
    return tuple(os.path.realpath(root) for root in roots)


@pytest.fixture(autouse=True)
def only_tmp_files(tmp_path: Path) -> Generator[None]:
    """Refuse and record every touch of the home folder outside the repo, the env and the temporary folder."""
    if not _installed[0]:
        sys.addaudithook(_hook)  # A hook cannot be removed, so it is switched off between tests.
        _installed[0] = True
    _GUARD.allowed, _GUARD.seen, _GUARD.active = allowed_roots(tmp_path), [], True
    try:
        yield
    finally:
        _GUARD.active = False
    assert not _GUARD.seen, f"touched outside the temporary folder: {_GUARD.seen}"


class Logged:
    """Collect the (level, event, fields) lines logged from here to the end of the test.

    A second `Logged` shares the same lines.
    """

    def __init__(self) -> None:
        processors = structlog.get_config()["processors"]
        if len(processors) == 1 and isinstance(processors[0], LogCapture):
            self._capture = processors[0]
        else:
            self._capture = LogCapture()
            structlog.configure(processors=[self._capture])

    @property
    def lines(self) -> list[tuple[str, str, dict[str, Any]]]:
        return [
            (str(e["log_level"]), str(e["event"]), {k: v for k, v in e.items() if k not in {"log_level", "event"}})
            for e in self._capture.entries
        ]

    def events(self) -> list[str]:
        return [event for _, event, _ in self.lines]


class Clock:
    """Stand in for a clock in seconds that the test moves by hand.

    It counts milliseconds, so times in whole milliseconds stay exact.
    """

    def __init__(self, start_s: float = 0.0) -> None:
        self.now_ms = start_s * 1000

    def __call__(self) -> float:
        return self.now_ms / 1000

    @property
    def now(self) -> float:
        return self.now_ms / 1000

    @now.setter
    def now(self, seconds: float) -> None:
        self.now_ms = seconds * 1000

    def ms(self, ms: float) -> None:
        self.now_ms += ms


def at_once(work: Callable[[], object]) -> None:
    """Stand in for `on_main` or a thread starter by running the work now."""
    work()


def spin(seconds: float) -> None:
    """Run the main run loop in its default mode for `seconds`."""
    appkit: Any = __import__("AppKit")
    appkit.NSRunLoop.currentRunLoop().runUntilDate_(appkit.NSDate.dateWithTimeIntervalSinceNow_(seconds))


def wait_until[T](
    condition: Callable[[], T], limit_s: float, step_s: float = 0.02, run: Callable[[float], None] = spin
) -> T:
    """Run the main loop until `condition()` is true or `limit_s` passes, and return its last value."""
    deadline = time.monotonic() + limit_s
    while not (value := condition()) and time.monotonic() < deadline:
        run(step_s)
    return value


def from_worker(work: Callable[[], object]) -> None:
    """Run `work` on a thread of its own and wait for it."""
    thread = threading.Thread(target=work)
    thread.start()
    thread.join()


def module_name(path: Path) -> str:
    """Return a file's dotted module name in the package. For example, `ui/history.py` is `ui.history`."""
    parts = path.relative_to(PACKAGE).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" and len(parts) > 1 else parts)


def sources() -> dict[str, str]:
    """Return every module's source in the package, keyed by dotted name."""
    return {module_name(path): path.read_text() for path in sorted(PACKAGE.rglob("*.py"))}


def existing(names: set[str] | tuple[str, ...]) -> set[str]:
    """Return the names after checking that each is a module of the package, so a moved file fails a rule."""
    missing = set(names) - set(sources())
    assert not missing, f"not a module of the package: {sorted(missing)}"
    return set(names)


def imported(source: str) -> set[str]:
    """Return the package modules a source imports anywhere in the file, by dotted name."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "secretarybird":
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("secretarybird."):
            module = str(node.module).removeprefix("secretarybird.")
            found.add(module)
            found |= {f"{module}.{alias.name}" for alias in node.names} & set(sources())
        elif isinstance(node, ast.Import):
            found |= {a.name.removeprefix("secretarybird.") for a in node.names if a.name.startswith("secretarybird.")}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and BY_NAME.fullmatch(node.value):
            found.add(node.value.removeprefix("secretarybird."))  # The module is imported by its name as a string.
    return found


def imported_names(source: str) -> set[str]:
    """Return every top-level module a source imports anywhere in the file."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {a.name.partition(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module is not None and not node.level:
            found.add(node.module.partition(".")[0])
    return found


def calls_named(source: str, names: set[str]) -> list[str]:
    """Find every call to an attribute in `names`, and every `exc_info=` keyword."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and node.func.attr in names:
            found.append(ast.unparse(node.func))
        found.extend(f"{k.arg}=" for k in node.keywords if k.arg == "exc_info")
    return found


@dataclass
class QueueWriter:
    """Hold a writer's jobs until `run` runs them in order on the calling thread."""

    jobs: list[tuple[Callable[[], object], Callable[[object], None]]] = field(default_factory=list)
    answer: object | None = None  # When set, the next job returns this instead of running.

    def submit(self, job: Callable[[], object], done: Callable[[object], None]) -> None:
        answer, self.answer = self.answer, None
        self.jobs.append((job if answer is None else lambda: answer, done))

    def run(self) -> None:
        while self.jobs:
            job, done = self.jobs.pop(0)
            try:
                result = job()
            except Exception as error:  # The real writer does the same.
                result = error
            done(result)


class FakeKeychain:
    """Fake the four `macos/keychain` calls on a dict, or on a JSON file that survives a killed child process."""

    def __init__(self, path: Path | None = None, items: dict[str, str] | None = None) -> None:
        self.path = path
        self.fail: dict[tuple[str, str], int] = {}  # Maps (call, account) to the status that call raises.
        self.calls: list[tuple[str, str]] = []
        self.writes = 0  # The number of writes that changed something.
        if items is not None or path is None or not path.exists():
            self._save({name: [value, FIRST_MDAT] for name, value in (items or {}).items()})

    def _load(self) -> dict[str, list[Any]]:
        if self.path is None:
            return self._items
        return json.loads(self.path.read_text())

    def _save(self, items: dict[str, list[Any]]) -> None:
        if self.path is None:
            self._items = items
            return
        partial = self.path.with_name(self.path.name + ".partial")
        partial.write_text(json.dumps(items))
        partial.replace(self.path)

    def _call(self, call: str, account: str) -> dict[str, list[Any]]:
        self.calls.append((call, account))
        if (status := self.fail.get((call, account))) is not None:
            raise KeychainError(status)
        return self._load()

    def value(self, account: str) -> str | None:
        """Return the item's value without counting it as a call."""
        found = self._load().get(account)
        return None if found is None else str(found[0])

    def read(self, account: str) -> Item | None:
        found = self._call("read", account).get(account)
        if found is None:
            return None
        return Item(found[0], datetime.fromtimestamp(found[1], tz=UTC))

    def add(self, account: str, value: str) -> None:
        items = self._call("add", account)
        if account in items:
            raise KeychainError(DUPLICATE_ITEM)
        items[account] = [value, self._next(items)]
        self._save(items)
        self.writes += 1

    def update(self, account: str, value: str) -> None:
        items = self._call("update", account)
        if account not in items:
            raise KeychainError(ITEM_NOT_FOUND)
        items[account] = [value, self._next(items)]
        self._save(items)
        self.writes += 1

    def delete(self, account: str) -> None:
        items = self._call("delete", account)
        if items.pop(account, None) is not None:
            self._save(items)
            self.writes += 1

    @staticmethod
    def _next(items: dict[str, list[Any]]) -> int:  # Each write moves mdat on by one second.
        return max((int(when) for _value, when in items.values()), default=FIRST_MDAT) + 1


DUPLICATE_ITEM = -25299
ITEM_NOT_FOUND = -25300
FIRST_MDAT = 1_800_000_000


TEST_KEY = Key(bytes(range(32)))  # The key for every test history, never the Keychain's key.


def history_in(folder: Path) -> Saver:
    """Return a writer for the history in `folder` under TEST_KEY, creating the history if it is missing."""
    if not store.db_path(folder).exists():
        store.create(folder, TEST_KEY)
    return Saver(folder, TEST_KEY)


def records_in(folder: Path, *, text: bool = True) -> list[dict[str, object]]:
    """Return the records in `folder`'s history, oldest first."""
    if not store.db_path(folder).exists():
        return []
    db = store.connect(folder, TEST_KEY, write=False)
    try:
        return [dict(found) for found in store.records(db, text=text)]
    finally:
        db.close()


def audio_in(folder: Path, dictation_id: str) -> bytes | None:
    db = store.connect(folder, TEST_KEY, write=False)
    try:
        return store.audio(db, dictation_id)
    finally:
        db.close()


@dataclass
class TimedModel:
    """Fake a model whose warm-up and call take a set amount of real time.

    Real time is used because the warm-up thread does not run on the `FakeClock`.
    """

    text: str = "Hello there."
    warm_s: float = 0.0
    call_s: float = 0.0
    warm_error: Exception | None = None
    events: list[tuple[str, int]] = field(default_factory=list)  # Pairs such as ("call start", ns).
    overlapped: bool = False
    _running: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _run(self, name: str, seconds: float) -> None:
        with self._lock:
            self._running += 1
            self.overlapped = self.overlapped or self._running > 1
        self.events.append((f"{name} start", clock_ns()))
        time.sleep(seconds)
        self.events.append((f"{name} end", clock_ns()))
        with self._lock:
            self._running -= 1

    def warm(self) -> None:
        self._run("warm-up", self.warm_s)
        if self.warm_error is not None:
            raise self.warm_error

    def transcribe(self, _samples: object) -> str:
        self._run("call", self.call_s)
        return self.text

    def at(self, name: str) -> int:
        """Return when the first event called `name` happened."""
        return next(t for event, t in self.events if event == name)
