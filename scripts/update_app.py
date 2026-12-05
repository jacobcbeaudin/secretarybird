"""Update your app worktree to main, then install and rebuild only when needed.

Usage: pixi run update-app [-- --worktree PATH]. Quit Secretarybird first. The script refuses to run when the
worktree has uncommitted changes.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

APP_WORKTREE = Path(__file__).resolve().parents[1].parent / "secretarybird-app"  # It sits beside the main checkout.
BRANCH = "main"
LOCK_FILE = "pixi.lock"
PACKAGING = "packaging/"
PYPROJECT = "pyproject.toml"  # Its version is baked into Info.plist.
# Reinstall from pixi.lock exactly, because install keeps a wheel whose version did not change.
INSTALL = ("pixi", "reinstall", "--locked")
BUILD = ("pixi", "run", "build-app")
EX_REFUSED = 1
INHERITED = ("GIT_", "PIXI_", "CONDA_")  # If inherited, these point git or pixi at another repository.
QUIT_FIRST = "Quit Secretarybird before this update, and open it again after."
MISMATCHED = "The env no longer matches the checked-out code. Run update-app again before opening Secretarybird."

type Run = Callable[[Sequence[str], Path], None]  # Run a command in a folder and raise on failure.


def own_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if not name.startswith(INHERITED)}


def git(worktree: Path, *args: str) -> str:
    argv = ["/usr/bin/git", "-C", str(worktree), *args]
    done = subprocess.run(argv, capture_output=True, text=True, check=True, env=own_environment())
    return done.stdout.strip()


def run_in(argv: Sequence[str], folder: Path) -> None:
    subprocess.run(list(argv), cwd=folder, check=True, env=own_environment())


def update(worktree: Path, run: Run = run_in, say: Callable[[str], None] = print) -> int:
    """Check out `worktree` at main, then install and build only for what changed."""
    say(QUIT_FIRST)
    if git(worktree, "status", "--porcelain"):
        say(f"Refused: {worktree} has uncommitted changes. Nothing was changed.")
        return EX_REFUSED
    before = git(worktree, "rev-parse", "HEAD")
    git(worktree, "checkout", "--quiet", "--detach", BRANCH)
    after = git(worktree, "rev-parse", "HEAD")
    if before == after:
        say(f"Already at {BRANCH} ({after[:7]}): nothing to do.")
        return 0
    changed = git(worktree, "diff", "--name-only", before, after).splitlines()
    say(f"Checked out {BRANCH} ({before[:7]} -> {after[:7]}), {len(changed)} files changed.")
    ran: list[Sequence[str]] = []
    try:
        for needed, argv, why in (
            (LOCK_FILE in changed, INSTALL, f"{LOCK_FILE} changed"),
            (
                any(p.startswith(PACKAGING) or p == PYPROJECT for p in changed),
                BUILD,
                f"{PACKAGING} or {PYPROJECT} changed",
            ),
        ):
            if needed:
                say(f"Running `{' '.join(argv)}` ({why}).")
                run(argv, worktree)
                ran.append(argv)
            else:
                say(f"Skipped `{' '.join(argv)}`: nothing it needs changed.")
    except BaseException:
        git(worktree, "checkout", "--quiet", "--detach", before)  # Go back so the next run tries again.
        if INSTALL in ran:
            # The app runs from this env, which now holds the new lock's packages under the old code.
            say(f"Running `{' '.join(INSTALL)}` again, because the env was already updated.")
            try:
                run(INSTALL, worktree)
            except BaseException:
                say(MISMATCHED)
        raise
    say("Done. Open Secretarybird again.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="update-app", description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--worktree", type=Path, default=APP_WORKTREE, help="the app worktree to update")
    return update(parser.parse_args(argv).worktree)


if __name__ == "__main__":
    sys.exit(main())
