from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests import support

_files = support.only_tmp_files


def test_the_guard_refuses_a_home_folder_path_outside_the_temporary_folder(tmp_path: Path) -> None:
    owner = Path.home() / ".config" / "secretarybird" / "settings.toml"
    with pytest.raises(PermissionError, match="outside the temporary folder"):
        owner.read_text()
    with pytest.raises(PermissionError):
        list((Path.home() / "local-dictation-data").iterdir())
    assert len(support._GUARD.seen) == 2
    support._GUARD.seen.clear()
    (tmp_path / "ok.toml").write_text("ok = true\n")
    assert (tmp_path / "ok.toml").read_text() == "ok = true\n"


# Interface text spells keys through keys.chord and keys.NAMES, never as these strings.
SPELLED_KEYS = ("Cmd-", "Ctrl-", "Opt-", "right ⌥", "right Option")


def user_strings(source: str, *, module_level_only: bool = False) -> list[str]:
    """Return a source's string literals without docstrings, optionally from module-level assignments only."""
    tree = ast.parse(source)
    docstrings = {  # Every bare string statement counts as a docstring.
        id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    roots = [n for n in tree.body if isinstance(n, ast.Assign | ast.AnnAssign)] if module_level_only else [tree]
    return [
        node.value
        for root in roots
        for node in ast.walk(root)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
    ]


def copy_sources() -> dict[str, tuple[str, bool]]:
    """Return the modules whose strings the user reads: `ui.`, `pill.`, and dictation's module-level words."""
    found = {name: (source, False) for name, source in support.sources().items() if name.startswith(("ui.", "pill."))}
    found["dictation"] = (support.sources()[next(iter(support.existing(("dictation",))))], True)
    return found


@pytest.mark.parametrize("name", copy_sources())
def test_copy_names_keys_through_the_key_table(name: str) -> None:
    source, module_level_only = copy_sources()[name]
    found = [s for s in user_strings(source, module_level_only=module_level_only) if any(k in s for k in SPELLED_KEYS)]
    assert not found, f"spell these with keys.chord or keys.NAMES: {found}"


def test_the_key_rule_sees_a_spelled_chord_and_skips_docstrings() -> None:
    source = 'def f():\n    """Cmd-Q quits."""\n    return "Press Cmd-Q"\n'
    assert user_strings(source) == ["Press Cmd-Q"]
