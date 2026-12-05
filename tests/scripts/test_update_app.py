"""Test update-app against a scratch repository and worktree, with a stand-in pixi."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from scripts import update_app

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(folder), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**GIT_ENV, "PATH": "/usr/bin:/bin", "HOME": str(folder)},
    )
    return done.stdout.strip()


def commit(repo: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "--quiet", "-m", "change")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def scratch(tmp_path: Path) -> tuple[Path, Path]:
    """Make a repository on main, and an app worktree detached at its first commit."""
    repo, worktree = tmp_path / "repo", tmp_path / "app"
    repo.mkdir()
    git(repo, "init", "--quiet", "--initial-branch", "main")
    commit(repo, {"pixi.lock": "one\n", "packaging/launcher.swift": "one\n", "src/a.py": "one\n"})
    git(repo, "worktree", "add", "--quiet", "--detach", str(worktree), "main")
    return repo, worktree


class Ran:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], Path]] = []

    def __call__(self, argv: Sequence[str], folder: Path) -> None:
        self.calls.append((tuple(argv), folder))


def test_a_code_change_checks_out_main_and_runs_nothing_else(scratch: tuple[Path, Path]) -> None:
    repo, worktree = scratch
    head = commit(repo, {"src/a.py": "two\n"})
    ran, said = Ran(), []
    assert update_app.update(worktree, ran, said.append) == 0
    assert git(worktree, "rev-parse", "HEAD") == head
    assert ran.calls == []
    assert said[0] == update_app.QUIT_FIRST
    assert said[-1] == "Done. Open Secretarybird again."


def test_a_lock_change_installs_and_a_packaging_change_builds(scratch: tuple[Path, Path]) -> None:
    repo, worktree = scratch
    commit(repo, {"pixi.lock": "two\n"})
    ran = Ran()
    update_app.update(worktree, ran, lambda _line: None)
    assert ran.calls == [(update_app.INSTALL, worktree)]
    assert update_app.INSTALL[-1] == "--locked"  # The app's env comes from pixi.lock, never from a fresh solve.
    commit(repo, {"packaging/launcher.swift": "two\n"})
    ran = Ran()
    update_app.update(worktree, ran, lambda _line: None)
    assert ran.calls == [(update_app.BUILD, worktree)]


def test_a_version_bump_builds(scratch: tuple[Path, Path]) -> None:
    repo, worktree = scratch
    commit(repo, {"pyproject.toml": 'version = "0.2.0"\n'})
    ran = Ran()
    update_app.update(worktree, ran, lambda _line: None)
    assert ran.calls == [(update_app.BUILD, worktree)]  # The app's version is baked into Info.plist.


def test_a_failed_install_puts_head_back_so_the_next_run_installs(scratch: tuple[Path, Path]) -> None:
    repo, worktree = scratch
    before = git(worktree, "rev-parse", "HEAD")
    commit(repo, {"pixi.lock": "two\n"})

    def fails(_argv: Sequence[str], _folder: Path) -> None:
        raise subprocess.CalledProcessError(1, "pixi")

    with pytest.raises(subprocess.CalledProcessError):
        update_app.update(worktree, fails, lambda _line: None)
    assert git(worktree, "rev-parse", "HEAD") == before
    ran = Ran()
    assert update_app.update(worktree, ran, lambda _line: None) == 0
    assert ran.calls == [(update_app.INSTALL, worktree)]


def test_a_failed_build_after_an_install_puts_the_env_back_too(scratch: tuple[Path, Path]) -> None:
    repo, worktree = scratch
    before = git(worktree, "rev-parse", "HEAD")
    commit(repo, {"pixi.lock": "two\n", "packaging/launcher.swift": "two\n"})
    locks: list[tuple[tuple[str, ...], str]] = []

    def build_fails(argv: Sequence[str], folder: Path) -> None:
        locks.append((tuple(argv), (folder / "pixi.lock").read_text()))
        if tuple(argv) == update_app.BUILD:
            raise subprocess.CalledProcessError(1, "pixi")

    with pytest.raises(subprocess.CalledProcessError):
        update_app.update(worktree, build_fails, lambda _line: None)
    assert git(worktree, "rev-parse", "HEAD") == before
    # The last install ran against the old lock, so the env matches the code that was put back.
    assert locks == [(update_app.INSTALL, "two\n"), (update_app.BUILD, "two\n"), (update_app.INSTALL, "one\n")]


def test_an_env_that_cannot_be_put_back_is_reported(scratch: tuple[Path, Path]) -> None:
    repo, worktree = scratch
    commit(repo, {"pixi.lock": "two\n", "packaging/launcher.swift": "two\n"})
    calls: list[tuple[str, ...]] = []

    def only_the_first_install_works(argv: Sequence[str], _folder: Path) -> None:
        calls.append(tuple(argv))
        if len(calls) > 1:
            raise subprocess.CalledProcessError(len(calls), "pixi")

    said: list[str] = []
    with pytest.raises(subprocess.CalledProcessError) as raised:
        update_app.update(worktree, only_the_first_install_works, said.append)
    assert raised.value.returncode == 2  # The build's failure is the one reported.
    assert calls == [update_app.INSTALL, update_app.BUILD, update_app.INSTALL]
    assert said[-1] == update_app.MISMATCHED


def test_uncommitted_changes_are_refused_and_nothing_changes(scratch: tuple[Path, Path]) -> None:
    repo, worktree = scratch
    before = git(worktree, "rev-parse", "HEAD")
    commit(repo, {"pixi.lock": "two\n"})
    (worktree / "src" / "a.py").write_text("an edit\n")
    ran, said = Ran(), []
    assert update_app.update(worktree, ran, said.append) == update_app.EX_REFUSED
    assert git(worktree, "rev-parse", "HEAD") == before
    assert ran.calls == []
    assert "uncommitted changes" in said[-1]


def test_already_at_main_does_nothing(scratch: tuple[Path, Path]) -> None:
    _, worktree = scratch
    ran, said = Ran(), []
    assert update_app.update(worktree, ran, said.append) == 0
    assert ran.calls == []
    assert said[-1].startswith("Already at main")


def test_a_git_directory_set_by_a_hook_or_a_rebase_never_redirects_it(
    scratch: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, worktree = scratch
    head = commit(repo, {"src/a.py": "two\n"})
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))  # Git sets it like this for a hook.
    assert update_app.update(worktree, Ran(), lambda _line: None) == 0
    assert git(worktree, "rev-parse", "HEAD") == head
