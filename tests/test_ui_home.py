from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import AppKit
import pytest

from secretarybird import keys, settings, store
from secretarybird.history import Dictation, Reader
from secretarybird.store import Correction
from secretarybird.ui import design as ui_design
from secretarybird.ui import home
from secretarybird.ui import settings as settings_page
from secretarybird.ui import shell as ui_window
from secretarybird.ui.home import Duration, HomeModel, HomePage, Read, State, Totals, duration, read_tallies, tally
from secretarybird.ui.shell import HOME, Actions, Shell
from tests import support

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_files = support.only_tmp_files

PACIFIC = timezone(timedelta(hours=-8))
NOW = datetime(2026, 11, 27, 10, 42, tzinfo=PACIFIC)  # A Friday.
TODAY = NOW.astimezone().date()
SLACK = {"name": "Slack", "bundle_id": "com.tinyspeck.slackmacgap"}


def record(ident: str, text: str, when: datetime = NOW, *, seconds: float = 0.0, **more: object) -> dict[str, Any]:
    return {
        "id": ident,
        "time": when.isoformat(timespec="seconds"),
        "app": SLACK,
        "outcome": "pasted",
        "reason": "",
        "text": text,
        "duration_ms": 1000.0 * seconds,
        "timings_ms": {"release_to_paste": 400.0},
        **more,
    }


def dictation(ident: str, text: str, when: datetime = NOW, *, seconds: float = 0.0, **more: object) -> Dictation:
    made = Dictation.from_record(record(ident, text, when, seconds=seconds, **more))
    assert made is not None
    return made


def counted(*dictations: Dictation) -> Totals:
    return home.totals(t for d in dictations if (t := tally(d)) is not None)


def write_records(folder: Path, records: list[dict[str, Any]]) -> Reader:
    saver = support.history_in(folder)
    for line in records:
        assert saver.save(line, None) is None
    return Reader(folder, support.TEST_KEY)


def test_a_tally_holds_counts_and_never_the_text() -> None:
    text = "ZQXJ sentinel words here"
    found = tally(dictation("a", text, seconds=2.0))
    assert found is not None
    assert (found.words, found.fixes, found.app, found.wpm) == (4, 0, "Slack", 120.0)
    for value in dataclasses.asdict(found).values():
        assert not (isinstance(value, str) and ("ZQXJ" in value or "sentinel" in value))


@pytest.mark.parametrize("outcome", ["failed", "empty"])
def test_a_dictation_that_never_reached_the_user_has_no_tally(outcome: str) -> None:
    assert tally(dictation("a", "words that went nowhere", outcome=outcome)) is None


def test_the_speaking_speed_is_unknown_under_one_second_of_recording() -> None:
    short = tally(dictation("a", "one two three", seconds=0.9))
    untimed = tally(dictation("b", "one two three"))
    assert short is not None
    assert untimed is not None
    assert short.wpm is None
    assert untimed.wpm is None


def test_fixes_count_the_users_fix_corrections_as_well_as_the_dictionarys_changes() -> None:
    change = [{"start": 0, "end": 3, "heard": "for", "written": "four"}]
    d = dictation("a", "for the engine dot pie file", changes=change)
    start = d.text.index("dot pie")
    fixed = tally(d, [Correction("a", start, start + 7, "dot pie", ".py")])
    assert fixed is not None
    assert fixed.fixes == 2  # The model's "four" and the user's ".py".
    assert fixed.words == 5  # Counted in "four the engine .py file".


def test_this_week_starts_on_monday_and_today_counts_only_today() -> None:
    monday = NOW - timedelta(days=4)
    sunday = NOW - timedelta(days=5)
    numbers = counted(
        dictation("a", "one two three"),
        dictation("b", "four five", monday),
        dictation("c", "six seven eight nine", sunday),
    ).numbers(TODAY)
    assert (numbers.today, numbers.today_dictations, numbers.week, numbers.total) == (3, 1, 5, 9)
    assert numbers.first_day == (sunday.astimezone().date())


def test_today_is_zero_not_hidden_when_only_older_dictations_exist() -> None:
    numbers = counted(dictation("a", "one two", NOW - timedelta(days=2))).numbers(TODAY)
    assert (numbers.today, numbers.total) == (0, 2)


def test_a_new_day_moves_todays_words_out_of_today_with_no_read() -> None:
    sums = counted(dictation("a", "one two three"))
    assert sums.numbers(TODAY).today == 3
    tomorrow = sums.numbers(TODAY + timedelta(days=1))
    assert (tomorrow.today, tomorrow.week) == (0, 3)  # Saturday is still this week.
    assert sums.numbers(TODAY + timedelta(days=3)).week == 0  # Monday starts a new week.


def test_the_speaking_speed_is_the_median_of_the_newest_twenty() -> None:
    older = [dictation(f"o{n}", "one two", NOW - timedelta(days=1, minutes=n), seconds=60.0) for n in range(30)]
    newer = [dictation(f"n{n}", "one two three", NOW - timedelta(minutes=n), seconds=1.5) for n in range(20)]
    assert counted(*newer, *older).numbers(TODAY).speaking_wpm == 120.0
    assert counted(dictation("a", "words", seconds=0.5)).numbers(TODAY).speaking_wpm is None


def test_the_time_spoken_is_summed_for_time_saved() -> None:
    spoken = counted(dictation("a", "one two", seconds=30.0), dictation("b", "three", seconds=90.0))
    assert spoken.numbers(TODAY).spoken_min == 2.0


def test_top_apps_are_the_five_with_most_words_keyed_by_bundle_id() -> None:
    apps = [(f"App {n}", f"com.example.app{n}", n + 1) for n in range(7)]
    made = [
        dictation(f"{name}-{k}", "word " * words, app={"name": name, "bundle_id": bundle})
        for name, bundle, words in apps
        for k in range(2)
    ]
    renamed = dictation("r", "word", app={"name": "App 6 renamed", "bundle_id": "com.example.app6"})
    top = counted(*made, renamed).numbers(TODAY).apps
    expected = [("App 6 renamed", 15), ("App 5", 12), ("App 4", 10), ("App 3", 8), ("App 2", 6)]
    assert [(a.name, a.words) for a in top] == expected
    assert len(top) == home.TOP_APPS


def test_adding_one_dictation_does_not_walk_the_tallies() -> None:
    sums = counted(*(dictation(f"d{n}", "one two", NOW - timedelta(minutes=n), seconds=1.0) for n in range(200)))
    before = (sums.total, sums.dictations, len(sums.speeds))
    found = tally(dictation("x", "three more words", seconds=1.0))
    assert found is not None
    sums.add(found)
    assert (sums.total, sums.dictations, len(sums.speeds)) == (before[0] + 3, before[1] + 1, home.SPEED_RECENT)


@pytest.mark.parametrize(
    ("minutes", "shown", "spoken"),
    [
        (0.2, Duration("<1", "min"), "under 1 minute"),
        (45, Duration("45", "min"), "about 45 minutes"),
        (60, Duration("1", "hour"), "about 1 hour"),
        (90, Duration("1.5", "hours"), "about 1.5 hours"),
        (16 * 60 + 10, Duration("16", "hours"), "about 16 hours"),
    ],
)
def test_the_time_saved_splits_into_a_value_and_a_unit(minutes: float, shown: Duration, spoken: str) -> None:
    assert duration(minutes) == shown
    assert shown.spoken == spoken


def test_the_read_maps_a_temporary_history_to_tallies(tmp_path: Path) -> None:
    reader = write_records(
        tmp_path,
        [
            record("a", "one two three", seconds=1.2),
            record("b", "not delivered at all", outcome="failed"),
            record("c", "", outcome="empty"),
        ],
    )
    start = 0
    reader.add_correction(Correction("a", start, start + 3, "one", "1"))
    read = read_tallies(reader)
    assert [(t.words, t.fixes) for t in read.tallies] == [(3, 1)]
    assert read.problems == ()


def test_the_model_says_empty_unreadable_or_numbers(tmp_path: Path) -> None:
    model = HomeModel()
    assert model.state is State.LOADING
    model.loaded(Read())
    assert model.state is State.EMPTY
    model.loaded(Read(problems=("line 3",)))
    assert model.state is State.UNREADABLE
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / store.DB_FILE).write_bytes(b"not a database" * 512)
    model.loaded(read_tallies(Reader(bad, support.TEST_KEY)))
    assert model.state is State.UNREADABLE
    assert HomeModel(locked=True).state is State.LOCKED


def test_a_dictation_adds_one_tally_once_read_and_none_before() -> None:
    model = HomeModel()
    # Before the first read, nothing is added, because the read will include it.
    assert not model.dictated(dictation("a", "one two"))
    model.loaded(Read())
    assert model.dictated(dictation("b", "three more words"))
    assert (model.state, model.numbers(TODAY).total) == (State.NUMBERS, 3)
    assert not model.dictated(dictation("c", "", outcome="empty"))


def test_a_read_that_fails_keeps_the_last_numbers() -> None:
    model = HomeModel()
    model.loaded(Read(tuple(t for t in [tally(dictation("a", "one two"))] if t is not None)))
    model.failed()
    assert (model.state, model.numbers(TODAY).total) == (State.NUMBERS, 2)
    fresh = HomeModel()
    fresh.failed()
    assert fresh.state is State.UNREADABLE


@dataclass
class Later:
    jobs: list[tuple[Callable[[], object], Callable[[object], None]]] = field(default_factory=list)

    def __call__(self, work: Callable[[], object], done: Callable[[object], None]) -> None:
        self.jobs.append((work, done))

    def run_all(self) -> None:
        while self.jobs:
            work, done = self.jobs.pop(0)
            try:
                result = work()
            except Exception as error:  # Pass the exception on, as the real worker does.
                result = error
            done(result)


@dataclass
class CountedReader:
    reader: Reader
    reads: int = 0

    def dictations(self) -> Any:
        self.reads += 1
        return self.reader.dictations()

    def corrections(self) -> Any:
        return self.reader.corrections()


@dataclass
class Stand:
    page: HomePage
    shell: Shell
    jobs: Later
    writer: support.QueueWriter
    live: settings.Live[settings.Settings]
    settings_file: Path
    entered: list[str]
    today: list[date]


def stand(
    folder: Path, records: list[dict[str, Any]] | None = None, *, locked: bool = False, reader: Any = None
) -> Stand:
    jobs, writer = Later(), support.QueueWriter()
    settings_file = folder / "settings.toml"
    store = settings.SettingsFile(settings_file, writer.submit)
    entered: list[str] = []
    today = [TODAY]
    if reader is None and not locked:
        reader = write_records(folder, records if records is not None else [record("a", "one two three", seconds=1.2)])
    parts = home.Parts(
        reader=reader,
        run=jobs,
        settings=store,
        key=keys.name_of("right_option"),
        locked=locked,
        enter_key=lambda: entered.append("restore window"),
        today=lambda: today[0],
        icon=lambda _bundle: None,
    )
    shell = Shell({HOME.name: home.factory(parts)}, Actions(lambda: "", lambda: ""))
    shell.prepare(HOME.name)
    page = shell.page()
    assert isinstance(page, HomePage)
    return Stand(page, shell, jobs, writer, store.live, settings_file, entered, today)


def shown_state(page: HomePage) -> list[State]:
    return [name for name, view in page.states.items() if not view.isHidden()]


def test_the_first_read_shows_loading_bars_only_after_the_delay_then_the_numbers(tmp_path: Path) -> None:
    s = stand(tmp_path)
    assert s.page.model.state is State.LOADING
    assert shown_state(s.page) == []  # A quick read never flashes the bars.
    s.page._waited()
    assert shown_state(s.page) == [State.NUMBERS]
    assert s.page.tiles[home.TODAY].view.accessibilityLabel() == "Today, loading"
    s.jobs.run_all()
    assert shown_state(s.page) == [State.NUMBERS]
    labels = [str(t.view.accessibilityLabel()) for t in s.page.tiles.values()]
    assert labels == [
        "Today, 3 words, across 1 dictation",
        "This week, 3 words, since Monday",
        "All time, 3 words, since 27 Nov",
        "Time saved, under 1 minute",
        "Speaking speed, 150 words per minute, 3.8 times your typing",
        "Dictionary fixes, 0, times your dictionary stepped in",
    ]
    assert str(s.page.app_rows[0].view.accessibilityLabel()) == "Slack, 3 words"
    assert [r.view.isHidden() for r in s.page.app_rows] == [False, True, True, True, True]
    s.shell.close()


def test_an_empty_history_says_how_to_start_and_names_the_key(tmp_path: Path) -> None:
    s = stand(tmp_path, [])
    s.jobs.run_all()
    assert shown_state(s.page) == [State.EMPTY]
    words = [str(v.stringValue()) for v in s.page.states[State.EMPTY].arrangedSubviews()[1:]]
    assert words == ["No dictations yet", "Hold Right ⌥ in any app and speak. Your numbers show here."]
    s.shell.close()


def test_a_locked_history_offers_the_recovery_key_and_reads_nothing(tmp_path: Path) -> None:
    s = stand(tmp_path, locked=True)
    assert shown_state(s.page) == [State.LOCKED]
    assert not s.jobs.jobs
    button = s.page.states[State.LOCKED].arrangedSubviews()[-1]
    assert str(button.title()) == home.ENTER_KEY
    button.performClick_(None)
    assert s.entered == ["restore window"]
    s.shell.close()


def test_a_day_with_no_words_shows_zero_and_says_where_they_go(tmp_path: Path) -> None:
    s = stand(tmp_path, [record("a", "one two", NOW - timedelta(days=2))])
    s.jobs.run_all()
    today = s.page.tiles[home.TODAY]
    assert (str(today.value.stringValue()), str(today.footnote.stringValue())) == ("0", home.NOTHING_TODAY)
    s.shell.close()


def test_a_speaking_speed_with_too_little_recorded_says_not_enough_yet(tmp_path: Path) -> None:
    s = stand(tmp_path, [record("a", "one two three", seconds=0.5)])
    s.jobs.run_all()
    speed = s.page.tiles[home.SPEAKING_SPEED]
    assert (str(speed.value.stringValue()), str(speed.footnote.stringValue())) == (
        home.NOT_ENOUGH,
        home.NOT_ENOUGH_LINE,
    )
    s.shell.close()


def test_a_dictation_while_shown_adds_one_tally_and_reads_no_file(tmp_path: Path) -> None:
    counted_reader = CountedReader(write_records(tmp_path, [record("a", "one two")]))
    s = stand(tmp_path, reader=counted_reader)
    s.jobs.run_all()
    assert counted_reader.reads == 1
    s.page.dictated(dictation("x", "three more words"))
    assert s.page.tiles[home.ALL_TIME].value.stringValue() == "5"
    assert not s.jobs.jobs
    assert counted_reader.reads == 1  # No new read. One tally is added on the main thread.
    s.shell.close()


def test_a_new_day_moves_todays_words_out_of_today(tmp_path: Path) -> None:
    s = stand(tmp_path)
    s.jobs.run_all()
    assert s.page.tiles[home.TODAY].value.stringValue() == "3"
    s.today[0] = TODAY + timedelta(days=1)
    center = AppKit.NSNotificationCenter.defaultCenter()
    center.postNotificationName_object_(AppKit.NSCalendarDayChangedNotification, None)
    assert s.page.tiles[home.TODAY].value.stringValue() == "0"
    assert not s.jobs.jobs  # No read is queued.
    s.shell.close()


def test_the_stepper_writes_the_typing_speed_where_settings_reads_it(tmp_path: Path) -> None:
    s = stand(tmp_path)
    s.jobs.run_all()
    s.page.stepper.setIntegerValue_(45)
    s.page.target.stepped_(s.page.stepper)
    assert s.page.field.stringValue() == "45"  # Shown at once.
    assert s.live.get().typing_wpm == 40.0  # Set only once the write lands.
    s.writer.run()
    assert s.live.get().typing_wpm == 45.0
    in_file = settings_page.read_files(s.settings_file).settings
    assert in_file is not None
    assert in_file.typing_wpm == 45.0  # This is what Settings' stepper shows.
    assert s.page.tiles[home.TIME_SAVED].view.accessibilityLabel() == "Time saved, under 1 minute"
    s.shell.close()


def test_a_burst_of_clicks_writes_twice_and_ends_on_the_last_value(tmp_path: Path) -> None:
    s = stand(tmp_path)
    s.jobs.run_all()
    for wpm in (45, 50, 55, 60):
        s.page.typing.set(wpm)
    assert len(s.writer.jobs) == 1  # The other clicks wait for it.
    s.writer.run()
    assert len(s.writer.jobs) == 0
    assert s.live.get().typing_wpm == 60.0
    assert settings.parse(s.settings_file.read_text()).typing_wpm == 60.0
    s.shell.close()


def test_the_typing_range_is_settings_and_widens_for_a_larger_file_value(tmp_path: Path) -> None:
    s = stand(tmp_path)
    assert s.page.typing.range == (settings_page.TYPING.minimum, settings_page.TYPING.maximum)
    s.page.typing.set(1000)
    assert s.page.typing.shown == settings_page.TYPING.maximum
    s.live.set(settings.Settings(typing_wpm=200.0))
    s.page.shown(focus=False)
    assert s.page.typing.range == (settings_page.TYPING.minimum, 200.0)
    assert str(s.page.field.accessibilityLabel()) == home.TYPING_LABEL
    s.shell.close()


def test_no_latency_and_no_em_dash_anywhere_on_home() -> None:
    strings = [v for k, v in vars(home).items() if k.isupper() and isinstance(v, str)]
    assert strings
    assert not [s for s in strings if " ms" in s or "latency" in s.lower() or "—" in s]


def test_every_tile_and_the_stepper_fit_at_the_minimum_window(tmp_path: Path) -> None:
    s = stand(tmp_path, [record("a", "word " * 48302, seconds=600.0)])
    s.jobs.run_all()
    s.shell.window.setContentSize_(ui_window.WINDOW_MIN)
    split = s.shell.window.contentViewController().splitView()
    split.setPosition_ofDividerAtIndex_(ui_window.SIDEBAR_MAX_PT, 0)
    s.shell.window.contentView().layoutSubtreeIfNeeded()
    assert s.shell.content_view.frame().size.width >= ui_window.CONTENT_MIN_PT - 1
    for tile in s.page.tiles.values():
        inside = tile.view.frame().size.width - 2 * ui_design.SPACE_L
        for part in (tile.caption, tile.value, tile.unit, tile.footnote):
            if not part.isHidden() and part is not tile.footnote:
                assert part.intrinsicContentSize().width <= part.frame().size.width + 1, part.stringValue()
        if tile.accessory is not None:
            assert tile.accessory.fittingSize().width <= inside + 0.5
    s.shell.close()


def test_the_subtitle_is_the_live_status_and_ready_names_the_key(tmp_path: Path) -> None:
    s = stand(tmp_path)
    s.jobs.run_all()
    s.shell.set_status(ui_window.Status.LOADING)
    assert (s.shell.window.title(), s.shell.window.subtitle()) == ("Home", "Loading the speech model…")
    s.shell.set_status(ui_window.Status.READY)
    assert s.shell.window.subtitle() == "Ready. Hold Right ⌥ to dictate."
    s.shell.close()
    empty = stand(tmp_path / "empty", [])
    empty.jobs.run_all()
    empty.shell.set_status(ui_window.Status.READY)
    assert empty.shell.window.subtitle() == "Ready"  # The page says how to start.
    empty.shell.close()
    locked = stand(tmp_path / "locked", locked=True)
    locked.shell.set_status(ui_window.Status.RECOVERY)
    assert locked.shell.window.subtitle() == "History locked"
    locked.shell.close()


def test_hiding_and_showing_the_sidebar_leaves_the_window_where_it_was(tmp_path: Path) -> None:
    shell = stand(tmp_path).shell
    window, split = shell.window, shell._split
    window.setFrame_display_(((648.0, 0.0), (880.0, 1084.0)), False)
    frame = window.frame()
    for _ in range(4):
        split.toggleSidebar_(None)
        AppKit.NSRunLoop.currentRunLoop().runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.5))
    assert window.frame() == frame
