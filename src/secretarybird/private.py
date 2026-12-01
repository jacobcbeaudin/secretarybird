"""Owner-only files and folders, whatever the umask; standard library only."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600


def make_private_folder(folder: Path) -> None:
    """Create `folder` and its missing parents owner-only; existing ones keep their mode."""
    missing = [p for p in (folder, *folder.parents) if not p.exists()]
    for place in reversed(missing):
        try:
            place.mkdir(mode=PRIVATE_DIR_MODE)
        except FileExistsError:
            if not place.is_dir():
                raise
            continue  # made by someone else meanwhile: keep its mode
        place.chmod(PRIVATE_DIR_MODE)  # undo the umask


def private_opener(path: str | os.PathLike[str], flags: int) -> int:
    """`open`'s opener: a new file is owner-only; an existing one keeps its mode."""
    if not flags & os.O_CREAT:
        return os.open(path, flags)
    try:
        fd = os.open(path, flags | os.O_EXCL, PRIVATE_FILE_MODE)
    except FileExistsError:
        if flags & os.O_EXCL:
            raise
        return os.open(path, flags & ~os.O_CREAT)
    os.fchmod(fd, PRIVATE_FILE_MODE)  # undo the umask
    return fd
