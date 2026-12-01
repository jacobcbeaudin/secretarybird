"""What the app remembers between runs, in state.json; never a setting the user edits."""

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
_CHANGING = threading.Lock()  # one read-change-write at a time


@dataclass(frozen=True)
class Onboarding:
    done: bool = False
    skipped: tuple[str, ...] = ()
    seen_on: tuple[str, ...] = ()  # grants seen on in some run


@dataclass(frozen=True)
class State:
    onboarding: Onboarding = Onboarding()
    paused: bool = False
    return_page: str = ""
    confirmed_fingerprint: str = ""  # dbkey.fingerprint, never the key
    rotate_key: bool = False  # the next start rotates
    microphone_name: str = ""  # the chosen input's, shown while it is not connected


def _typed(value: object, default: object) -> object:
    if isinstance(default, tuple):
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            return tuple(value)
    elif type(value) is type(default):
        return value
    return default


def parse(text: str) -> State:
    """The state in this text; a wrong type or an unknown key falls back to the default. Never raises."""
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
    """The file's state; the default when it is missing or unreadable."""
    try:
        return parse(tomlfile.read(path).text)
    except tomlfile.TomlFileError:
        return State()


def write(path: Path, state: State) -> None:
    """Replace the file atomically; call through `update` or `change`."""
    tomlfile.atomic_write(tomlfile.resolve(path), dumps(state).encode(tomlfile.ENCODING))


def update(path: Path, how: Callable[[State], State]) -> None:
    """Read, change with `how`, and write back, one change at a time. Any thread."""
    with _CHANGING:
        write(path, how(load(path)))


def change(path: Path, **values: object) -> None:
    update(path, lambda now: replace(now, **values))
