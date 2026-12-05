"""Create owner-only files and folders whatever the umask, using only the standard library."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600


def make_private_folder(folder: Path) -> None:
    """Create `folder` and its missing parents as owner-only. Folders that already exist keep their mode."""
    missing = [p for p in (folder, *folder.parents) if not p.exists()]
    for place in reversed(missing):
        try:
            place.mkdir(mode=PRIVATE_DIR_MODE)
        except FileExistsError:
            if not place.is_dir():
                raise
            continue  # Another process made it meanwhile, so keep its mode.
        place.chmod(PRIVATE_DIR_MODE)  # Undo the umask.


def private_opener(path: str | os.PathLike[str], flags: int) -> int:
    """Open `path` as the opener for `open`. A new file is owner-only, and an existing one keeps its mode."""
    if not flags & os.O_CREAT:
        return os.open(path, flags)
    try:
        fd = os.open(path, flags | os.O_EXCL, PRIVATE_FILE_MODE)
    except FileExistsError:
        if flags & os.O_EXCL:
            raise
        return os.open(path, flags & ~os.O_CREAT)
    os.fchmod(fd, PRIVATE_FILE_MODE)  # Undo the umask.
    return fd
