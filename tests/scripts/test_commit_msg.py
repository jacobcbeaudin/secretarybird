from pathlib import Path

import pytest

from scripts.commit_msg import main, problems


@pytest.mark.parametrize(
    "message",
    [
        "Add the store\n\nBuilt on 2026-11-23.",
        "Fix the scorer at 14:05",
        "Run the sweep overnight",
        "Ship it Nov 23",
        "Ship it on 23rd of November",
        "Done by 9 pm",
        "Cut on 11/23/26",
    ],
)
def test_refuses_dates_and_times(message: str) -> None:
    assert problems(message)


@pytest.mark.parametrize(
    "message",
    [
        "Add the SQLite store with a cache table and a runs table",
        "Port the WER scorer; 2,000 resamples and a 95% interval",
        "Merge branch 'track-a' at 10:00",
        "# Please enter the commit message\n# 2026-11-23 in a comment\nAdd the store",
    ],
)
def test_accepts_plain_messages(message: str) -> None:
    assert problems(message) == []


def test_main_exit_status(tmp_path: Path) -> None:
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.write_text("Add the store\n")
    bad.write_text("Add the store on 2026-11-23\n")
    assert main([str(good)]) == 0
    assert main([str(bad)]) == 1
