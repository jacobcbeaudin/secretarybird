"""Requests to paste or copy a past dictation, the recovery key or a text, which the loop runs between dictations."""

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
    COPY_TEXT = "copy_text"  # A window's ordinary Copy command.


class Via(StrEnum):
    """Name where a request came from. The age limit applies only to HOTKEY requests."""

    HOTKEY = "hotkey"
    MENU = "menu"


@dataclass(frozen=True)
class Request:
    kind: RequestKind
    target: App | None  # The frontmost app when the request was made, read on the main thread.
    t: float  # Seconds on the loop's monotonic clock.
    via: Via
    dictation_id: str | None = None  # None means the last dictation.
    secret: str = field(default="", repr=False)  # The text to copy, for COPY_SECRET and COPY_TEXT.
    done: Callable[[bool], None] = lambda _copied: None  # For COPY_SECRET, called with whether the text was copied.
