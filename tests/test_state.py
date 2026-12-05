from __future__ import annotations

import json
import stat
from typing import TYPE_CHECKING

from secretarybird import private, state
from secretarybird.state import Onboarding, State
from tests import support

if TYPE_CHECKING:
    from pathlib import Path

_files = support.only_tmp_files


def test_a_missing_or_empty_file_is_the_default_state(tmp_path: Path) -> None:
    assert state.load(tmp_path / "state.json") == State()
    assert state.parse("  \n") == State()


def test_a_state_round_trips_and_its_folder_and_file_are_private(tmp_path: Path) -> None:
    file = tmp_path / "Application Support" / "Secretarybird" / "state.json"
    saved = State(
        onboarding=Onboarding(done=True, skipped=("accessibility",), seen_on=("microphone",)),
        paused=True,
        return_page="settings",
        microphone_name="Alex\u2019s AirPods",
    )
    state.write(file, saved)
    assert state.load(file) == saved
    assert stat.S_IMODE(file.stat().st_mode) == private.PRIVATE_FILE_MODE
    assert stat.S_IMODE(file.parent.stat().st_mode) == private.PRIVATE_DIR_MODE


def test_an_unknown_key_is_read_past_and_not_written_back(tmp_path: Path) -> None:
    file = tmp_path / "state.json"
    file.write_text(json.dumps({"paused": True, "coach_seen": 3}))
    loaded = state.load(file)
    assert loaded == State(paused=True)
    state.write(file, loaded)
    assert "coach_seen" not in json.loads(file.read_text())


def test_an_older_file_that_asked_for_a_new_key_loads_and_drops_the_flag_on_the_next_write(tmp_path: Path) -> None:
    file = tmp_path / "state.json"
    file.write_text(json.dumps({"rotate_key": True, "confirmed_fingerprint": "0a1b2c3d"}))
    loaded = state.load(file)
    assert loaded == State(confirmed_fingerprint="0a1b2c3d")
    state.change(file, paused=True)
    assert "rotate_key" not in json.loads(file.read_text())


def test_a_wrong_type_falls_back_to_its_default() -> None:
    loaded = state.parse(json.dumps({"paused": "yes", "onboarding": {"done": True, "skipped": [1]}}))
    assert loaded == State(onboarding=Onboarding(done=True))


def test_a_file_that_is_not_json_starts_again() -> None:
    assert state.parse('{"paused": tru') == State()
    assert state.parse("[1, 2]") == State()
    assert state.parse('{"onboarding": 3}') == State()
