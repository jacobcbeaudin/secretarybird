"""Test the cases where build_release.sh refuses to build, using a scratch repository so nothing is built."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from tests.scripts.test_update_app import commit, git

BUILD = Path(__file__).resolve().parents[2] / "packaging" / "release" / "build_release.sh"


def test_a_release_from_uncommitted_changes_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    script = repo / "packaging" / "release" / BUILD.name
    script.parent.mkdir(parents=True)
    shutil.copy(BUILD, script)
    python = repo / ".pixi" / "envs" / "default" / "bin" / "python3.12"
    python.parent.mkdir(parents=True)
    python.write_text("")
    python.chmod(0o755)
    (repo / ".gitignore").write_text(".pixi/\n")
    git(repo, "init", "--quiet", "--initial-branch", "main")
    commit(repo, {"pyproject.toml": 'version = "0.1.0"\n'})
    (repo / "pyproject.toml").write_text('version = "0.2.0"\n')
    ran = subprocess.run(
        ["/bin/bash", str(script), "--identity", "-", "--out", str(tmp_path / "out")],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert ran.returncode != 0
    assert "uncommitted changes" in ran.stderr
