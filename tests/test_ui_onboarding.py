from __future__ import annotations

from typing import TYPE_CHECKING, Any

import AppKit
import pytest

from secretarybird import dbkey
from secretarybird.macos import grants
from secretarybird.macos.grants import Grant
from secretarybird.ui import design, onboarding, recovery
from secretarybird.ui.onboarding import OnboardingWindow, Screen
from secretarybird.ui.permissions import ROWS, Read, Reads
from tests import support
from tests.test_onboarding import FIRST_RUN, Rig
from tests.test_permissions import ALL_ON, APP

if TYPE_CHECKING:
    from collections.abc import Callable

    from secretarybird.ui.onboarding import Flow

_files = support.only_tmp_files
COMMAND, SHIFT = 1 << 20, 1 << 17  # NSEventModifierFlagCommand, NSEventModifierFlagShift


@pytest.fixture(autouse=True)
def no_real_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a test reached macOS")

    for name in ("request_accessibility", "request_input_monitoring", "request_microphone", "open_settings"):
        monkeypatch.setattr(grants, name, refuse)


class Stand:
    """An offscreen window over a flow. Worker starts are held, and work sent to the main thread runs at once."""

    def __init__(self, flow: Flow) -> None:
        self.started: list[Callable[[], None]] = []
        self.calls: list[str] = []
        self.view = OnboardingWindow(
            flow,
            Reads(),
            on_main=support.at_once,
            start=self.started.append,
            on_finished=lambda: self.calls.append("finished"),
        )
        self.view.front = lambda: self.calls.append("front")
        self.view.visible = lambda: True

    def text(self, part: str) -> str:
        return str(self.view.parts[part].stringValue())


def first_run(rig: Rig) -> Stand:
    return Stand(rig.flow(FIRST_RUN, off_at_start=frozenset(ROWS)))


def test_the_window_is_set_up_secretarybird_and_never_restored() -> None:
    stand = first_run(Rig())
    window = stand.view.window
    assert str(window.title()) == onboarding.WINDOW_TITLE
    assert window.titleVisibility() == AppKit.NSWindowTitleHidden
    assert not window.isRestorable()
    assert not window.isVisible()


def test_a_screen_shows_its_count_title_steps_and_buttons_with_their_keys() -> None:
    stand = first_run(Rig())
    assert stand.text("progress") == "2 of 6"
    assert stand.text("title") == onboarding.TITLE[Screen.MICROPHONE]
    labels = [str(row.accessibilityLabel()) for row, _, _ in stand.view.steps]
    assert labels == [
        f"Step 1, {onboarding.MIC_ASK[0]}, not done",
        f"Step 2, {onboarding.MIC_ASK[1]}, not done",
    ]
    assert all(row.isAccessibilityElement() for row, _, _ in stand.view.steps)
    primary, leave = stand.view.parts["primary"], stand.view.parts["leave"]
    assert (str(primary.title()), str(primary.keyEquivalent())) == ("Allow Microphone", "\r")
    assert (str(leave.title()), str(leave.keyEquivalent()), leave.keyEquivalentModifierMask()) == (
        "Later",
        ".",
        COMMAND,
    )
    assert "⌘." in str(leave.toolTip())
    assert stand.view.parts["add"].isHidden()  # The Microphone list has no + button.
    assert stand.view.parts["recovery"].isHidden()


def test_the_primary_button_keeps_its_own_width_trailing_with_the_way_out_beside_it() -> None:
    stand = first_run(Rig())
    stand.view.column.layoutSubtreeIfNeeded()
    primary, leave = stand.view.parts["primary"], stand.view.parts["leave"]
    width = primary.frame().size.width
    assert onboarding.PRIMARY_MIN_PT <= width < onboarding.TEXT_PT  # Its fitting width, not the column's.
    row = primary.superview()
    assert list(row.arrangedSubviews())[-2:] == [leave, primary]  # Later, then the primary button at the trailing edge.
    drawn = primary.alignmentRectForFrame_(primary.frame())  # The bezel, without the shadow's inset.
    assert drawn.origin.x + drawn.size.width == pytest.approx(row.frame().size.width, abs=1)
    assert stand.view.column.frame().size.width == onboarding.WIDTH_PT
    assert onboarding.WIDTH_PT - 2 * onboarding.SIDE_PT == onboarding.TEXT_PT <= 520


def test_escape_leaves_the_screen_as_command_period_does() -> None:
    stand = first_run(Rig())
    left: list[str] = []
    stand.view.flow.leave = lambda: left.append("leave")
    assert stand.view.window.tryToPerform_with_("cancelOperation:", None)  # Escape reaches the window's delegate.
    assert left == ["leave"]


def test_the_add_step_is_said_once() -> None:
    assert onboarding.NOT_LISTED == "Not in the list? Drag the icon below into it."


def test_a_grant_ticks_its_steps_is_announced_then_the_next_screen_comes_to_the_front() -> None:
    rig = Rig()
    stand = Stand(rig.flow((Screen.ACCESSIBILITY, Screen.TRY_IT), ALL_ON | {Grant.ACCESSIBILITY: Read.OFF}))
    copy_path = stand.view.parts["add"].arrangedSubviews()[1].arrangedSubviews()[2]
    assert (str(copy_path.keyEquivalent()), copy_path.keyEquivalentModifierMask()) == ("c", COMMAND | SHIFT)
    assert not stand.view.parts["add"].isHidden()
    assert stand.view.parts["add"].arrangedSubviews()[0].path == str(APP)
    stand.view.delivered({Grant.ACCESSIBILITY: Read.ON})
    assert stand.view.announced == ["Accessibility is on"]
    assert all(str(row.accessibilityLabel()).endswith(", done") for row, _, _ in stand.view.steps)
    assert stand.view.parts["primary"].isHidden()
    rig.clock.ms(onboarding.ADVANCE_DELAY_S * 1000 + 1)
    stand.view.poll()
    assert len(stand.started) == 1  # One read started on the worker.
    assert stand.text("title") == onboarding.TITLE[Screen.TRY_IT]
    assert stand.calls == ["front"]


def test_reduce_motion_shows_a_new_screen_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(design, "read_display", lambda: design.Display(reduce_motion=True))
    stand = first_run(Rig())
    assert stand.view.column.alphaValue() == 1.0


def test_the_recovery_lines_show_with_their_command_and_its_key() -> None:
    rig = Rig()
    stand = Stand(rig.flow((Screen.INPUT_MONITORING,), seen_on={Grant.INPUT_MONITORING}))
    box = stand.view.parts["recovery"]
    assert not box.isHidden()
    views = list(box.arrangedSubviews())
    command_box, button = views[-2], views[-1]
    [command] = command_box.contentView().arrangedSubviews()  # The command in its monospaced box, as on Permissions.
    assert str(command.stringValue()) == "tccutil reset ListenEvent local.secretarybird"
    assert command.font().isFixedPitch()
    assert (str(button.title()), str(button.keyEquivalent())) == ("Copy Command", "t")


def test_a_grant_screen_shows_its_badge_above_the_title() -> None:
    rig = Rig()
    stand = Stand(rig.flow((Screen.ACCESSIBILITY,)))
    views = list(stand.view.column.arrangedSubviews())
    badge = next(v for v in views if v.isKindOfClass_(AppKit.NSBox))
    assert views.index(badge) < views.index(stand.view.parts["title"])
    assert badge.fittingSize().width == 48.0
    assert not badge.isAccessibilityElement()


def test_closing_by_any_path_is_later_and_a_finished_flow_closes_the_window() -> None:
    rig = Rig()
    flow = rig.flow((Screen.MICROPHONE,))
    stand = Stand(flow)
    stand.view.closed()
    assert (flow.finished, flow.left, stand.calls) == (True, True, ["finished"])
    stand.view.close()  # A second close by another path changes nothing.
    assert stand.calls == ["finished"]
    practice = Stand(rig.flow((Screen.TRY_IT,), ALL_ON))
    practice.view.act("leave", practice.view.flow.leave)  # Skip Practice
    assert practice.calls == ["finished"]


def test_the_window_closing_itself_after_the_flow_finished_closes_once_without_an_error() -> None:
    # The redraw in `act` sees the finished flow and closes the window again.
    stand = Stand(Rig().flow((Screen.MICROPHONE,)))
    log = support.Logged()
    assert stand.view.act("closed", stand.view.closed)
    assert stand.calls == ["finished"]
    assert [line for line in log.lines if line[0] == "error"] == []


def test_an_error_in_a_button_is_logged_by_its_type_only() -> None:
    stand = first_run(Rig())
    log = support.Logged()

    def fails() -> None:
        raise ValueError("a message that could quote anything")

    assert not stand.view.act("primary", fails)
    assert log.lines == [("error", "ui.error", {"where": "onboarding.primary", "error_type": "ValueError"})]


def test_the_recovery_window_shows_onboardings_count_when_it_is_the_first_screen() -> None:
    actions = recovery.RecoveryActions(copy=lambda _t, _d: None, confirmed=lambda _f: None, close=lambda: None)
    key = dbkey.Key(bytes(range(32)))
    counted: Any = recovery.RecoveryWindow(recovery.RecoveryModel(key, actions, progress="1 of 5"))
    alone: Any = recovery.RecoveryWindow(recovery.RecoveryModel(key, actions))
    assert str(counted.show_parts[0].stringValue()) == "1 of 5"
    assert not counted.show_parts[0].isHidden()
    assert alone.show_parts[0].isHidden()
