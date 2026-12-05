from __future__ import annotations

import re
import subprocess
from typing import TYPE_CHECKING

import pytest

from secretarybird import stamp
from secretarybird.stamp import GIT_PATH, Mode, Version, read_version

if TYPE_CHECKING:
    from pathlib import Path

COMMIT = "4c59129" + "0" * 33


class Git:
    """Stand in for subprocess.run, answering rev-parse and status and recording each argv."""

    def __init__(self, status: str = "", *, fails: bool = False, raises: Exception | None = None) -> None:
        self.status, self.fails, self.raises = status, fails, raises
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if self.raises is not None:
            raise self.raises
        out = f"{COMMIT}\n" if "rev-parse" in argv else self.status
        return subprocess.CompletedProcess(argv, 128 if self.fails else 0, out, "")


@pytest.fixture(autouse=True)
def git_is_there(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point GIT_PATH at a file that exists, so the stand-in runner is reached."""
    found = tmp_path / "git"
    found.touch()
    monkeypatch.setattr(stamp, "GIT_PATH", found)
    return found


def test_terminal_mode_reads_the_commit_and_whether_tracked_files_changed(git_is_there: Path) -> None:
    clean, dirty = Git(), Git(" M src/secretarybird/dictation.py\n")
    assert read_version(Mode.TERMINAL, "0.1.0", run=clean) == Version(COMMIT, dirty=False, app=None)
    assert read_version(Mode.TERMINAL, None, run=dirty) == Version(COMMIT, dirty=True, app=None)
    assert [argv[3:] for argv in clean.calls] == [
        ["rev-parse", "HEAD"],
        ["status", "--porcelain", "--untracked-files=no"],
    ]
    # The real git is called, never the shim.
    assert {argv[0] for argv in clean.calls + dirty.calls} == {str(git_is_there)}
    assert {argv[2] for argv in clean.calls} == {str(stamp.REPOSITORY)}


def test_app_mode_reads_the_commit_once_and_never_the_dirty_flag() -> None:
    git = Git(" M a\n")
    assert read_version(Mode.APP, "0.1.0", run=git) == Version(COMMIT, dirty=None, app="0.1.0")
    assert len(git.calls) == 1


def test_a_release_bundle_gives_the_commit_its_build_wrote_and_never_runs_git_in_app_mode() -> None:
    no_repo, around = Git(fails=True), Git()  # `around` is a repository that holds the bundle, such as a dotfiles home.
    assert read_version(Mode.APP, "0.1.0", bundled="abc1234", run=no_repo) == Version("abc1234", None, "0.1.0")
    assert read_version(Mode.APP, "0.1.0", bundled="abc1234", run=around) == Version("abc1234", None, "0.1.0")
    assert (no_repo.calls, around.calls) == ([], [])
    assert read_version(Mode.TERMINAL, None, bundled="abc1234", run=no_repo) == Version(None, None, None)


FAILING = [
    Git(fails=True),
    Git(raises=subprocess.TimeoutExpired("git", stamp.GIT_TIMEOUT_S)),
    Git(raises=OSError("no git")),
]


@pytest.mark.parametrize("git", FAILING)
def test_a_git_that_fails_or_hangs_gives_nulls_and_the_start_goes_on(git: Git) -> None:
    assert read_version(Mode.TERMINAL, None, run=git) == Version(None, None, None)


def test_no_git_at_its_real_path_gives_nulls_without_running_anything(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(stamp, "GIT_PATH", tmp_path / "missing" / "git")
    git = Git()
    assert read_version(Mode.TERMINAL, None, run=git) == Version(None, None, None)
    assert git.calls == []


def test_the_real_git_reads_this_checkouts_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    if not GIT_PATH.exists():
        pytest.skip(f"no git at {GIT_PATH}")
    monkeypatch.setattr(stamp, "GIT_PATH", GIT_PATH)
    version = read_version(Mode.TERMINAL, None)
    assert version.commit is not None
    assert re.fullmatch(r"[0-9a-f]{40}", version.commit)
    assert isinstance(version.dirty, bool)
