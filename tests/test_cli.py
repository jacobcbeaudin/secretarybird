from __future__ import annotations

import re
import shlex
import tomllib

import pytest

from secretarybird import cli
from tests import support

LAUNCHER = "packaging/launcher.swift"
# Matches the launcher's default args.
LAUNCH_ARGS = re.compile(r"\"SBPythonArgs\"\] as\? \[String\] \?\? \[([^\]]*)\]")


def pixi_commands() -> list[list[str]]:
    """Return the arguments of each pixi task that runs `secretarybird`."""
    tasks = tomllib.loads((support.REPO / "pyproject.toml").read_text())["tool"]["pixi"]["tasks"]
    found = [shlex.split(task["cmd"]) for task in tasks.values()]
    return [argv[1:] for argv in found if argv[0] == "secretarybird"]


def launcher_command() -> list[str]:
    """Return the launcher's default arguments after `-m secretarybird`."""
    (listed,) = LAUNCH_ARGS.findall((support.REPO / LAUNCHER).read_text())
    argv: list[str] = [part.strip().strip('"') for part in listed.split(",")]
    return argv[argv.index("secretarybird") + 1 :]


def test_every_pixi_task_and_launcher_names_a_command_that_parses() -> None:
    commands = [*pixi_commands(), launcher_command()]
    assert {argv[0] for argv in commands} == {"dictate", "check", "app"}
    for argv in commands:
        assert cli.arguments(argv).command == argv[0]


def test_no_launch_lets_the_user_site_or_an_inherited_python_setting_into_the_locked_env() -> None:
    source = (support.REPO / LAUNCHER).read_text()
    assert 'let STRIPPED = ["PYTHON", "DYLD_", "OPENSSL", "SSL_CERT", "HF_", "GIT_"]' in source
    assert "where STRIPPED.contains(where: key.hasPrefix) { unsetenv(key) }" in source
    (listed,) = LAUNCH_ARGS.findall(source)
    assert '"-P"' in listed
    assert '"-s"' in listed
    assert '("PYTHONNOUSERSITE", "1")' in source  # A release build's own args may leave out -s.
    build_app = (support.REPO / "packaging" / "build_app.sh").read_text()
    assert re.search(r"^DEFAULT_PYTHON_ARGS=\(-P -s -m secretarybird app\)", build_app, re.MULTILINE)
    tasks = tomllib.loads((support.REPO / "pyproject.toml").read_text())["tool"]["pixi"]["tasks"]
    for task in ("dictate", "check"):
        assert tasks[task]["env"]["PYTHONNOUSERSITE"] == "1", task


def test_a_bare_run_prints_the_usage_and_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.arguments([])
    assert stopped.value.code == 2
    assert "usage: secretarybird" in capsys.readouterr().err
