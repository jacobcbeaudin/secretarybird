"""Test scripts/report.py on records and log lines that the app's own code wrote, and check it never shows the text."""

from __future__ import annotations

import inspect
import json
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from structlog.contextvars import bound_contextvars

from scripts import report
from secretarybird import dbkey, dictation, logs, loop
from secretarybird.dictation import Entry
from secretarybird.paste import App
from secretarybird.stamp import Mode, ModelStamp, Version
from tests import support
from tests.support import FakeKeychain

if TYPE_CHECKING:
    from pathlib import Path

SENTINEL = "SENTINEL-the-dictated-words-7f3a"
START = datetime.fromisoformat("2026-11-23T09:00:00-08:00")
EDITOR = App("Editor", "com.example.editor")
OLD = Version(commit="a" * 40, dirty=False)
NEW = Version(commit="b" * 40, dirty=False)


def entry(
    at: datetime,
    paste_ms: float | None = 400.0,
    *,
    outcome: str = "pasted",
    version: Version | None = OLD,
    recording_ms: float = 2000.0,
    spans: bool = True,
) -> Entry:
    """Build an entry the way `dictate` keeps one, with the sentinel text."""
    made = Entry(id=f"id-{at:%d%H%M%S}", time=at.isoformat(timespec="seconds"), text=SENTINEL, outcome=outcome)
    made.app = EDITOR
    if version is not None:
        made.mode, made.version, made.model = Mode.APP, version, ModelStamp("repo", "rev")
        made.precision = "float32"
    made.duration_ms = recording_ms
    made.timings_ms = {"down_to_first_frame": 70.0, "transcription": 90.0}
    release = 80.0 + recording_ms
    if paste_ms is not None:
        made.timings_ms["release_to_paste"] = paste_ms
    if spans:
        made.spans_ms = {"first_frame": [0.0, 70.0], "paste": [release, release + (paste_ms or 0.0)]}
    return made


def write(folder: Path, entries: list[Entry]) -> None:
    keep([dictation.record(made) for made in entries], folder)


def keep(records: list[dict[str, object]], folder: Path) -> None:
    saver = support.history_in(folder)
    for made in records:
        assert saver.save(made, None) is None


def kept(folder: Path) -> list[dict[str, object]]:
    """Return the history's records without their text, as the report reads them."""
    return support.records_in(folder, text=False)


def keychain() -> FakeKeychain:
    return FakeKeychain(items={dbkey.KEY_ACCOUNT: support.TEST_KEY.hex()})


def logged(capsys: pytest.CaptureFixture[str], path: Path, events: list[tuple[str, dict[str, object]]]) -> None:
    """Log each event in app mode and keep its JSON lines in `path`, one minute apart."""
    logs.configure(Mode.APP)
    capsys.readouterr()
    for name, fields in events:
        with bound_contextvars(dictation="id-x"):
            logs.log.info(name, **fields)
    lines = []
    for i, line in enumerate(capsys.readouterr().out.splitlines()):
        found = json.loads(line)
        found["timestamp"] = (START + timedelta(minutes=i)).isoformat()
        lines.append(json.dumps(found))
    path.write_text("\n".join(lines) + "\n")


def run(capsys: pytest.CaptureFixture[str], folder: Path, *args: str, log: Path | None = None) -> str:
    capsys.readouterr()
    log_args = ["--log", str(log)] if log is not None else ["--log", str(folder / "no.log")]
    assert report.main(["--data-folder", str(folder), *log_args, *args], keychain()) == 0
    return capsys.readouterr().out


def test_never_prints_or_keeps_the_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, [entry(START + timedelta(seconds=10 * i)) for i in range(5)])
    log = tmp_path / "secretarybird.log"
    log.write_text(json.dumps({"event": "dictation", "timestamp": START.isoformat(), "text": SENTINEL}) + "\n")
    assert support.records_in(tmp_path)[0]["text"] == SENTINEL  # The history does hold the text.
    out = run(capsys, tmp_path, "--compare", "a", "a", log=log)
    assert SENTINEL not in out
    got = report.read([{**r, "app": {"text": SENTINEL}} for r in kept(tmp_path)], [log])
    assert SENTINEL not in repr(got)
    assert report.parse(json.dumps({"text": SENTINEL, "app": {"text": SENTINEL}})) == {"app": {}}


def test_no_history_yet_is_said_and_a_history_no_key_opens_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert report.NO_HISTORY in run(capsys, tmp_path)
    write(tmp_path, [entry(START)])
    stand_in = FakeKeychain()
    assert report.main(["--data-folder", str(tmp_path), "--log", str(tmp_path / "no.log")], stand_in) == 1
    assert dbkey.OPEN_THE_APP_TO_RESTORE in capsys.readouterr().err
    assert stand_in.writes == 0


def test_reads_old_records_without_spans_or_stamps(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    old = entry(START, 500.0, version=None, spans=False)
    kept_old = dictation.record(old)
    for name in ("mode", "version", "model", "precision", "spans_ms"):
        del kept_old[name]
    keep([kept_old], tmp_path)
    (got,) = report.read(kept(tmp_path), []).records
    assert got.version == report.UNSTAMPED
    assert got.span_end_ms is None
    assert got.end == START + timedelta(milliseconds=2000 + 500)
    assert "Versions: unstamped 1" in run(capsys, tmp_path)


def test_strata_by_the_idle_gap_with_taps_from_the_log(tmp_path: Path) -> None:
    first = entry(START)
    soon = entry(START + timedelta(seconds=10))  # Well under 20 s after the first one ended.
    later = entry(START + timedelta(minutes=5))
    after_tap = entry(START + timedelta(minutes=10))
    write(tmp_path, [first, soon, later, after_tap])
    log = tmp_path / "secretarybird.log"
    tap = {"outcome": "ignored", "reason": report.TAP_REASON, "duration_ms": 100.0}
    log.write_text(
        json.dumps({"event": "dictation", **tap, "timestamp": (START + timedelta(minutes=9, seconds=55)).isoformat()})
        + "\n"
    )
    got = report.read(kept(tmp_path), [log])
    gaps = report.idle_gaps(got.records, got.events)
    assert [report.stratum(gaps[e.id]) for e in (first, soon, later, after_tap)] == ["cold", "warm", "cold", "warm"]
    assert gaps[first.id] is None


def test_wilson_interval() -> None:
    low, high = report.wilson(95, 100)
    assert low == pytest.approx(0.8882, abs=1e-3)
    assert high == pytest.approx(0.9785, abs=1e-3)
    assert report.wilson(0, 10)[0] == 0.0
    assert report.wilson(10, 10)[1] == pytest.approx(1.0)


@pytest.mark.parametrize(("p90_ms", "delay_s"), [(412.0, 0.5), (612.0, 0.65), (650.0, 0.65), (1045.0, 1.05)])
def test_suggested_ring_delay(p90_ms: float, delay_s: float) -> None:
    assert report.suggested_ring_delay(p90_ms) == pytest.approx(delay_s)


def test_latency_lines_and_the_suggestion(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    times = [300.0 + 10 * i for i in range(19)] + [1200.0]  # One every 8 s, so all but the first are warm.
    write(tmp_path, [entry(START + timedelta(seconds=8 * i), ms) for i, ms in enumerate(times)])
    out = run(capsys, tmp_path)
    warm = next(line for line in out.splitlines() if line.strip().startswith("warm  n"))
    assert "n   19" in warm
    assert "under 1 s 94.7%" in warm  # 18 of the 19 are under 1 s.
    assert "p50 400 ms" in warm  # By nearest rank, this is the 10th of 19.
    assert "p90 480 ms" in warm  # By nearest rank, this is the 18th of 19.
    assert "Suggested RING_DELAY_S: 0.50 s (warm p90 480 ms" in out  # The suggestion is at its floor.
    assert "ring 5.3%" in warm  # 1 of the 19 is over 0.5 s.


def test_weekly_counts_taps_chords_dropped_and_long_holds(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, [entry(START, recording_ms=25_000.0), entry(START + timedelta(minutes=1), recording_ms=3000.0)])
    log = tmp_path / "secretarybird.log"
    chord = "another key was pressed with it: a chord, not a dictation"
    logged(
        capsys,
        log,
        [
            ("dictation", {"outcome": "ignored", "reason": report.TAP_REASON, "timings_ms": {}}),
            ("dictation", {"outcome": "ignored", "reason": report.TAP_REASON, "timings_ms": {}}),
            ("dictation", {"outcome": "ignored", "reason": chord, "timings_ms": {}}),
            ("dictation", {"outcome": "pasted", "reason": "", "timings_ms": {}}),
            ("press.dropped", {"why": "busy"}),
        ],
    )
    out = run(capsys, tmp_path, log=log)
    row = next(line for line in out.splitlines() if line.strip().startswith("2026-W48"))
    assert row.split() == ["2026-W48", "2", "1", "2", "1", "1"]
    assert "5 JSON lines read" in out


def test_ignored_reasons_are_the_loops_own() -> None:
    assert report.TAP_REASON in inspect.getsource(dictation.hold)
    assert dictation.CHORD_WHY.startswith(report.CHORD_REASON)
    assert report.DROPPED_EVENT in inspect.getsource(loop)


def test_compare_versions_with_bootstrap_intervals(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = [entry(START + timedelta(seconds=8 * i), 700.0 + 5 * (i % 10), version=OLD) for i in range(30)]
    later = START + timedelta(hours=1)
    after = [entry(later + timedelta(seconds=8 * i), 400.0 + 5 * (i % 10), version=NEW) for i in range(30)]
    write(tmp_path, before + after)
    out = run(capsys, tmp_path, "--compare", "aaaa", "bbbb")
    assert "Compare A = aaaa (30 records) with B = bbbb (30 records)" in out
    warm = out.split("Compare", 1)[1]
    p50 = next(line for line in warm.splitlines() if line.strip().startswith("p50"))
    assert "B - A -300.0 ms" in p50
    low, high = (float(v) for v in p50.split("[")[1].rstrip("]").split(","))
    assert low < 0
    assert high < 0


def test_compare_by_date_window(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, [entry(START), entry(START + timedelta(days=3))])
    out = run(capsys, tmp_path, "--compare", "..2026-11-24", "2026-11-25..")
    assert "(1 records) with B = 2026-11-25.. (1 records)" in out


def test_since_cuts_the_window_but_not_the_strata(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, [entry(START), entry(START + timedelta(seconds=10))])
    out = run(capsys, tmp_path, "--since", "2026-11-23T09:00:05-08:00")
    assert "Records: 1 in the window (2 read" in out
    assert any(line.strip().startswith("warm  n    1") for line in out.splitlines())


def test_xmr_flags_a_point_outside_and_a_run() -> None:
    steady = [(f"p{i}", 400.0 + (i % 3) * 10) for i in range(20)]
    chart = report.xmr([*steady, ("spike", 5000.0)])
    assert chart is not None
    assert chart.outside == ["spike"]
    shifted = report.xmr(
        [(f"a{i}", 400.0 + (i % 2)) for i in range(10)] + [(f"b{i}", 600.0 + (i % 2)) for i in range(10)]
    )
    assert shifted is not None
    assert shifted.runs == 2
    assert report.xmr([("one", 400.0)]) is None


def test_corrections_count_redictations_into_the_same_app(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first, again = entry(START), entry(START + timedelta(seconds=5))
    write(tmp_path, [first, again])
    records = report.read(kept(tmp_path), []).records
    assert "re-dictations 1" in report.corrections_section(records, [])[0]
    worded = tmp_path / "worded"
    keep([{**dictation.record(made), "words": 50} for made in (first, again)], worded)
    assert "Corrections: 1.00 per 100 words" in run(capsys, worded)


def test_unreadable_lines_are_counted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, [entry(START)])
    keep([{"id": "no time"}, {"id": "nor this"}], tmp_path)  # Records the report cannot use.
    log = tmp_path / "secretarybird.log"
    log.write_text("a faulthandler dump\n")
    out = run(capsys, tmp_path, log=log)
    assert "(3 read, 2 unreadable)" not in out
    assert "(1 read, 2 unreadable)" in out
    assert "1 other lines skipped" in out
