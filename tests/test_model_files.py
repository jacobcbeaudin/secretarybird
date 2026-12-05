from __future__ import annotations

import errno
import hashlib
import stat
import urllib.error
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, override

import pytest

from secretarybird import model_files
from secretarybird.model_files import ChecksumError, File, Manifest
from tests import support

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

_files = support.only_tmp_files

WEIGHTS = bytes(range(256)) * 40  # 10,240 bytes
CONFIG = b'{"model": "stand-in"}'
REVISION = "0123456789abcdef0123456789abcdef01234567"


def entry(name: str, data: bytes) -> File:
    return File(name, len(data), hashlib.sha256(data).hexdigest())


MODEL = Manifest("stand-in/parakeet", REVISION, (entry("model.safetensors", WEIGHTS), entry("config.json", CONFIG)))


@dataclass
class Served:
    """Answer one GET with the bytes, in reads of `read_bytes`, failing at `fail_after` if it is set."""

    status: int
    data: bytes
    fail_after: int | None = None
    read_bytes: int = 1000
    at: int = 0

    def read(self, size: int) -> bytes:
        if self.fail_after is not None and self.at >= self.fail_after:
            raise TimeoutError
        end = min(self.at + min(size, self.read_bytes), len(self.data))
        if self.fail_after is not None:
            end = min(end, self.fail_after)
        block, self.at = self.data[self.at : end], end
        return block


@dataclass
class Hub:
    """Stand in for huggingface.co as the download sees it. It honours Range unless `ignores_range` is set."""

    files: dict[str, bytes] = field(default_factory=lambda: {"model.safetensors": WEIGHTS, "config.json": CONFIG})
    ignores_range: bool = False
    drop_after: int | None = None  # Bytes the next GET sends before the connection drops.
    asked: list[tuple[str, int]] = field(default_factory=list)

    @contextmanager
    def fetch(self, url: str, start: int) -> Generator[Served]:
        name = url.rpartition("/")[2]
        assert url == f"https://huggingface.co/stand-in/parakeet/resolve/{REVISION}/{name}"
        self.asked.append((name, start))
        data = self.files[name]
        whole = self.ignores_range or not start
        served = Served(200 if whole else 206, data if whole else data[start:], fail_after=self.drop_after)
        self.drop_after = None
        yield served


def download(where: Path, hub: Hub, told: list[tuple[int, int]] | None = None) -> None:
    progress = told.append if told is not None else lambda _done_total: None
    model_files.download(where, lambda done, total: progress((done, total)), fetch=hub.fetch, model=MODEL)


def test_the_folder_is_named_by_the_revision_and_holds_each_file_whole_and_private(tmp_path: Path) -> None:
    where = model_files.folder(tmp_path, MODEL)
    assert where == tmp_path / "models" / "parakeet" / REVISION
    assert not model_files.installed(where)
    assert not model_files.started(where)
    told: list[tuple[int, int]] = []
    download(where, Hub(), told)
    assert (where / "model.safetensors").read_bytes() == WEIGHTS
    assert (where / "config.json").read_bytes() == CONFIG
    assert model_files.installed(where)
    assert not model_files.started(where)
    assert sorted(p.name for p in where.iterdir()) == ["complete", "config.json", "model.safetensors"]
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in where.iterdir())
    assert stat.S_IMODE(where.stat().st_mode) == 0o700
    assert told[0] == (0, MODEL.total)
    assert told[-1] == (MODEL.total, MODEL.total)


def test_a_dropped_connection_keeps_what_arrived_and_the_next_try_resumes_from_there(tmp_path: Path) -> None:
    where, hub = tmp_path / REVISION, Hub(drop_after=3000)
    with pytest.raises(TimeoutError):
        download(where, hub)
    assert (where / "model.safetensors.partial").stat().st_size == 3000
    assert model_files.started(where)
    assert not model_files.installed(where)
    download(where, hub)
    assert hub.asked == [("model.safetensors", 0), ("model.safetensors", 3000), ("config.json", 0)]
    assert (where / "model.safetensors").read_bytes() == WEIGHTS
    assert model_files.installed(where)


def test_a_file_already_in_place_is_not_fetched_again(tmp_path: Path) -> None:
    where, hub = tmp_path / REVISION, Hub()
    download(where, hub)
    (where / "complete").unlink()
    (where / "config.json").unlink()
    download(where, hub)
    assert hub.asked[-1:] == [("config.json", 0)]
    assert model_files.installed(where)


def test_a_server_that_ignores_the_range_starts_the_file_again(tmp_path: Path) -> None:
    where = tmp_path / REVISION
    with pytest.raises(TimeoutError):
        download(where, Hub(drop_after=4000))
    download(where, Hub(ignores_range=True))
    assert (where / "model.safetensors").read_bytes() == WEIGHTS


def test_a_file_that_does_not_match_its_checksum_is_deleted_and_nothing_is_in_place(tmp_path: Path) -> None:
    where = tmp_path / REVISION
    hub = Hub(files={"model.safetensors": WEIGHTS[:-1] + b"\x00", "config.json": CONFIG})
    with pytest.raises(ChecksumError) as raised:
        download(where, hub)
    assert model_files.describe(raised.value) == (
        "model.safetensors did not match its checksum, so it was deleted: Try Again fetches it again"
    )
    assert list(where.iterdir()) == []
    assert not model_files.installed(where)


def test_a_server_that_sends_more_than_the_pinned_size_is_stopped_at_that_size(tmp_path: Path) -> None:
    where = tmp_path / REVISION
    sizes: list[int] = []
    told: list[tuple[int, int]] = []

    class Endless(Served):
        @override
        def read(self, size: int) -> bytes:
            partial = where / "model.safetensors.partial"
            sizes.append(partial.stat().st_size)
            assert self.at <= len(WEIGHTS) + 1, "the download read on past the pinned size"
            self.at += size
            return b"\x00" * size

    @contextmanager
    def fetch(_url: str, _start: int) -> Generator[Served]:
        yield Endless(200, b"")

    with pytest.raises(ChecksumError):
        model_files.download(where, lambda done, total: told.append((done, total)), fetch=fetch, model=MODEL)
    assert max(sizes) <= len(WEIGHTS)
    assert max(done for done, _ in told) <= len(WEIGHTS)
    assert list(where.iterdir()) == []


def test_a_right_prefix_followed_by_more_bytes_is_a_mismatch(tmp_path: Path) -> None:
    where = tmp_path / REVISION
    hub = Hub(files={"model.safetensors": WEIGHTS + b"x", "config.json": CONFIG})
    with pytest.raises(ChecksumError):
        download(where, hub)
    assert list(where.iterdir()) == []


def test_a_partial_longer_than_its_file_is_started_again(tmp_path: Path) -> None:
    where = tmp_path / REVISION
    where.mkdir()
    (where / "model.safetensors.partial").write_bytes(b"x" * (len(WEIGHTS) + 1))
    hub = Hub()
    download(where, hub)
    assert hub.asked[0] == ("model.safetensors", 0)
    assert model_files.installed(where)


@pytest.mark.parametrize(
    ("error", "line"),
    [
        (urllib.error.URLError("offline"), "no connection to huggingface.co"),
        (TimeoutError(), "no connection to huggingface.co"),
        (urllib.error.HTTPError("u", 404, "Not Found", {}, None), "huggingface.co answered 404"),  # ty: ignore[invalid-argument-type]
        (model_files.AnswerError(204), "huggingface.co answered 204"),
        (OSError(errno.ENOSPC, "No space left"), "the disk is full: the model needs 2.5 GB"),
        (PermissionError(errno.EACCES, "denied"), "a file could not be written (PermissionError)"),
    ],
)
def test_each_failure_says_what_to_do_in_one_line(error: BaseException, line: str) -> None:
    assert model_files.describe(error) == line


def test_the_pinned_manifest_names_the_models_files_at_one_revision() -> None:
    model = model_files.MODEL
    assert model.repo == "mlx-community/parakeet-tdt-0.6b-v2"
    assert model.revision == "8ae155301e23d820d82aa60d24817c900e69e487"
    assert {f.name for f in model.files} >= {"model.safetensors", "config.json", "tokenizer.model"}
    assert model_files.gb(model.total) == "2.5 GB"
    assert model_files.Progress(model_files.Got.DOWNLOADING, 1_234_000_000).words() == "1.2 of 2.5 GB"


def test_the_engine_reads_the_download_once_complete_else_the_users_cache_at_the_pinned_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from secretarybird import engine

    asked: list[dict[str, object]] = []
    cache = tmp_path / "hub" / "snapshots" / model_files.MODEL.revision

    def snapshot_download(repo: str, **kwargs: object) -> str:
        asked.append({"repo": repo, **kwargs})
        if not cache.exists():
            raise engine.LocalEntryNotFoundError("not cached")
        return str(cache)

    downloaded = tmp_path / "models" / "parakeet-tdt-0.6b-v2" / model_files.MODEL.revision
    monkeypatch.setattr(model_files, "folder", lambda: downloaded)
    monkeypatch.setattr(engine, "snapshot_download", snapshot_download)
    with pytest.raises(engine.ModelError, match=r"open Secretarybird\.app once to download it"):
        engine.snapshot()
    assert not engine.present()
    cache.mkdir(parents=True)
    assert engine.snapshot() == cache  # The user's cache is used.
    assert asked[-1] == {"repo": engine.REPO, "revision": model_files.MODEL.revision, "local_files_only": True}
    downloaded.mkdir(parents=True)
    (downloaded / model_files.COMPLETE).touch()
    assert engine.snapshot() == downloaded  # The app's own download wins once complete.
    assert engine.snapshot().name == model_files.MODEL.revision  # The folder name is the record's model stamp.
