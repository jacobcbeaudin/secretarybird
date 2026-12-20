from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

import pytest

from secretarybird.dbkey import Outcome
from secretarybird.macos import grants
from secretarybird.macos.grants import Grant
from secretarybird.model_files import Got, Progress
from secretarybird.ui import onboarding
from secretarybird.ui.onboarding import Flow, Found, Leave, Opens, Screen
from secretarybird.ui.permissions import ROWS, GrantModel, Read
from tests import support
from tests.test_permissions import ALL_OFF, ALL_ON, APP, BUNDLE, Clicks, all_reads

_files = support.only_tmp_files

READS = (Read.ON, Read.OFF, Read.DENIED, Read.UNKNOWN)
OUTCOMES = tuple(Outcome)
ORDER = ("recovery", "microphone", "accessibility", "input_monitoring", "relaunch", "model", "try_it")
OFF = {Read.OFF, Read.DENIED}


@pytest.fixture(autouse=True)
def no_real_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a test reached macOS")

    for name in ("request_accessibility", "request_input_monitoring", "request_microphone", "open_settings"):
        monkeypatch.setattr(grants, name, refuse)


def expected(
    mic: Read,
    ax: Read,
    im: Read,
    outcome: Outcome,
    *,
    recovery: bool,
    practiced: bool,
    skipped: bool,
    login: bool,
    model_missing: bool,
) -> tuple[str, tuple[str, ...], bool]:
    """Return what opens, its screens, and whether the start stops."""
    if outcome is Outcome.CANNOT_OPEN:
        return "settings", (), True  # Settings opens and shows the history's banner.
    if outcome is Outcome.ASK:
        return "restore", (), False  # The start waits for the recovery key, then decides again.
    need = [n for n, r in (("microphone", mic), ("accessibility", ax), ("input_monitoring", im)) if r in OFF]
    if skipped and "accessibility" in need:
        need.remove("accessibility")
    stops = im in OFF
    if stops:
        need.append("relaunch")
    key = ["recovery"] if recovery else []
    model = ["model"] if model_missing else []
    screens: list[str]
    if not practiced and not login:
        screens = [*key, *need, *model, "try_it"]
    elif key or model:
        screens = [*key, *need, *model]
    else:
        screens = []
    if screens:
        return "onboarding", tuple(screens), stops
    if need:
        return "permissions", (), stops
    return "nothing", (), False


def test_every_start_has_exactly_one_defined_opening_and_every_invariant_holds() -> None:
    flags = list(itertools.product((True, False), repeat=5))
    cases = list(itertools.product(itertools.product(READS, repeat=3), OUTCOMES, flags))
    assert len(cases) == 8_192
    seen: set[str] = set()
    for (mic, ax, im), outcome, (recovery, practiced, skipped, login, model_missing) in cases:
        where = (mic, ax, im, outcome, recovery, practiced, skipped, login, model_missing)
        found = Found(
            {Grant.MICROPHONE: mic, Grant.ACCESSIBILITY: ax, Grant.INPUT_MONITORING: im},
            outcome,
            recovery=recovery,
            practiced=practiced,
            skipped_accessibility=skipped,
            login_start=login,
            model_missing=model_missing,
        )
        got = onboarding.at_start(found)
        screens = tuple(str(s) for s in got.screens)
        assert (str(got.opens), screens, got.stops) == expected(
            mic,
            ax,
            im,
            outcome,
            recovery=recovery,
            practiced=practiced,
            skipped=skipped,
            login=login,
            model_missing=model_missing,
        ), where
        seen.add(str(got.opens))
        opened = outcome in {Outcome.OPEN, Outcome.FIRST_RUN}
        missing = {g for g, r in found.reads.items() if r in OFF} - ({Grant.ACCESSIBILITY} if skipped else set())
        if opened and not practiced and not login:  # A first run the user started always ends in Try it.
            assert got.opens is Opens.ONBOARDING, where
            assert got.screens[-1] is Screen.TRY_IT, where
        if opened:  # No missing grant is passed over.
            for grant in missing:
                assert onboarding.SCREEN_OF[grant] in got.screens or got.opens is Opens.PERMISSIONS, where
        if opened:  # The recovery key shows exactly when its rule says, and first.
            assert (Screen.RECOVERY in got.screens) is recovery, where
        if Screen.RECOVERY in got.screens:
            assert got.screens[0] is Screen.RECOVERY, where
        assert got.stops is (im in OFF or outcome is Outcome.CANNOT_OPEN) or outcome is Outcome.ASK, where
        assert (Screen.RELAUNCH in got.screens) is (Screen.INPUT_MONITORING in got.screens), where
        if login and got.opens is Opens.ONBOARDING:  # A login start opens onboarding only for the key or the model.
            assert {Screen.RECOVERY, Screen.MODEL} & set(got.screens), where
        if opened:  # A missing model always has its Download screen.
            assert (Screen.MODEL in got.screens) is model_missing, where
        assert list(screens) == sorted(screens, key=ORDER.index), where  # The fixed order, with no screen twice.
        assert len(set(screens)) == len(screens), where
        if practiced:  # Practice is never asked for twice.
            assert Screen.TRY_IT not in got.screens, where
        if opened and not recovery and (practiced or login) and not missing and not model_missing:  # All set.
            assert got.opens is Opens.NOTHING, where
    assert seen == {str(o) for o in Opens}


@dataclass
class Rig:
    """Build a flow on stand-in clicks, actions and clock."""

    clock: support.Clock = field(default_factory=support.Clock)
    clicks: Clicks = field(default_factory=Clicks)
    calls: list[str] = field(default_factory=list)
    relaunch_answer: str = ""
    ready: bool = True
    voiceover: bool = False
    model: Progress = field(default_factory=Progress)

    def flow(self, screens: tuple[Screen, ...], reads: dict[Grant, Read] | None = None, **kwargs: Any) -> Flow:
        model = GrantModel(self.clicks.actions(), app_path=APP, bundle_id=BUNDLE, clock=self.clock, **kwargs)
        model.apply(ALL_OFF if reads is None else reads)
        actions = onboarding.Actions(
            relaunch=lambda: (self.calls.append("relaunch"), self.relaunch_answer)[1],
            open_textedit=lambda: self.calls.append("textedit"),
            open_app=lambda: self.calls.append("open app"),
            practiced=lambda: self.calls.append("practiced"),
            skipped=lambda: self.calls.append("skipped"),
            download=lambda: self.calls.append("download"),
        )
        return Flow(
            screens,
            model,
            actions,
            ready=lambda: self.ready,
            voiceover=lambda: self.voiceover,
            model=lambda: self.model,
            clock=self.clock,
        )


FIRST_RUN = (
    Screen.RECOVERY,
    Screen.MICROPHONE,
    Screen.ACCESSIBILITY,
    Screen.INPUT_MONITORING,
    Screen.RELAUNCH,
    Screen.TRY_IT,
)


def grant(flow: Flow, rig: Rig, which: Grant, delay_s: float = onboarding.ADVANCE_DELAY_S) -> None:
    """Have the poll read `which` as on, then check the tick shows for `delay_s` before the next screen."""
    assert flow.apply({which: Read.ON})
    rig.clock.ms(delay_s * 1000 - 10)
    flow.tick()
    assert flow.screen is onboarding.SCREEN_OF[which]  # Still showing its tick.
    rig.clock.ms(11)  # Just past it, allowing for float sums.
    assert flow.tick()


def test_a_first_run_walks_every_screen_in_order_moving_on_as_each_grant_comes_on() -> None:
    rig = Rig()
    flow = rig.flow(FIRST_RUN, off_at_start=frozenset(ROWS))
    shown = flow.shown()
    assert shown is not None
    assert (shown.screen, shown.progress, shown.primary, shown.leave) == (
        Screen.MICROPHONE,
        "2 of 6",
        "Allow Microphone",
        Leave.LATER,
    )
    assert [s.text for s in shown.steps] == list(onboarding.MIC_ASK)
    flow.primary()
    assert rig.clicks.calls == [("request", Grant.MICROPHONE)]
    shown = flow.shown()
    assert shown is not None
    assert [s.done for s in shown.steps] == [True, False]
    assert shown.primary == ""  # Waiting for macOS's answer.
    rig.clicks.answers[0](True)
    assert flow.announcement == ""  # The answer goes to the grant model, and the flow sees it at the next apply.
    grant(flow, rig, Grant.MICROPHONE)
    assert flow.screen is Screen.ACCESSIBILITY
    shown = flow.shown()
    assert shown is not None
    assert (shown.progress, shown.primary, shown.leave, shown.add_path) == (
        "3 of 6",
        "Open Accessibility Settings",
        Leave.SKIP,
        str(APP),
    )
    assert shown.footnote == onboarding.SKIP_LINE
    assert len(shown.steps) == 3
    grant(flow, rig, Grant.ACCESSIBILITY)
    shown = flow.shown()
    assert shown is not None
    assert shown.screen is Screen.INPUT_MONITORING
    assert shown.steps[-1].text == onboarding.QUIT_AND_REOPEN
    grant(flow, rig, Grant.INPUT_MONITORING)
    assert flow.screen is Screen.RELAUNCH  # Granted in this run, so it needs a relaunch.
    flow.primary()
    assert rig.calls == ["relaunch"]


def test_a_granted_screen_is_passed_over_and_input_monitoring_on_at_start_needs_no_relaunch() -> None:
    rig = Rig()
    reads = all_reads(microphone=Read.ON, accessibility=Read.OFF, input=Read.ON)
    flow = rig.flow(FIRST_RUN, reads)
    assert flow.screen is Screen.ACCESSIBILITY
    grant(flow, rig, Grant.ACCESSIBILITY)
    assert flow.screen is Screen.TRY_IT  # Input Monitoring and Relaunch have nothing left to do.


def test_with_voiceover_the_advance_waits_long_enough_for_the_announcement() -> None:
    rig = Rig(voiceover=True)
    flow = rig.flow((Screen.ACCESSIBILITY, Screen.TRY_IT))
    grant(flow, rig, Grant.ACCESSIBILITY, onboarding.ADVANCE_DELAY_VO_S)
    assert flow.screen is Screen.TRY_IT


def test_the_announcement_names_the_grant_and_its_steps_tick() -> None:
    rig = Rig()
    flow = rig.flow((Screen.INPUT_MONITORING, Screen.RELAUNCH), off_at_start=frozenset({Grant.INPUT_MONITORING}))
    flow.apply({Grant.INPUT_MONITORING: Read.ON})
    assert flow.announcement == "Input Monitoring is on"
    shown = flow.shown()
    assert shown is not None
    assert [s.done for s in shown.steps] == [True, True, True, False]
    assert shown.primary == ""
    assert shown.steps[1].label(2).endswith(", done")
    assert shown.steps[3].label(4).startswith("Step 4, If macOS asks")


def test_the_buttons_ask_once_then_open_settings_and_never_reach_macos_themselves() -> None:
    rig = Rig()
    flow = rig.flow((Screen.ACCESSIBILITY,))
    flow.primary()
    flow.primary()
    assert rig.clicks.calls == [("request", Grant.ACCESSIBILITY), ("settings", Grant.ACCESSIBILITY)]
    flow.copy_path()
    assert rig.clicks.calls[-1] == ("copy", str(APP))
    assert flow.note.startswith("Path copied.")


def test_the_model_screen_shows_the_size_the_bytes_and_why_it_stopped_then_moves_on() -> None:
    rig = Rig(model=Progress(Got.NEEDED))
    flow = rig.flow((Screen.MODEL, Screen.TRY_IT), ALL_ON)
    shown = flow.shown()
    assert shown is not None
    assert (shown.title, shown.primary, shown.leave) == ("Download the speech model", "Download", Leave.LATER)
    assert (shown.steps[0].text, shown.steps[0].done) == ("Click Download. The model is 2.5 GB.", False)
    flow.primary()
    assert rig.calls == ["download"]
    rig.model = Progress(Got.DOWNLOADING, 1_234_000_000)
    shown = flow.shown()
    assert shown is not None
    assert shown.primary == ""  # Nothing to click while it runs.
    assert shown.steps[0].done
    assert shown.steps[1].text == "Wait while it downloads: 1.2 of 2.5 GB. If it stops, it goes on from there."
    rig.model = Progress(Got.FAILED, 1_234_000_000, why="no connection to huggingface.co")
    shown = flow.shown()
    assert shown is not None
    assert shown.primary == "Try Again"
    assert (
        shown.note
        == "The download stopped: no connection to huggingface.co. Check the connection, then click Try Again."
    )
    rig.model = Progress(Got.DONE, Progress().total)
    assert flow.tick()
    assert flow.announcement == "The speech model is downloaded"
    rig.clock.now += onboarding.ADVANCE_DELAY_S
    flow.tick()
    assert flow.screen is Screen.TRY_IT


def test_the_microphone_screen_says_each_dictations_audio_is_kept() -> None:
    shown = Rig().flow((Screen.MICROPHONE,), all_reads(microphone=Read.OFF)).shown()
    assert shown is not None
    assert "its audio, is kept" in shown.why
    assert "\u2014" not in shown.why


def test_a_denied_microphone_is_turned_on_in_settings() -> None:
    rig = Rig()
    flow = rig.flow((Screen.MICROPHONE, Screen.TRY_IT), all_reads(microphone=Read.DENIED))
    shown = flow.shown()
    assert shown is not None
    assert (shown.primary, [s.text for s in shown.steps]) == ("Open Microphone Settings", list(onboarding.MIC_SETTINGS))
    flow.primary()
    assert rig.clicks.calls == [("settings", Grant.MICROPHONE)]


def test_the_recovery_lines_show_after_20_s_on_return_or_for_a_stale_grant() -> None:
    rig = Rig()
    flow = rig.flow((Screen.ACCESSIBILITY,))
    rig.clock.now += onboarding.RECOVERY_AFTER_S - 0.1
    flow.tick()
    shown = flow.shown()
    assert shown is not None
    assert shown.recovery is None
    rig.clock.now += 0.1
    assert flow.tick()
    shown = flow.shown()
    assert shown is not None
    assert shown.recovery is not None
    assert shown.recovery.command == f"tccutil reset Accessibility {BUNDLE}"
    flow.copy_command()
    assert rig.clicks.calls[-1] == ("copy", f"tccutil reset Accessibility {BUNDLE}")

    back = rig.flow((Screen.INPUT_MONITORING,))
    back.primary()
    back.became_active()  # The user came back from Settings with it still off.
    shown = back.shown()
    assert shown is not None
    assert shown.recovery is not None

    stale = rig.flow((Screen.ACCESSIBILITY,), seen_on={Grant.ACCESSIBILITY})
    shown = stale.shown()
    assert shown is not None
    assert shown.recovery is not None
    assert shown.recovery.lines[0].bold  # "On, but not working?" comes first, in bold.


def test_an_unlisted_microphone_offers_ask_again_with_its_command() -> None:
    rig = Rig()
    flow = rig.flow((Screen.MICROPHONE,))
    flow.primary()
    rig.clock.now += 5.0  # MIC_ANSWER_WAIT_S passes with no answer.
    flow.tick()
    shown = flow.shown()
    assert shown is not None
    assert shown.primary == "Ask Again"
    assert shown.recovery is not None
    assert shown.recovery.command == f"tccutil reset Microphone {BUNDLE}"


def test_skip_later_and_skip_practice_leave_as_the_design_says() -> None:
    rig = Rig()
    log = support.Logged()
    flow = rig.flow((Screen.ACCESSIBILITY, Screen.INPUT_MONITORING, Screen.RELAUNCH, Screen.TRY_IT))
    flow.leave()  # Skip means words are copied, not pasted.
    assert (rig.calls, flow.screen) == (["skipped"], Screen.INPUT_MONITORING)
    rig.clock.now += 3.0
    flow.leave()  # Later, because there is no Skip where dictation cannot work.
    assert (flow.finished, flow.left, flow.screen) == (True, True, Screen.INPUT_MONITORING)
    flow.resume()
    assert (flow.finished, flow.screen) == (False, Screen.INPUT_MONITORING)
    steps = [f for _, e, f in log.lines if e == "ui.onboarding_step"]
    assert steps == [
        {"screen": "accessibility", "how": "skipped", "seconds": 0.0, "recovery": False},
        {"screen": "input_monitoring", "how": "later", "seconds": 3.0, "recovery": False},
    ]
    practice = rig.flow((Screen.TRY_IT,), ALL_ON)
    practice.leave()
    assert (rig.calls[-1], practice.finished, practice.left) == ("practiced", True, False)
    assert log.events()[-1] == "ui.onboarding_done"


@pytest.mark.parametrize(("outcome", "note"), [("copied", onboarding.TRY_COPIED), ("empty", onboarding.TRY_NOT_PASTED)])
def test_try_it_completes_only_on_a_pasted_dictation_and_reads_the_outcome_only(outcome: str, note: str) -> None:
    rig = Rig(ready=False)
    log = support.Logged()
    flow = rig.flow((Screen.TRY_IT,), ALL_ON)
    shown = flow.shown()
    assert shown is not None
    assert (shown.primary, shown.leave) == ("Open TextEdit", Leave.SKIP_PRACTICE)
    assert shown.steps[1].text == onboarding.TRY_WAIT.format(key="Right ⌥")  # The model is still loading.
    rig.ready = True
    flow.primary()
    assert rig.calls == ["textedit"]
    flow.started_recording()
    flow.dictated(outcome)
    shown = flow.shown()
    assert shown is not None
    assert (shown.note, [s.done for s in shown.steps]) == (note, [True, False, False])
    assert not flow.finished
    flow.started_recording()
    flow.dictated("pasted")
    flow.dictated("pasted")  # A second one while the success line shows changes nothing.
    assert rig.calls == ["textedit", "practiced"]
    shown = flow.shown()
    assert shown is not None
    assert shown.note.splitlines()[0] == onboarding.TRY_DONE.format(key="Right ⌥")
    assert [s.done for s in shown.steps] == [True] * 3
    assert (shown.primary, shown.leave) == (onboarding.OPEN_APP, onboarding.Leave.CLOSE)
    assert not flow.finished  # It stays to teach the rest and offer Open Secretarybird.
    flow.primary()
    assert rig.calls == ["textedit", "practiced", "open app"]
    assert (flow.finished, flow.left, flow.shown()) == (True, False, None)
    assert [e for e in log.events() if e.startswith("ui.onboarding")] == ["ui.onboarding_done", "ui.onboarding_step"]


def test_the_last_screen_teaches_the_shortcuts_the_menu_and_fix_from_the_key_table() -> None:
    rig = Rig()
    flow = rig.flow((Screen.TRY_IT,), ALL_ON)
    flow.dictated("pasted")
    shown = flow.shown()
    assert shown is not None
    assert shown.note.splitlines() == [
        "Done. Hold Right ⌥ anywhere to dictate.",
        "Paste your last dictation again: ⌃⌥V. Copy it: ⌃⌥X.",
        "The bird in the menu bar has your recent dictations.",
        "In History, select a misheard word and choose Add to Dictionary.",
    ]
    flow.leave()  # The way out is Close, and practice is done, so nothing comes back later.
    assert (flow.finished, flow.left, rig.calls) == (True, False, ["practiced"])


def test_a_dictation_outside_try_it_changes_nothing() -> None:
    rig = Rig()
    flow = rig.flow((Screen.ACCESSIBILITY, Screen.TRY_IT))
    flow.started_recording()
    flow.dictated("pasted")
    assert (flow.recording, flow.pasted, rig.calls) == (False, False, [])


def test_a_relaunch_refused_says_why() -> None:
    rig = Rig(relaunch_answer="relaunch refused: 3 in 10 minutes")
    flow = rig.flow((Screen.RELAUNCH,), off_at_start=frozenset({Grant.INPUT_MONITORING}), reads=ALL_ON)
    flow.primary()
    shown = flow.shown()
    assert shown is not None
    assert shown.note == "relaunch refused: 3 in 10 minutes"


def test_a_flow_with_nothing_left_is_finished_at_once_and_one_screen_shows_no_count() -> None:
    rig = Rig()
    assert rig.flow((Screen.RECOVERY,), ALL_ON).finished
    single = rig.flow((Screen.ACCESSIBILITY,))
    shown = single.shown()
    assert shown is not None
    assert shown.progress == ""


def test_the_screens_name_only_grants_and_keys_never_dictated_text() -> None:
    rig = Rig()
    flow = rig.flow((Screen.TRY_IT,), ALL_ON)
    log = support.Logged()
    flow.dictated("pasted")
    flow.primary()
    for _, _, fields in log.lines:
        assert set(fields) <= {"screen", "how", "seconds", "recovery"}
