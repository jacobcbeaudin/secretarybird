"""Describe the speech model's pinned files and download them.

This is the only module that reaches the network, and it does so only when asked.
"""

from __future__ import annotations

import errno
import hashlib
import ssl
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import IO, TYPE_CHECKING, Protocol, cast

import truststore

from secretarybird.logs import log
from secretarybird.private import make_private_folder, private_opener
from secretarybird.saving import flush_to_drive, sync_folder
from secretarybird.store import DATA_FOLDER

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

MANIFEST = Path(__file__).parent / "assets" / "model.toml"
URL = "https://huggingface.co/{repo}/resolve/{revision}/{name}"
HOST = "huggingface.co"
MODELS = "models"
PARTIAL = ".partial"  # Kept between attempts so that a download can resume.
COMPLETE = "complete"  # This marker file is written last.
USER_AGENT = "Secretarybird"
TIMEOUT_S = 30.0
CHUNK_BYTES = 1 << 20
PROGRESS_EVERY_BYTES = 16 << 20
GB = 1_000_000_000  # Decimal, because Finder shows sizes that way.
PARTIAL_CONTENT = 206
OK = 200


@dataclass(frozen=True)
class File:
    name: str
    bytes: int
    sha256: str


@dataclass(frozen=True)
class Manifest:
    repo: str
    revision: str
    files: tuple[File, ...]

    @property
    def total(self) -> int:
        return sum(f.bytes for f in self.files)


def manifest(path: Path = MANIFEST) -> Manifest:
    found = tomllib.loads(path.read_text())
    files = tuple(File(str(f["name"]), int(f["bytes"]), str(f["sha256"])) for f in found["files"])
    return Manifest(str(found["repo"]), str(found["revision"]), files)


MODEL = manifest()


def folder(data: Path = DATA_FOLDER, model: Manifest = MODEL) -> Path:
    return data / MODELS / model.repo.rpartition("/")[2] / model.revision


def installed(where: Path) -> bool:
    return (where / COMPLETE).is_file()


def started(where: Path) -> bool:
    return where.is_dir() and not installed(where) and any(where.iterdir())


def gb(count: int) -> str:
    return f"{count / GB:.1f} GB"


class Got(StrEnum):
    """Describe the state of the model for this run."""

    NEEDED = "needed"
    DOWNLOADING = "downloading"
    FAILED = "failed"
    DONE = "done"


@dataclass(frozen=True)
class Progress:
    got: Got = Got.DONE
    done: int = 0
    total: int = MODEL.total
    why: str = ""  # For FAILED, what stopped the download.

    def words(self) -> str:
        """Return the progress in words, such as "1.2 of 2.5 GB"."""
        return f"{self.done / GB:.1f} of {gb(self.total)}"


class ChecksumError(Exception):
    """A downloaded file does not match the manifest."""


class AnswerError(Exception):
    """Raised when the server answers with neither 200 nor 206."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


class Digest(Protocol):
    def update(self, data: bytes, /) -> None: ...
    def hexdigest(self) -> str: ...


class Response(Protocol):
    status: int

    def read(self, size: int) -> bytes: ...


def https(url: str, start: int) -> AbstractContextManager[Response]:
    """GET `url` from byte `start`, trusting the certificates that macOS trusts."""
    headers = {"User-Agent": USER_AGENT} | ({"Range": f"bytes={start}-"} if start else {})
    request = urllib.request.Request(url, headers=headers)  # noqa: S310
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    opened = urllib.request.urlopen(request, timeout=TIMEOUT_S, context=context)  # noqa: S310
    return cast("AbstractContextManager[Response]", opened)


def describe(error: BaseException) -> str:
    """Describe what stopped a download in words the user can act on.

    Only a ChecksumError's own message is returned, because this module writes it. No other error's message is.
    """
    if isinstance(error, ChecksumError):
        return str(error)
    if isinstance(error, urllib.error.HTTPError):
        return f"{HOST} answered {error.code}"
    if isinstance(error, AnswerError):
        return f"{HOST} answered {error.status}"
    if isinstance(error, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return f"no connection to {HOST}"
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return f"the disk is full: the model needs {gb(MODEL.total)}"
    return f"a file could not be written ({type(error).__name__})"


@dataclass
class Counter:
    """Count the bytes done across all files and pass the count to `progress` from time to time."""

    total: int
    progress: Callable[[int, int], None]
    done: int = 0
    told: int = 0

    def add(self, count: int, *, now: bool = False) -> None:
        self.done += count
        if now or self.done - self.told >= PROGRESS_EVERY_BYTES:
            self.told = self.done
            self.progress(self.done, self.total)


def download(
    where: Path,
    progress: Callable[[int, int], None],
    *,
    fetch: Callable[[str, int], AbstractContextManager[Response]] = https,
    model: Manifest = MODEL,
) -> None:
    began = time.monotonic()
    make_private_folder(where)
    counter = Counter(model.total, progress)
    counter.add(sum(f.bytes for f in model.files if (where / f.name).is_file()), now=True)
    for file in model.files:
        if not (where / file.name).is_file():
            fetched(where, file, counter, fetch, URL.format(repo=model.repo, revision=model.revision, name=file.name))
    with open(where / COMPLETE, "w", opener=private_opener) as marker:
        marker.write(f"{model.repo} {model.revision}\n")
        flush_to_drive(marker)
    sync_folder(where)
    log.info("model.downloaded", gb=round(model.total / GB, 2), seconds=round(time.monotonic() - began, 1))


def fetched(
    where: Path,
    file: File,
    counter: Counter,
    fetch: Callable[[str, int], AbstractContextManager[Response]],
    url: str,
) -> None:
    """Fetch one file by resuming its partial download, hashing and checking it, and renaming it into place.

    A mismatch deletes the partial file, and so does a server that sends more than the file's pinned size.
    """
    partial = where / (file.name + PARTIAL)
    digest: Digest = hashlib.sha256()
    have, surplus = 0, False
    if partial.is_file() and partial.stat().st_size <= file.bytes:
        have = hashed(partial, digest)
    counter.add(have, now=True)
    with open(partial, "r+b" if have else "wb", opener=private_opener) as out:
        if have < file.bytes:
            with fetch(url, have) as response:
                if response.status == OK and have:
                    # The server sent the whole file instead of the rest, so start again.
                    counter.add(-have)
                    digest, have = hashlib.sha256(), 0
                    out.truncate(0)
                elif response.status not in {OK, PARTIAL_CONTENT}:
                    raise AnswerError(response.status)
                out.seek(have)
                have += copied(response, out, digest, counter, file.bytes - have)
                # One more byte than the pinned size is a mismatch, and reading on could fill the disk.
                surplus = bool(response.read(1))
        flush_to_drive(out)
    if surplus or have != file.bytes or digest.hexdigest() != file.sha256:
        partial.unlink()
        raise ChecksumError(f"{file.name} did not match its checksum, so it was deleted: Try Again fetches it again")
    partial.replace(where / file.name)
    sync_folder(where)


def hashed(path: Path, digest: Digest) -> int:
    """Add the file's bytes to `digest` and return the file's size."""
    size = 0
    with path.open("rb") as held:
        while block := held.read(CHUNK_BYTES):
            digest.update(block)
            size += len(block)
    return size


def copied(response: Response, out: IO[bytes], digest: Digest, counter: Counter, limit: int) -> int:
    """Copy at most `limit` bytes of the response to `out` and return the count."""
    size = 0
    while size < limit and (block := response.read(min(CHUNK_BYTES, limit - size))):
        out.write(block)
        digest.update(block)
        size += len(block)
        counter.add(len(block))
    counter.add(0, now=True)
    return size


def failed(error: BaseException) -> str:
    """Log a stopped download by its error type and return the line that describes it."""
    why = describe(error)
    log.warning("model.download_failed", error_type=type(error).__name__, why=why)
    return why
