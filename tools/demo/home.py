"""Fill a temporary history with made-up dictations for the Home page demo."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from secretarybird import dbkey, history, settings, store, tomlfile
from secretarybird.keys import name_of
from secretarybird.macos import runloop
from secretarybird.ui import home

if TYPE_CHECKING:
    from pathlib import Path

    from secretarybird.ui.shell import PageFactory


DEMO_APPS = (
    ("Mail", "com.apple.mail", 4210),
    ("Notes", "com.apple.Notes", 2980),
    ("Safari", "com.apple.Safari", 1630),
    ("Messages", "com.apple.MobileSMS", 990),
    ("Terminal", "com.apple.Terminal", 410),
)  # Each entry is (name, bundle id, words).
DEMO_WORDS_EACH = 37
DEMO_STEP_H = 7
DEMO_SPEAKING_WPM = 150.0


def demo_records(now: datetime) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for name, bundle, words in DEMO_APPS:
        left = words
        while left > 0:
            take = min(left, DEMO_WORDS_EACH)
            left -= take
            when = now - timedelta(hours=DEMO_STEP_H * len(records))
            records.append(
                {
                    "id": f"demo-{len(records):04d}",
                    "time": when.isoformat(timespec="seconds"),
                    "app": {"name": name, "bundle_id": bundle},
                    "outcome": "pasted",
                    "reason": "",
                    "text": " ".join(["word"] * take),
                    "duration_ms": 60_000 * take / DEMO_SPEAKING_WPM,
                }
            )
    return records


def demo_page(folder: Path) -> PageFactory:
    key = dbkey.Key.new()  # A new key, never the Keychain's.
    store.create(folder, key)
    db = store.connect(folder, key, write=True)
    for record in demo_records(datetime.now().astimezone()):
        store.add_dictation(db, record, None)
    db.close()
    writer = tomlfile.Writer(runloop.on_main_queue, name="demo file writer")
    return home.factory(
        home.Parts(
            reader=history.Reader(folder, key),
            run=runloop.background(home.READ_THREAD),
            settings=settings.SettingsFile(folder / "settings.toml", writer.submit),
            key=name_of("right_option"),
        )
    )
