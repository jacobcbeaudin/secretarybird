"""What each record says about the run that made it: mode, code version, model and precision."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from secretarybird import REPOSITORY

if TYPE_CHECKING:
    from collections.abc import Callable

GIT_PATH = Path("/var/db/xcode_select_link/usr/bin/git")  # never /usr/bin/git: its shim can show an install dialog
GIT_TIMEOUT_S = 2.0  # a git call takes about 10 ms


class Mode(StrEnum):
    """Which process runs the loop; also what the data folder's lock holds."""

    TERMINAL = "terminal"
    APP = "app"


@dataclass(frozen=True)
class Version:
    commit: str | None = None
    dirty: bool | None = None  # terminal mode only
    app: str | None = None  # CFBundleShortVersionString, app mode only


@dataclass(frozen=True)
class ModelStamp:
    repo: str
    revision: str | None = None


@dataclass(frozen=True)
class Stamp:
    """The run fields every record carries, read once at start-up."""

    mode: Mode
    version: Version
    model: ModelStamp
    precision: str


def git(*args: str, run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> str | None:
    """What `git -C REPOSITORY <args>` prints, or None; never slows the start."""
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
    """`bundled` is a release bundle's commit; it never asks git, whatever repository holds the bundle."""
    if bundled is not None and mode is Mode.APP:
        return Version(bundled, None, app)
    found = git("rev-parse", "HEAD", run=run)
    commit = found.strip() or None if found is not None else None
    dirty = None
    if mode is Mode.TERMINAL and commit is not None:
        status = git("status", "--porcelain", "--untracked-files=no", run=run)
        dirty = None if status is None else bool(status.strip())
    return Version(commit, dirty, app if mode is Mode.APP else None)
