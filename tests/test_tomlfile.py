from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from secretarybird import private, settings, tomlfile
from secretarybird.tomlfile import Outcome, TomlFileError
from tests import support

if TYPE_CHECKING:
    from collections.abc import Callable

_files = support.only_tmp_files

HAND_WRITTEN = """\
# Secretarybird settings, by hand.

dictation_key = "right_option"   # the key I hold
release_tail_s = 0.3

pill = true
"""


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_a_missing_file_and_folder_are_made_private(tmp_path: Path) -> None:
    file = tmp_path / "config" / "secretarybird" / "settings.toml"
    assert tomlfile.write(file, {"pill": False}, settings.parse_values) is Outcome.WRITTEN
    assert file.read_text() == "pill = false\n"
    assert mode(file) == private.PRIVATE_FILE_MODE
    assert mode(file.parent) == mode(file.parent.parent) == private.PRIVATE_DIR_MODE


def test_one_line_changes_and_the_comments_order_and_blank_lines_stay(tmp_path: Path) -> None:
    file = tmp_path / "settings.toml"
    file.write_text(HAND_WRITTEN)
    tomlfile.write(
        file, {"dictation_key": "right_command", "release_tail_s": 0.25}, settings.parse_values, {"release_tail_s": 2}
    )
    assert file.read_text() == HAND_WRITTEN.replace('"right_option"', '"right_command"').replace("0.3", "0.25")


def test_a_new_key_is_appended_after_the_others(tmp_path: Path) -> None:
    file = tmp_path / "settings.toml"
    file.write_text("# mine\npill = true")  # No newline at the end.
    tomlfile.write(file, {"precision": "bfloat16"}, settings.parse_values)
    assert file.read_text() == '# mine\npill = true\nprecision = "bfloat16"\n'


def test_a_new_key_goes_before_the_first_table() -> None:
    assert tomlfile.edit("a = 1\n[t]\nb = 2\n", "c", "3") == "a = 1\nc = 3\n[t]\nb = 2\n"


def test_an_older_checkouts_loader_reads_every_file_the_writer_writes(tmp_path: Path) -> None:
    file = tmp_path / "settings.toml"
    file.write_text(HAND_WRITTEN)
    changes = {"dictation_key": "fn", "precision": "bfloat16", "max_recording_s": 600.0, "pill": False}
    tomlfile.write(file, changes, settings.parse_values)
    loaded = settings.load(file)
    assert (loaded.dictation_key, loaded.precision, loaded.max_recording_s, loaded.pill) == tuple(changes.values())


@pytest.mark.parametrize(
    ("value", "decimals", "encoded"),
    [
        (True, None, "true"),
        (3, None, "3"),
        (0.1 + 0.05, 2, "0.15"),  # Three 0.05 stepper clicks from 0.0 give 0.15000000000000002.
        (300.0, 0, "300.0"),
        # Device names can contain a curly apostrophe.
        ("Alex’s iPhone Microphone", None, '"Alex’s iPhone Microphone"'),  # noqa: RUF001
        ('a "quoted" \\ name\n\t', None, '"a \\"quoted\\" \\\\ name\\n\\t"'),
        ("bell\x07 and del\x7f", None, '"bell\\u0007 and del\\u007F"'),
        (Path("/Volumes/data"), None, '"/Volumes/data"'),
    ],
)
def test_each_value_is_encoded_as_toml(value: object, decimals: int | None, encoded: str) -> None:
    assert tomlfile.encode(value, decimals) == encoded


def test_a_value_toml_cannot_store_is_refused() -> None:
    with pytest.raises(TomlFileError, match="cannot store"):
        tomlfile.encode("lone \ud800")
    with pytest.raises(TomlFileError, match="cannot be written"):
        tomlfile.encode([1, 2])


def test_text_values_round_trip_through_the_loader(tmp_path: Path) -> None:
    file = tmp_path / "settings.toml"
    name = 'Alex’s "AirPods" \\ Pro\n'  # noqa: RUF001
    tomlfile.write(file, {"microphone": name}, settings.parse_values)
    assert settings.parse(file.read_text(encoding="utf-8")).microphone == name


def test_a_comment_after_a_value_with_a_hash_in_it_stays() -> None:
    text = 'microphone = "Mic #2"   # the desk one\n'
    assert tomlfile.edit(text, "microphone", '"Mic #3"') == 'microphone = "Mic #3"   # the desk one\n'


def test_windows_line_endings_stay() -> None:
    assert tomlfile.edit("a = 1\r\nb = 2\r\n", "a", "5") == "a = 5\r\nb = 2\r\n"


@pytest.mark.parametrize(
    "text",
    [
        'dictation_key = "caps_lock"\n',  # Out of range, so the loader refuses it.
        "dictation_key = \n",  # Not TOML.
        "trigger = 1\n",  # Unknown to this version's loader.
    ],
)
def test_a_file_that_does_not_load_is_never_written(tmp_path: Path, text: str) -> None:
    file = tmp_path / "settings.toml"
    file.write_text(text)
    with pytest.raises(TomlFileError, match="does not load"):
        tomlfile.write(file, {"pill": False}, settings.parse_values)
    assert file.read_text() == text


def test_a_form_the_line_edit_cannot_handle_is_refused_and_the_file_kept(tmp_path: Path) -> None:
    file = tmp_path / "settings.toml"
    file.write_text('"dictation_key" = "right_option"\n')  # With a quoted key, the line edit would append a second key.
    with pytest.raises(TomlFileError, match="cannot edit"):
        tomlfile.write(file, {"dictation_key": "fn"}, settings.parse_values)
    assert file.read_text() == '"dictation_key" = "right_option"\n'


def test_a_value_over_several_lines_is_refused(tmp_path: Path) -> None:
    file = tmp_path / "settings.toml"
    text = 'microphone = """two\nlines"""\n'
    file.write_text(text)
    with pytest.raises(TomlFileError, match="cannot edit"):
        tomlfile.write(file, {"microphone": "one"}, settings.parse_values)
    assert file.read_text() == text


def test_an_unreadable_file_is_never_written(tmp_path: Path) -> None:
    file = tmp_path / "settings.toml"
    file.write_text("pill = true\n")
    file.chmod(0)
    try:
        with pytest.raises(TomlFileError, match="could not be read"):
            tomlfile.write(file, {"pill": False}, settings.parse_values)
    finally:
        file.chmod(0o600)
    assert file.read_text() == "pill = true\n"


def test_an_unknown_key_is_refused(tmp_path: Path) -> None:
    with pytest.raises(TomlFileError, match="not a setting of this file: colour"):
        tomlfile.write(tmp_path / "settings.toml", {"colour": "red"}, settings.parse_values)


def test_a_hand_edit_between_the_read_and_the_rename_is_kept_and_the_change_made_again(tmp_path: Path) -> None:
    file = tmp_path / "settings.toml"
    file.write_text(HAND_WRITTEN)
    calls = [0]

    def parse_and_edit_by_hand(text: str) -> dict[str, Any]:
        calls[0] += 1
        if calls[0] == 1:  # After the first read, the user saves the file in an editor.
            file.write_text(HAND_WRITTEN.replace("pill = true", 'pill = true\nprecision = "bfloat16"'))
        return settings.parse_values(text)

    assert tomlfile.write(file, {"dictation_key": "fn"}, parse_and_edit_by_hand) is Outcome.RELOADED
    loaded = settings.load(file)
    assert (loaded.dictation_key, loaded.precision) == ("fn", "bfloat16")


def test_a_failure_before_the_rename_leaves_the_old_file_and_no_temporary_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "settings.toml"
    file.write_text(HAND_WRITTEN)

    def crash(_self: Path, _target: Path) -> None:
        raise OSError("the power went")

    monkeypatch.setattr(Path, "replace", crash)
    with pytest.raises(OSError, match="the power went"):
        tomlfile.write(file, {"pill": False}, settings.parse_values)
    assert file.read_text() == HAND_WRITTEN
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.toml"]


def test_a_symlink_stays_a_symlink_and_its_target_is_written(tmp_path: Path) -> None:
    real = tmp_path / "dotfiles" / "settings.toml"
    real.parent.mkdir()
    real.write_text(HAND_WRITTEN)
    link = tmp_path / "settings.toml"
    link.symlink_to(real)
    tomlfile.write(link, {"pill": False}, settings.parse_values)
    assert link.is_symlink()
    assert "pill = false" in real.read_text()


class MainQueue:
    """Fake the main queue, running what `on_main` was given when the test says."""

    def __init__(self) -> None:
        self.work: list[Callable[[], None]] = []
        self.threads: list[str] = []
        self.arrived = threading.Event()

    def __call__(self, work: Callable[[], None]) -> None:
        self.threads.append(threading.current_thread().name)
        self.work.append(work)
        self.arrived.set()

    def run(self) -> None:
        while self.work:
            self.work.pop(0)()


def test_the_writer_runs_each_write_on_its_one_worker_and_answers_through_on_main(tmp_path: Path) -> None:
    main = MainQueue()
    writer = tomlfile.Writer(main)
    file, results = tmp_path / "settings.toml", []
    where: list[str] = []

    def parse(text: str) -> dict[str, Any]:
        where.append(threading.current_thread().name)
        return settings.parse_values(text)

    writer.submit(lambda: tomlfile.write(file, {"pill": False}, parse), results.append)
    writer.submit(
        lambda: tomlfile.write(file, {"dictation_key": "trigger"}, parse), results.append
    )  # Out of range, so the result is an error.
    writer.close()
    main.run()
    assert results[0] is Outcome.WRITTEN
    assert isinstance(results[1], TomlFileError)
    assert set(where) == set(main.threads) == {"file-writer"}
    assert file.read_text() == "pill = false\n"


def test_a_close_waits_for_a_stuck_write_only_up_to_its_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tomlfile, "CLOSE_LIMIT_S", 0.1)
    log = support.Logged()
    stuck = threading.Event()
    writer = tomlfile.Writer(lambda _answer: None)
    writer.submit(lambda: stuck.wait(5.0), lambda _result: None)
    started = time.monotonic()
    writer.close()
    stuck.set()
    assert time.monotonic() - started < 1.0
    assert log.lines == [("warning", "file_writer.close_timed_out", {"limit_s": 0.1})]


def test_a_file_that_is_not_utf8_is_never_written(tmp_path: Path) -> None:
    file = tmp_path / "settings.toml"
    file.write_bytes(b"pill = true # \xff\n")
    with pytest.raises(TomlFileError, match="not UTF-8"):
        tomlfile.write(file, {"pill": False}, settings.parse_values)
    assert file.read_bytes() == b"pill = true # \xff\n"


def test_the_temporary_file_is_beside_the_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Path] = []
    real_replace = Path.replace

    def spy(self: Path, target: Path) -> Path:
        seen.append(self)
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", spy)
    file = tmp_path / "settings.toml"
    tomlfile.write(file, {"pill": False}, settings.parse_values)
    assert [p.parent for p in seen] == [tmp_path]
    assert seen[0].name.startswith(".settings.toml.")
    assert not os.path.exists(seen[0])  # noqa: PTH110
