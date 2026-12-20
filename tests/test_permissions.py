from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from secretarybird.macos import grants
from secretarybird.macos.grants import Grant, MicrophoneAccess
from secretarybird.ui import permissions as ui_permissions
from secretarybird.ui.permissions import CardState, Do, GrantModel, GrantState, Read, Reader, Reads, RowTone
from tests import support

if TYPE_CHECKING:
    from collections.abc import Callable

_files = support.only_tmp_files
APP = Path("/Applications/Secretarybird.app")
BUNDLE = "local.secretarybird"
MAIN_BUDGET_MS = 8.0  # No UI callback on the main thread may run longer.
TIMED_RUNS = 50
WORKER_WAIT_S = 2.0


@pytest.fixture(autouse=True)
def no_real_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test at once if it makes a real request, opens a Settings pane or runs a command."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a test reached macOS")

    for name in (
        "request_accessibility",
        "request_input_monitoring",
        "request_microphone",
        "request_system_audio",
        "open_settings",
    ):
        monkeypatch.setattr(grants, name, refuse)


@dataclass
class Clicks:
    """Stand-in actions that record every call in order and hold the microphone answers for the test."""

    calls: list[tuple[str, object]] = field(default_factory=list)
    answers: list[Callable[[bool], None]] = field(default_factory=list)
    relaunch_answer: str = ""
    with_set_up: bool = False

    def actions(self) -> ui_permissions.Actions:
        return ui_permissions.Actions(
            request=self.request,
            open_settings=lambda grant: self.calls.append(("settings", grant)),
            relaunch=lambda: (self.calls.append(("relaunch", None)), self.relaunch_answer)[1],
            copy=lambda text: self.calls.append(("copy", text)),
            remember=lambda seen: self.calls.append(("remember", seen)),
            set_up=(lambda grant: self.calls.append(("set up", grant))) if self.with_set_up else None,
        )

    def request(self, grant: Grant, answered: Callable[[bool], None]) -> None:
        self.calls.append(("request", grant))
        self.answers.append(answered)


def all_reads(**reads: Read) -> dict[Grant, Read]:
    by_name = {"microphone": Grant.MICROPHONE, "accessibility": Grant.ACCESSIBILITY, "input": Grant.INPUT_MONITORING}
    return {by_name[name]: read for name, read in reads.items()}


ALL_OFF = all_reads(microphone=Read.OFF, accessibility=Read.OFF, input=Read.OFF)
ALL_ON = all_reads(microphone=Read.ON, accessibility=Read.ON, input=Read.ON)


def made(clicks: Clicks, found: dict[Grant, Read] | None = None, **kwargs: Any) -> GrantModel:
    model = GrantModel(clicks.actions(), app_path=APP, bundle_id=BUNDLE, **kwargs)
    model.apply(ALL_OFF if found is None else found)
    clicks.calls[:] = [call for call in clicks.calls if call[0] != "remember"]
    return model


def test_the_rows_come_in_the_order_onboarding_asks_and_keep_input_monitoring() -> None:
    assert ui_permissions.ROWS == (Grant.MICROPHONE, Grant.ACCESSIBILITY, Grant.INPUT_MONITORING)
    model = made(Clicks())
    assert [row.name for row in model.rows_now()] == ["Microphone", "Accessibility", "Input Monitoring"]


@pytest.mark.parametrize(
    ("found", "first"),
    [
        (ALL_OFF, Grant.MICROPHONE),
        (all_reads(microphone=Read.ON, accessibility=Read.OFF, input=Read.OFF), Grant.ACCESSIBILITY),
        (ALL_ON, None),
    ],
)
def test_only_the_first_card_with_a_button_has_the_prominent_one(found: dict[Grant, Read], first: Grant | None) -> None:
    shown = ui_permissions.cards(made(Clicks(), found))
    assert [c.grant for c in shown if c.prominent] == ([] if first is None else [first])
    assert sum(c.prominent for c in shown) <= 1
    assert all(c.button for c in shown if c.prominent)


def test_a_waiting_card_hands_the_prominent_button_on() -> None:
    clicks = Clicks()
    model = made(clicks)
    model.click(Grant.MICROPHONE)  # Once asked, the card waits for the answer and shows no button.
    shown = ui_permissions.cards(model)
    assert [(c.state, c.prominent) for c in shown][:2] == [
        (CardState.WAITING, False),
        (CardState.OFF, True),
    ]


def test_each_row_has_a_why_line_and_input_monitoring_says_it_never_records_what_you_type() -> None:
    model = made(Clicks())
    assert model.row(Grant.MICROPHONE).why == "Hears you while you hold Right ⌥, and a moment after."
    assert model.row(Grant.ACCESSIBILITY).why == "Pastes your words where the cursor is."
    assert model.row(Grant.INPUT_MONITORING).why == "Notices Right ⌥ in other apps. Never records your typing."
    other = made(Clicks(), key="Fn")
    assert other.row(Grant.MICROPHONE).why == "Hears you while you hold Fn, and a moment after."  # The key changed.


def test_before_the_first_read_a_row_says_checking_and_offers_nothing() -> None:
    model = GrantModel(Clicks().actions())
    row = model.row(Grant.ACCESSIBILITY)
    assert (row.state, row.status, row.kind, row.button) == (GrantState.UNKNOWN, "Checking…", RowTone.NEUTRAL, None)


def test_a_grant_is_requested_on_the_first_click_and_its_settings_pane_opens_after() -> None:
    clicks = Clicks()
    model = made(clicks)
    assert model.row(Grant.ACCESSIBILITY).button is Do.SET_UP
    model.click(Grant.ACCESSIBILITY)
    row = model.row(Grant.ACCESSIBILITY)
    assert (row.state, row.status, row.button) == (
        GrantState.ASKED,
        "Asked. Turn it on in System Settings",
        Do.OPEN_SETTINGS,
    )
    model.click(Grant.ACCESSIBILITY)
    model.click(Grant.ACCESSIBILITY)
    assert clicks.calls == [
        ("request", Grant.ACCESSIBILITY),
        ("settings", Grant.ACCESSIBILITY),
        ("settings", Grant.ACCESSIBILITY),
    ]


def test_with_onboarding_given_set_up_opens_that_grants_screen() -> None:
    clicks = Clicks(with_set_up=True)
    model = made(clicks)
    model.click(Grant.INPUT_MONITORING)
    model.apply(all_reads(microphone=Read.DENIED))
    model.click(Grant.MICROPHONE)
    assert clicks.calls == [("set up", Grant.INPUT_MONITORING), ("set up", Grant.MICROPHONE)]


def test_a_granted_row_says_so_and_has_no_button() -> None:
    clicks = Clicks()
    model = made(clicks, ALL_ON)
    for grant in ui_permissions.ROWS:
        row = model.row(grant)
        assert (row.status, row.kind, row.button) == ("On", RowTone.OK, None)
        model.click(grant)
    assert clicks.calls == []
    assert not model.missing()


def test_the_rows_follow_the_reads_and_say_when_something_changed() -> None:
    model = made(Clicks())
    assert model.state(Grant.MICROPHONE) is GrantState.OFF
    assert model.apply(ALL_OFF) is False
    assert model.apply(all_reads(microphone=Read.ON)) is True
    assert model.state(Grant.MICROPHONE) is GrantState.ON


def test_a_grant_that_cannot_be_read_says_to_check_in_settings() -> None:
    clicks = Clicks()
    model = made(clicks, {**ALL_ON, Grant.MICROPHONE: Read.UNKNOWN})
    row = model.row(Grant.MICROPHONE)
    assert (row.state, row.status, row.kind, row.button) == (
        GrantState.UNKNOWN,
        "Check in System Settings",
        RowTone.NEUTRAL,
        Do.OPEN_SETTINGS,
    )
    model.click(Grant.MICROPHONE)
    assert clicks.calls == [("settings", Grant.MICROPHONE)]


def test_input_monitoring_turned_on_after_the_start_asks_for_a_relaunch_and_accessibility_does_not() -> None:
    clicks = Clicks(relaunch_answer="relaunch refused: 3 relaunches in the last 600 s (limit 3)")
    model = made(clicks, off_at_start=frozenset({Grant.INPUT_MONITORING, Grant.ACCESSIBILITY}))
    model.apply(ALL_ON)
    row = model.row(Grant.INPUT_MONITORING)
    assert (row.status, row.kind, row.button) == ("On. Relaunch to use it", RowTone.PENDING, Do.RELAUNCH)
    assert model.row(Grant.ACCESSIBILITY).status == "On"  # It applies at once.
    assert model.missing()  # The badge stays until the relaunch.
    model.click(Grant.INPUT_MONITORING)
    assert clicks.calls[-1] == ("relaunch", None)
    assert model.note == clicks.relaunch_answer


def test_input_monitoring_seen_off_in_this_run_needs_a_relaunch_too() -> None:
    model = made(Clicks(), ALL_ON)
    model.apply(all_reads(input=Read.OFF))
    model.apply(all_reads(input=Read.ON))
    assert model.needs_relaunch(Grant.INPUT_MONITORING)


def test_a_grant_seen_on_is_remembered_once_by_its_state_json_name() -> None:
    clicks = Clicks()
    model = made(clicks)
    model.apply(all_reads(accessibility=Read.ON))
    model.apply(all_reads(accessibility=Read.ON, microphone=Read.ON))
    model.apply(all_reads(accessibility=Read.ON))
    assert clicks.calls == [("remember", ("accessibility",)), ("remember", ("microphone", "accessibility"))]


def test_seen_on_names_from_state_json_this_version_does_not_know_are_left_out() -> None:
    assert ui_permissions.seen_from_keys(["accessibility", "screen_recording", "input_monitoring"]) == {
        Grant.ACCESSIBILITY,
        Grant.INPUT_MONITORING,
    }


def test_a_grant_seen_on_before_but_off_now_is_out_of_date_and_shows_its_recovery() -> None:
    clicks = Clicks()
    model = made(clicks, seen_on={Grant.ACCESSIBILITY})
    row = model.row(Grant.ACCESSIBILITY)
    assert (row.status, row.kind, row.button) == ("Off (System Settings may still show it on)", RowTone.SIGNAL, Do.FIX)
    recovery = model.recovery()
    assert recovery is not None
    assert recovery.grant is Grant.ACCESSIBILITY
    assert recovery.lines[0].heading == "On, but not working?"
    assert recovery.lines[0].bold  # When the grant is out of date, this line comes first, in bold.
    assert recovery.command == "tccutil reset Accessibility local.secretarybird"
    model.click(Grant.ACCESSIBILITY)
    assert clicks.calls == [("settings", Grant.ACCESSIBILITY)]
    assert model.focus is Grant.ACCESSIBILITY


def test_fix_with_onboarding_given_opens_its_screen() -> None:
    clicks = Clicks(with_set_up=True)
    model = made(clicks, seen_on={Grant.INPUT_MONITORING})
    model.click(Grant.INPUT_MONITORING)
    assert clicks.calls == [("set up", Grant.INPUT_MONITORING)]


def test_a_revoke_shows_at_the_next_read() -> None:
    model = made(Clicks(), ALL_ON)
    model.apply(all_reads(accessibility=Read.OFF, microphone=Read.DENIED))
    assert model.out_of_date(Grant.ACCESSIBILITY)
    assert model.state(Grant.MICROPHONE) is GrantState.DENIED
    assert model.row(Grant.MICROPHONE).status == "Off in System Settings"
    assert model.missing()


@pytest.mark.parametrize(
    ("access", "read"),
    [
        (MicrophoneAccess.GRANTED, Read.ON),
        (MicrophoneAccess.NOT_ASKED, Read.OFF),
        (MicrophoneAccess.DENIED, Read.DENIED),
        (MicrophoneAccess.RESTRICTED, Read.DENIED),
        (None, Read.UNKNOWN),
    ],
)
def test_the_microphone_read_maps_each_status(access: MicrophoneAccess | None, read: Read) -> None:
    assert ui_permissions.from_access(access) is read


def test_the_microphone_answer_shows_at_once_from_the_request_completion() -> None:
    clicks = Clicks()
    model = made(clicks)
    model.click(Grant.MICROPHONE)
    row = model.row(Grant.MICROPHONE)
    assert (row.status, row.button) == ("Waiting for your answer", None)
    clicks.answers[0](True)
    assert model.state(Grant.MICROPHONE) is GrantState.ON


def test_a_microphone_denial_opens_settings_since_macos_asks_only_once() -> None:
    clicks = Clicks()
    model = made(clicks)
    model.click(Grant.MICROPHONE)
    clicks.answers[0](False)
    row = model.row(Grant.MICROPHONE)
    assert (row.state, row.status, row.button) == (GrantState.DENIED, "Off in System Settings", Do.OPEN_SETTINGS)
    model.click(Grant.MICROPHONE)
    assert clicks.calls == [("request", Grant.MICROPHONE), ("settings", Grant.MICROPHONE)]


def test_no_answer_and_still_not_asked_means_not_in_the_list_and_ask_again_asks_again() -> None:
    clicks, clock = Clicks(), support.Clock(100.0)
    model = made(clicks, clock=clock)
    model.click(Grant.MICROPHONE)
    model.tick()  # The page redraws after the click, and the row now waits.
    clock.now += ui_permissions.MIC_ANSWER_WAIT_S - 0.1
    assert model.tick() is False
    clock.now += 0.1
    assert model.tick() is True
    row = model.row(Grant.MICROPHONE)
    assert (row.status, row.kind, row.button) == ("Not in the list", RowTone.SIGNAL, Do.ASK_AGAIN)
    recovery = model.recovery()
    assert recovery is not None
    assert recovery.lines[0].text == "macOS adds Secretarybird only when it asks. Click Ask Again."
    assert recovery.lines[1].text == "Run this in Terminal, then click Ask Again:"
    assert recovery.command == "tccutil reset Microphone local.secretarybird"
    model.click(Grant.MICROPHONE)
    assert clicks.calls == [("request", Grant.MICROPHONE), ("request", Grant.MICROPHONE)]
    assert model.row(Grant.MICROPHONE).status == "Waiting for your answer"


def test_no_recovery_shows_while_nothing_needs_one() -> None:
    assert made(Clicks()).recovery() is None
    assert made(Clicks(), ALL_ON).recovery() is None


def test_coming_back_with_an_asked_grant_still_off_shows_its_recovery_at_once() -> None:
    clicks = Clicks()
    model = made(clicks)
    model.click(Grant.INPUT_MONITORING)
    model.became_active()
    recovery = model.recovery()
    assert recovery is not None
    assert recovery.grant is Grant.INPUT_MONITORING
    assert recovery.command == "tccutil reset ListenEvent local.secretarybird"
    assert not recovery.lines[0].bold  # When not out of date, the line is there but not first in bold.
    model.apply(all_reads(input=Read.ON))
    assert model.recovery() is None
    assert model.focus is None


def test_the_add_step_always_shows_the_path_and_copy_path_copies_it() -> None:
    clicks = Clicks()
    model = made(clicks, ALL_ON)
    step = model.add_step()
    assert "click +, press ⇧⌘G, paste the path" in step.text
    assert "Drag the app icon" in step.text
    assert step.path == str(APP)
    model.copy_path()
    assert clicks.calls == [("copy", str(APP))]
    assert model.note == ui_permissions.PATH_COPIED


def test_unbundled_there_is_no_path_to_add_and_no_command_to_copy() -> None:
    clicks = Clicks()
    model = GrantModel(clicks.actions(), seen_on={Grant.ACCESSIBILITY})
    model.apply(ALL_OFF)
    assert model.add_step() == ui_permissions.AddStep(ui_permissions.ADD_STEP_UNBUNDLED, "")
    recovery = model.recovery()
    assert recovery is not None
    assert recovery.command == ""
    model.copy_path()
    model.copy_command()
    assert [call for call in clicks.calls if call[0] == "copy"] == []


def test_copy_command_copies_the_command_and_never_runs_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a command was run")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    clicks = Clicks()
    model = made(clicks, seen_on={Grant.ACCESSIBILITY})
    model.copy_command()
    assert clicks.calls == [("copy", "tccutil reset Accessibility local.secretarybird")]
    assert model.note == ui_permissions.COMMAND_COPIED


def test_the_real_request_asks_the_matching_macos_helper_and_passes_the_microphone_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[str] = []
    monkeypatch.setattr(grants, "request_accessibility", lambda: called.append("accessibility"))
    monkeypatch.setattr(grants, "request_input_monitoring", lambda: called.append("input monitoring"))
    monkeypatch.setattr(grants, "say_microphone_answer", lambda granted: called.append(f"said {granted}"))

    def microphone(*, answered: Callable[[bool], None]) -> None:
        called.append("microphone")
        answered(True)

    monkeypatch.setattr(grants, "request_microphone", microphone)
    answers: list[bool] = []
    for grant in ui_permissions.ROWS:
        ui_permissions.request(grant, answers.append)
    assert called == ["microphone", "said True", "accessibility", "input monitoring"]
    assert answers == [True]


@dataclass
class Queue:
    """A main queue that holds its work until the test runs it."""

    work: list[Callable[[], None]] = field(default_factory=list)

    def __call__(self, work: Callable[[], None]) -> None:
        self.work.append(work)

    def drain(self) -> None:
        while self.work:
            self.work.pop(0)()


def stand_in_reads(counts: dict[str, int]) -> Reads:
    def counted(name: str, value: Any) -> Callable[[], Any]:
        def read() -> Any:
            counts[name] = counts.get(name, 0) + 1
            return value

        return read

    return Reads(
        accessibility=counted("accessibility", True),
        input_monitoring=counted("input", False),
        microphone=counted("microphone", MicrophoneAccess.DENIED),
    )


def test_one_read_at_a_time_and_its_result_comes_through_the_main_queue() -> None:
    queue, delivered, counts = Queue(), [], {}
    started: list[Callable[[], None]] = []
    reader = Reader(stand_in_reads(counts), queue, delivered.append, clock=support.Clock(100.0), start=started.append)
    assert reader.refresh() is True
    assert reader.refresh() is False  # One read is already in flight.
    started[0]()
    assert delivered == []  # Not yet, because the result comes on the main thread.
    queue.drain()
    assert delivered == [
        {Grant.ACCESSIBILITY: Read.ON, Grant.INPUT_MONITORING: Read.OFF, Grant.MICROPHONE: Read.DENIED}
    ]
    assert reader.busy is False
    assert len(started) == 1


def test_the_microphone_fresh_read_joins_at_most_every_mic_fresh_poll_s_unless_asked() -> None:
    queue, delivered, counts, clock = Queue(), [], {}, support.Clock(100.0)

    def run_now(work: Callable[[], None]) -> None:
        work()

    reader = Reader(stand_in_reads(counts), queue, delivered.append, clock=clock, start=run_now)
    for _ in range(4):  # Four polls in 1.5 s. Only the first reads the microphone.
        reader.refresh()
        queue.drain()
        clock.now += ui_permissions.GRANT_POLL_S
    assert (counts["accessibility"], counts["microphone"]) == (4, 1)
    clock.now += ui_permissions.MIC_FRESH_POLL_S
    reader.refresh()
    queue.drain()
    reader.refresh(microphone=True)  # The app became active, so read it now.
    queue.drain()
    assert counts["microphone"] == 3
    assert Grant.MICROPHONE not in delivered[1]


def test_a_read_that_raises_reads_as_unknown() -> None:
    def broken() -> Any:
        raise OSError("no tccd")

    reads = Reads(accessibility=broken, input_monitoring=broken, microphone=broken)
    found = ui_permissions.read_all(reads, microphone=True)
    assert set(found.values()) == {Read.UNKNOWN}


def test_no_grant_read_runs_or_starts_a_process_on_the_main_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    main, threads, processes = threading.main_thread(), [], []

    def popen(*_args: object, **_kwargs: object) -> None:
        processes.append(threading.current_thread())
        raise OSError("no process in a test")

    def mark(value: Any) -> Callable[[], Any]:
        def read() -> Any:
            threads.append(threading.current_thread())
            return value

        return read

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(grants, "microphone_access_here", mark(MicrophoneAccess.GRANTED))
    queue, delivered = Queue(), []
    reads = Reads(accessibility=mark(True), input_monitoring=mark(True))
    reader = Reader(reads, queue, delivered.append)  # The real microphone read, whose fresh read starts a process.
    reader.refresh(microphone=True)
    deadline = time.monotonic() + WORKER_WAIT_S
    while not queue.work and time.monotonic() < deadline:
        time.sleep(0.01)
    queue.drain()
    assert processes, "the fresh microphone read did not try to start its process"
    assert all(thread is not main for thread in [*threads, *processes])
    assert delivered == [dict.fromkeys(ui_permissions.ROWS[1:], Read.ON) | {Grant.MICROPHONE: Read.ON}]


def test_the_main_thread_work_stays_within_the_budget() -> None:
    clicks, clock = Clicks(), support.Clock(100.0)
    model = made(clicks, clock=clock, seen_on={Grant.ACCESSIBILITY})
    started = time.perf_counter()
    for n in range(TIMED_RUNS):
        model.apply(ALL_ON if n % 2 else ALL_OFF)
        model.rows_now()
        model.recovery()
    each_ms = (time.perf_counter() - started) * 1000 / TIMED_RUNS
    assert each_ms < MAIN_BUDGET_MS


def card_of(model: GrantModel, grant: Grant) -> ui_permissions.Card:
    return next(c for c in ui_permissions.cards(model) if c.grant is grant)


def test_every_state_and_button_maps_to_one_card() -> None:
    clicks = Clicks()
    seen: dict[tuple[GrantState, Do | None, bool], set[CardState]] = {}
    models = [
        made(clicks, ALL_OFF),
        made(clicks, ALL_ON),
        made(clicks, all_reads(microphone=Read.DENIED, accessibility=Read.UNKNOWN, input=Read.OFF)),
        made(clicks, ALL_OFF, seen_on={Grant.ACCESSIBILITY}),
        made(clicks, ALL_ON, off_at_start=frozenset({Grant.INPUT_MONITORING})),
        GrantModel(clicks.actions(), app_path=APP, bundle_id=BUNDLE),
        made(clicks, ALL_OFF, unbundled=True),
    ]
    asked = made(clicks, ALL_OFF)
    asked.click(Grant.ACCESSIBILITY)
    asked.apply(all_reads(accessibility=Read.OFF))
    models.append(asked)
    for model in models:
        for row in model.rows_now():
            key = (row.state, row.button, model.unbundled)  # A terminal run's cards say to run the app instead.
            seen.setdefault(key, set()).add(ui_permissions.card(model, row).state)
    assert seen
    assert all(len(states) == 1 for states in seen.values()), seen


@pytest.mark.parametrize(
    ("found", "kw", "grant", "shown"),
    [
        (ALL_ON, {}, Grant.MICROPHONE, (CardState.ON, "Hears you while you hold Right ⌥, and a moment after.", "")),
        (
            ALL_OFF,
            {},
            Grant.MICROPHONE,
            (CardState.OFF, "Hears you while you hold Right ⌥, and a moment after.", "Turn On…"),
        ),
        (
            all_reads(microphone=Read.DENIED, accessibility=Read.ON, input=Read.ON),
            {},
            Grant.MICROPHONE,
            (CardState.OFF, "Hears you while you hold Right ⌥, and a moment after.", "Turn On…"),
        ),
        (
            ALL_ON,
            {"off_at_start": frozenset({Grant.INPUT_MONITORING})},
            Grant.INPUT_MONITORING,
            (CardState.RELAUNCH, "On. Relaunch Secretarybird to start using it.", "Relaunch"),
        ),
        (
            ALL_OFF,
            {"seen_on": {Grant.ACCESSIBILITY}},
            Grant.ACCESSIBILITY,
            (CardState.STALE, ui_permissions.STALE_LINE, "Turn On…"),
        ),
        (ALL_OFF, {"unbundled": True}, Grant.ACCESSIBILITY, (CardState.UNBUNDLED, ui_permissions.UNBUNDLED_LINE, "")),
    ],
)
def test_each_card_states_line_and_button(
    found: dict[Grant, Read], kw: dict[str, Any], grant: Grant, shown: tuple[CardState, str, str]
) -> None:
    card = card_of(made(Clicks(), found, **kw), grant)
    assert (card.state, card.line, card.button) == shown


def test_a_first_read_shows_checking_on_every_card_and_in_the_summary() -> None:
    model = GrantModel(Clicks().actions(), app_path=APP, bundle_id=BUNDLE)
    assert {c.state for c in ui_permissions.cards(model)} == {CardState.CHECKING}
    assert ui_permissions.summary(model).title == "Checking permissions…"


@pytest.mark.parametrize(
    ("found", "kw", "title"),
    [
        (ALL_ON, {}, "All set"),
        (all_reads(microphone=Read.ON, accessibility=Read.OFF, input=Read.ON), {}, "1 of 3 needs you"),
        (ALL_ON, {"off_at_start": frozenset({Grant.INPUT_MONITORING})}, "1 of 3 needs you"),  # A relaunch counts.
        (all_reads(microphone=Read.ON, accessibility=Read.OFF, input=Read.OFF), {}, "2 of 3 need you"),
    ],
)
def test_the_summary_counts_the_cards_that_need_you(found: dict[Grant, Read], kw: dict[str, Any], title: str) -> None:
    assert ui_permissions.summary(made(Clicks(), found, **kw)).title == title


def test_a_grant_asked_for_waits_then_after_thirty_seconds_the_help_opens_and_the_button_returns() -> None:
    clock = support.Clock()
    model = made(Clicks(), clock=clock)
    model.click(Grant.ACCESSIBILITY)
    model.apply(all_reads(accessibility=Read.OFF))
    assert card_of(model, Grant.ACCESSIBILITY).state is CardState.WAITING
    assert not ui_permissions.fold_opens(model)
    clock.now = ui_permissions.WAIT_S
    model.tick()
    assert card_of(model, Grant.ACCESSIBILITY).state is CardState.OFF
    assert ui_permissions.fold_opens(model)
    assert model.row(Grant.ACCESSIBILITY).button is not None  # Onboarding's button never went away.


def test_a_stale_grant_opens_the_help_by_itself() -> None:
    assert ui_permissions.fold_opens(made(Clicks(), ALL_OFF, seen_on={Grant.ACCESSIBILITY}))
    assert not ui_permissions.fold_opens(made(Clicks(), ALL_OFF))


AUDIO_ROWS = ui_permissions.WITH_PAUSE_MEDIA


def audio_model(clicks: Clicks, read: Read, **kwargs: Any) -> GrantModel:
    model = GrantModel(clicks.actions(), app_path=APP, bundle_id=BUNDLE, rows=AUDIO_ROWS, **kwargs)
    model.apply({**ALL_ON, Grant.SYSTEM_AUDIO: read})
    clicks.calls.clear()
    return model


def test_the_system_audio_row_is_there_only_when_pausing_media_is_on() -> None:
    assert ui_permissions.ROWS == (Grant.MICROPHONE, Grant.ACCESSIBILITY, Grant.INPUT_MONITORING)
    assert (*ui_permissions.ROWS, Grant.SYSTEM_AUDIO) == AUDIO_ROWS
    assert Grant.SYSTEM_AUDIO not in made(Clicks()).rows
    assert [row.name for row in audio_model(Clicks(), Read.OFF).rows_now()][-1] == "System Audio Recording"


@pytest.mark.parametrize(
    ("access", "read"),
    [
        (grants.SystemAudioAccess.GRANTED, Read.ON),
        (grants.SystemAudioAccess.DENIED, Read.DENIED),
        (grants.SystemAudioAccess.NOT_ASKED, Read.OFF),
        (None, Read.UNKNOWN),
    ],
)
def test_the_system_audio_read_is_taken_only_when_asked_for(
    access: grants.SystemAudioAccess | None, read: Read
) -> None:
    reads = Reads(accessibility=lambda: True, input_monitoring=lambda: True, system_audio=lambda: access)
    assert ui_permissions.read_all(reads, microphone=False, system_audio=True)[Grant.SYSTEM_AUDIO] is read
    assert Grant.SYSTEM_AUDIO not in ui_permissions.read_all(reads, microphone=False)


def test_a_system_audio_read_that_raises_counts_as_unknown() -> None:
    def broken() -> None:
        raise OSError("no")

    reads = Reads(accessibility=lambda: True, input_monitoring=lambda: True, system_audio=broken)
    assert ui_permissions.read_all(reads, microphone=False, system_audio=True)[Grant.SYSTEM_AUDIO] is Read.UNKNOWN


def test_turning_system_audio_on_asks_for_it_even_where_the_other_grants_open_a_screen() -> None:
    clicks = Clicks(with_set_up=True)
    model = audio_model(clicks, Read.OFF)
    assert model.row(Grant.SYSTEM_AUDIO).button is Do.SET_UP
    model.click(Grant.SYSTEM_AUDIO)
    assert clicks.calls == [("request", Grant.SYSTEM_AUDIO)]  # It has no onboarding screen to set up.
    clicks.calls.clear()
    model.apply({Grant.SYSTEM_AUDIO: Read.OFF})
    model.click(Grant.SYSTEM_AUDIO)
    assert clicks.calls == [("settings", Grant.SYSTEM_AUDIO)]  # Asked once: now its pane.


def test_system_audio_denied_offers_its_pane_and_granted_in_this_run_says_to_relaunch() -> None:
    clicks = Clicks(with_set_up=True)
    model = audio_model(clicks, Read.DENIED)
    row = model.row(Grant.SYSTEM_AUDIO)
    assert (row.button, row.status) == (Do.OPEN_SETTINGS, ui_permissions.DENIED)
    model.click(Grant.SYSTEM_AUDIO)
    assert clicks.calls == [("settings", Grant.SYSTEM_AUDIO)]
    model.apply({Grant.SYSTEM_AUDIO: Read.ON})
    row = model.row(Grant.SYSTEM_AUDIO)
    assert (row.button, row.status) == (Do.RELAUNCH, ui_permissions.RELAUNCH_TO_USE)
    assert "Relaunch" in ui_permissions.WHY[Grant.SYSTEM_AUDIO]


def test_system_audio_that_was_on_at_the_start_needs_no_relaunch() -> None:
    model = audio_model(Clicks(), Read.ON)
    assert model.row(Grant.SYSTEM_AUDIO).status == ui_permissions.ON
    assert not model.needs_relaunch(Grant.SYSTEM_AUDIO)
