"""Provide sample records, a correction and a dictionary term for the History page demo."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from secretarybird import dbkey, dictionary, history, store, tomlfile
from secretarybird.keys import name_of
from secretarybird.macos import runloop
from secretarybird.store import Correction
from secretarybird.ui.history import READ_THREAD, Parts, factory

if TYPE_CHECKING:
    from pathlib import Path

    from secretarybird.ui.shell import PageFactory


DEMO_TEXTS = (
    ("Slack", "pasted", "We ship the former IM fix after lunch, then the release notes."),
    ("Sublime Text", "copied", "The engine dot pie file loads the model once and warms it."),
    ("Mail", "pasted", "Thanks, the draft reads well. I will send the numbers by Friday."),
    ("Notes", "empty", ""),
    ("Terminal", "failed", "pixie run test before the push."),
    ("Safari", "pasted", "Search for the macOS 26 glass guidelines and the split view sample."),
    ("Slack", "pasted", "Can we move the stand-up to half past? The build is still running."),
    ("Xcode", "pasted", "Swift launcher, then the runtime environment, then the signed bundle."),
)  # Each entry is (app, outcome, text).
DEMO_DAYS = 4
DEMO_STEP_MIN = 94
DEMO_HEARD, DEMO_WRITTEN = "dot pie", ".py"  # The sample correction.
DEMO_TERM, DEMO_TERM_HEARD = "400 IM", "former IM"
RELEASE_TO_PASTE = "release_to_paste"
DEMO_PASTE_MS, DEMO_PASTE_STEP_MS = 380.0, 7.0
DEMO_SPEAKING_WPM = 150.0
DEMO_LATE_REASON = "the text was ready more than 2 s after the release"


def demo_records(now: datetime) -> list[dict[str, Any]]:
    """Return sample records spread over the DEMO_DAYS days before `now`."""
    records = []
    count = len(DEMO_TEXTS) * DEMO_DAYS
    for n in range(count):
        app, outcome, text = DEMO_TEXTS[n % len(DEMO_TEXTS)]
        when = now - timedelta(minutes=DEMO_STEP_MIN * (count - n))
        reason = DEMO_LATE_REASON if outcome == "copied" else ""
        records.append(
            {
                "id": f"demo-{n:03d}",
                "time": when.isoformat(timespec="seconds"),
                "app": {"name": app, "bundle_id": ""},
                "outcome": outcome,
                "reason": reason,
                "text": text,
                "duration_ms": 60_000 * len(text.split()) / DEMO_SPEAKING_WPM,
                "timings_ms": {RELEASE_TO_PASTE: DEMO_PASTE_MS + DEMO_PASTE_STEP_MS * n},
            }
        )
    return records


def demo_page(folder: Path) -> PageFactory:
    records = demo_records(datetime.now().astimezone())
    key = dbkey.Key.new()  # A new key, never the one in the Keychain.
    store.create(folder, key)
    db = store.connect(folder, key, write=True)
    for record in records:
        store.add_dictation(db, record, None)
    db.close()
    fixed = next(r for r in reversed(records) if DEMO_HEARD in str(r["text"]))
    start = str(fixed["text"]).index(DEMO_HEARD)
    reader = history.Reader(folder, key)
    reader.add_correction(Correction(str(fixed["id"]), start, start + len(DEMO_HEARD), DEMO_HEARD, DEMO_WRITTEN))
    terms = dictionary.DictionaryFile(folder / "dictionary.toml")
    terms.save(lambda d: dictionary.add_heard(d, DEMO_TERM, DEMO_TERM_HEARD))
    writer = tomlfile.Writer(runloop.on_main_queue, name="demo file writer")
    parts = Parts(
        reader=reader,
        store=terms,
        writer=writer.submit,
        run=runloop.background(READ_THREAD),
        copy=lambda text: print(f"ui_demo: copied {len(text)} characters"),
        key=name_of("right_option"),
    )
    return factory(parts)
