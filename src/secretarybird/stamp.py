"""Describe the run that made each record, with its mode, code version, model and precision."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from secretarybird import REPOSITORY

if TYPE_CHECKING:
    from collections.abc import Callable

# Not /usr/bin/git, because its shim can show an install dialog.
GIT_PATH = Path("/var/db/xcode_select_link/usr/bin/git")
GIT_TIMEOUT_S = 2.0  # A git call takes about 10 ms.


class Mode(StrEnum):
    """Which process runs the loop. The data folder's lock also holds this value."""

    TERMINAL = "terminal"
    APP = "app"


@dataclass(frozen=True)
class Version:
    commit: str | None = None
    dirty: bool | None = None  # Terminal mode only.
    app: str | None = None  # CFBundleShortVersionString, in app mode only.


@dataclass(frozen=True)
class ModelStamp:
    repo: str
    revision: str | None = None


@dataclass(frozen=True)
class Stamp:
    """The run fields that every record carries, read once at start-up."""

    mode: Mode
    version: Version
    model: ModelStamp
    precision: str


def git(*args: str, run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> str | None:
    """Return what `git -C REPOSITORY <args>` prints, or None. A short timeout keeps it from slowing the start."""
    if not GIT_PATH.exists():
        return None
    try:
        done = run(
            [str(GIT_PATH), "-C", str(REPOSITORY), *args],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def read_version(
    mode: Mode,
    app: str | None,
    *,
    bundled: str | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Version:
    """Read the code version for `mode`.

    In app mode, `bundled` is a release bundle's commit. When it is given, git is never asked, whatever repository
    holds the bundle.
    """
    if bundled is not None and mode is Mode.APP:
        return Version(bundled, None, app)
    found = git("rev-parse", "HEAD", run=run)
    commit = found.strip() or None if found is not None else None
    dirty = None
    if mode is Mode.TERMINAL and commit is not None:
        status = git("status", "--porcelain", "--untracked-files=no", run=run)
        dirty = None if status is None else bool(status.strip())
    return Version(commit, dirty, app if mode is Mode.APP else None)
