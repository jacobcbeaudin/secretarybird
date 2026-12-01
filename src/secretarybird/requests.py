"""A request to paste or copy a past dictation, the recovery key or a text; the loop runs it between dictations."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from secretarybird.paste import App


class RequestKind(StrEnum):
    PASTE = "paste"
    COPY = "copy"
    COPY_SECRET = "copy_secret"  # noqa: S105
    COPY_TEXT = "copy_text"  # a window's ordinary Copy


class Via(StrEnum):
    """Where a request came from; the age limit applies to HOTKEY only."""

    HOTKEY = "hotkey"
    MENU = "menu"


@dataclass(frozen=True)
class Request:
    kind: RequestKind
    target: App | None  # frontmost app when asked, read on the main thread
    t: float  # seconds, the loop's monotonic clock
    via: Via
    dictation_id: str | None = None  # None for the last dictation
    secret: str = field(default="", repr=False)  # the text to copy, for COPY_SECRET and COPY_TEXT
    done: Callable[[bool], None] = lambda _copied: None  # COPY_SECRET: whether it was copied
