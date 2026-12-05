"""Keep what the app remembers between runs in state.json, which never holds a setting the user edits."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from secretarybird import tomlfile

if TYPE_CHECKING:
    from collections.abc import Callable

DEFAULT_FILE = Path("~/Library/Application Support/Secretarybird/state.json").expanduser()
INDENT = 2
_CHANGING = threading.Lock()  # Allows one read-change-write at a time.


@dataclass(frozen=True)
class Onboarding:
    done: bool = False
    skipped: tuple[str, ...] = ()
    seen_on: tuple[str, ...] = ()  # Grants that were seen turned on in some run.


@dataclass(frozen=True)
class State:
    onboarding: Onboarding = Onboarding()
    paused: bool = False
    return_page: str = ""
    confirmed_fingerprint: str = ""  # Holds dbkey.fingerprint, never the key.
    microphone_name: str = ""  # Name of the chosen input, shown while it is not connected.


def _typed(value: object, default: object) -> object:
    if isinstance(default, tuple):
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            return tuple(value)
    elif type(value) is type(default):
        return value
    return default


def parse(text: str) -> State:
    """Parse the state from this text without raising.

    A value of the wrong type or an unknown key falls back to the default.
    """
    try:
        raw = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError:
        return State()
    if not isinstance(raw, dict):
        return State()
    defaults = State()
    values: dict[str, Any] = {}
    for key, value in raw.items():
        if key == "onboarding":
            values[key] = _onboarding(value)
        elif key in {f.name for f in fields(State)}:
            values[key] = _typed(value, getattr(defaults, key))
    return replace(defaults, **values)


def _onboarding(value: object) -> Onboarding:
    if not isinstance(value, dict):
        return Onboarding()
    defaults = Onboarding()
    names = {f.name for f in fields(Onboarding)}
    return replace(defaults, **{k: _typed(v, getattr(defaults, k)) for k, v in value.items() if k in names})


def dumps(state: State) -> str:
    return json.dumps(asdict(state), indent=INDENT, ensure_ascii=True) + "\n"


def load(path: Path) -> State:
    """Load the file's state, or the default if the file is missing or unreadable."""
    try:
        return parse(tomlfile.read(path).text)
    except tomlfile.TomlFileError:
        return State()


def write(path: Path, state: State) -> None:
    """Replace the file atomically. Call it through `update` or `change`."""
    tomlfile.atomic_write(tomlfile.resolve(path), dumps(state).encode(tomlfile.ENCODING))


def update(path: Path, how: Callable[[State], State]) -> None:
    """Read the state, change it with `how` and write it back, one change at a time, from any thread."""
    with _CHANGING:
        write(path, how(load(path)))


def change(path: Path, **values: object) -> None:
    update(path, lambda now: replace(now, **values))
