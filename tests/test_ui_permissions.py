from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import AppKit
import pytest

from secretarybird.macos import grants, runloop
from secretarybird.macos.grants import Grant
from secretarybird.ui import design
from secretarybird.ui import permissions as ui_permissions
from secretarybird.ui import shell as ui_window
from secretarybird.ui.permissions import Do, GrantModel, PermissionsPage, Read, Reads
from secretarybird.ui.shell import PERMISSIONS, Actions, Shell
from tests import support
from tests.test_permissions import ALL_OFF, ALL_ON, APP, BUNDLE, Clicks, Queue, all_reads
from tools.demo import ui as ui_demo

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_files = support.only_tmp_files
COMMAND, SHIFT = 1 << 20, 1 << 17  # NSEventModifierFlagCommand, NSEventModifierFlagShift
SCREEN_S = 0.6  # Long enough for the poll timer to fire at least once.
WAIT_S = 2.0


@pytest.fixture(autouse=True)
def no_real_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a test reached macOS")

    for name in ("request_accessibility", "request_input_monitoring", "request_microphone", "open_settings"):
        monkeypatch.setattr(grants, name, refuse)


class Stand:
    """Build a page on stand-ins, holding the worker's starts instead of running them."""

    def __init__(self, found: dict[Grant, Read] | None = None, **kwargs: Any) -> None:
        self.clicks, self.queue, self.log = Clicks(), Queue(), support.Logged()
        self.started: list[Callable[[], None]] = []
        self.badge: list[bool] = []
        self.model = GrantModel(self.clicks.actions(), app_path=APP, bundle_id=BUNDLE, **kwargs)
        self.page = PermissionsPage(
            self.model,
            Reads(),
            on_main=self.queue,
            attention=self.badge.append,
            start=self.started.append,
        )
        self.page.view()
        if found is not None:
            self.page.delivered(found)

    def row(self, grant: Grant) -> dict[str, Any]:
        made = self.page.cards[grant]
        return {**self.page.parts[grant], "view": made.view, "name": made.name, "line": made.line}


def key_event(characters: str, flags: int) -> Any:  # Make an NSEvent that is never posted.
    return AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(  # noqa: E501
        AppKit.NSEventTypeKeyDown,
        (0, 0),
        flags,
        0,
        0,
        None,
        characters,
        characters,
        False,  # Not a repeat.
        0,
    )


def test_three_cards_with_their_why_status_and_one_prominent_button() -> None:
    stand = Stand({**ALL_ON, Grant.ACCESSIBILITY: Read.OFF})
    microphone, accessibility = stand.row(Grant.MICROPHONE), stand.row(Grant.ACCESSIBILITY)
    assert (microphone["status"].stringValue(), microphone["check"].isHidden()) == ("On", False)
    assert microphone["button"].isHidden()
    assert microphone["line"].stringValue() == "Hears you while you hold Right ⌥, and a moment after."
    assert (accessibility["button"].title(), accessibility["button"].isHidden()) == ("Turn On…", False)
    assert accessibility["line"].stringValue() == "Pastes your words where the cursor is."
    assert accessibility["check"].isHidden()
    for grant in ui_permissions.ROWS:
        card = stand.row(grant)["view"]
        assert not [
            c for c in card.constraints() if c.firstAttribute() == AppKit.NSLayoutAttributeHeight and c.relation() == 0
        ]
    summary = stand.page.summary_views
    assert (summary["title"].stringValue(), summary["line"].stringValue()) == (
        "1 of 3 needs you",
        ui_permissions.MISSING_LINE,
    )


def test_each_card_is_one_group_named_by_its_grant_read_in_order() -> None:
    stand = Stand({**ALL_ON, Grant.ACCESSIBILITY: Read.OFF})
    for grant in ui_permissions.ROWS:
        card = stand.row(grant)["view"]
        assert card.isAccessibilityElement()
        assert card.accessibilityRole() == AppKit.NSAccessibilityGroupRole
        assert card.accessibilityLabel() == str(grant)  # Only the name, since the children say the rest once.
    card = stand.row(Grant.ACCESSIBILITY)["view"]
    said = [
        str(c.accessibilityValue() or c.accessibilityTitle() or c.accessibilityLabel() or "") for c in elements(card)
    ]
    assert said == ["Accessibility", "Pastes your words where the cursor is.", "Turn On…"]
    assert stand.row(Grant.ACCESSIBILITY)["button"].accessibilityLabel() == "Turn On Accessibility"
    on = [
        str(c.accessibilityValue() or c.accessibilityLabel() or "")
        for c in elements(stand.row(Grant.MICROPHONE)["view"])
    ]
    assert on == ["Microphone", "Hears you while you hold Right ⌥, and a moment after.", "On"]
    assert stand.page.icon.accessibilityLabel() == ui_permissions.ICON_LABEL


def elements(view: Any) -> list[Any]:
    """Return the visible VoiceOver elements under a group, in reading order."""
    found = []
    for child in view.accessibilityChildren() or []:
        if child.respondsToSelector_(b"isHiddenOrHasHiddenAncestor") and child.isHiddenOrHasHiddenAncestor():
            continue
        if child.respondsToSelector_(b"controlView") and child.controlView().isHiddenOrHasHiddenAncestor():
            continue
        found.append(child)
        found.extend(elements(child) if not child.isAccessibilityElement() else [])
    return found


def test_a_poll_that_changes_nothing_redraws_no_card(monkeypatch: pytest.MonkeyPatch) -> None:
    stand = Stand(ALL_OFF)
    drawn: list[Grant] = []
    draw = stand.page._draw_card
    monkeypatch.setattr(
        stand.page, "_draw_card", lambda shown, display: drawn.append(shown.grant) or draw(shown, display=display)
    )
    stand.page.delivered(ALL_OFF)
    stand.page.poll()
    assert drawn == []
    stand.page.delivered(all_reads(microphone=Read.ON))
    assert drawn == [Grant.MICROPHONE, Grant.ACCESSIBILITY]  # The mic card, then the card the prominence moves on to.


def test_a_grant_that_comes_on_is_announced() -> None:
    stand = Stand(ALL_OFF)
    stand.page.delivered(all_reads(accessibility=Read.ON))
    assert stand.page.announced == ["Accessibility is on"]


def test_the_badge_follows_whether_a_grant_is_missing_and_is_set_only_on_a_change() -> None:
    stand = Stand({**ALL_OFF, Grant.INPUT_MONITORING: Read.ON})  # Input Monitoring seen off would need a relaunch.
    stand.page.delivered(ALL_OFF | {Grant.INPUT_MONITORING: Read.ON})
    stand.page.delivered(ALL_ON)
    assert stand.badge == [True, False]


def test_a_button_click_reaches_the_model_and_the_card_waits_for_system_settings() -> None:
    stand = Stand(ALL_OFF)
    button = stand.row(Grant.ACCESSIBILITY)["button"]
    stand.page.target.rowButton_(button)
    assert stand.clicks.calls == [("request", Grant.ACCESSIBILITY)]
    card = stand.row(Grant.ACCESSIBILITY)
    assert (card["status"].stringValue(), card["spinner"].isHidden(), button.isHidden()) == (
        ui_permissions.WAITING_LINE,
        False,
        True,
    )


def test_a_failed_click_is_logged_by_its_type_only_and_never_raised() -> None:
    stand = Stand(ALL_OFF)

    def broken(*_args: object) -> None:
        raise ValueError("SENTINEL dictated words")

    stand.model.actions = ui_permissions.Actions(request=broken, open_settings=broken, relaunch=str, copy=broken)
    stand.page.target.rowButton_(stand.row(Grant.MICROPHONE)["button"])
    assert stand.log.lines == [("error", "ui.error", {"where": "permissions.button", "error_type": "ValueError"})]


def test_the_help_opens_for_a_stale_grant_with_its_command_and_closes_when_all_are_on() -> None:
    stand = Stand(ALL_ON)
    assert stand.page.fold.isHidden()
    stand.model.seen_on = {Grant.ACCESSIBILITY}
    stand.page.delivered(all_reads(accessibility=Read.OFF))
    assert not stand.page.fold.isHidden()
    stale = stand.row(Grant.ACCESSIBILITY)
    assert stale["line"].stringValue() == ui_permissions.STALE_LINE
    assert stale["line"].textColor() == design.color(design.SIGNAL)
    assert stale["button"].title() == "Turn On…"
    assert stand.page.command_label.stringValue() == "tccutil reset Accessibility local.secretarybird"
    stand.page.target.copyCommand_(None)
    assert stand.clicks.calls[-1] == ("copy", "tccutil reset Accessibility local.secretarybird")
    assert stand.page.note_label.stringValue() == ui_permissions.COMMAND_COPIED
    stand.page.delivered(all_reads(accessibility=Read.ON))
    assert stand.page.fold.isHidden()
    assert stand.page.add_step.isHidden()  # All grants are on, so there is nothing to add.


def test_with_all_grants_on_a_click_opens_the_help_and_the_next_poll_keeps_it_open() -> None:
    # A redraw used to close the help while all grants were on.
    stand = Stand(ALL_ON)
    stand.page.disclosure.setState_(1)
    stand.page.target.fold_(stand.page.disclosure)
    assert not stand.page.fold.isHidden()
    stand.page.delivered(ALL_ON)  # The twice-a-second poll.
    assert not stand.page.fold.isHidden()
    stand.page.disclosure.setState_(0)
    stand.page.target.fold_(stand.page.disclosure)
    assert stand.page.fold.isHidden()


def test_the_add_step_shows_the_path_and_copy_path_copies_it() -> None:
    stand = Stand({**ALL_ON, Grant.ACCESSIBILITY: Read.OFF})
    assert stand.page.path_label.stringValue() == str(APP)
    assert not stand.page.copy_path_button.isHidden()
    stand.page.target.copyPath_(None)
    assert stand.clicks.calls[-1] == ("copy", str(APP))


def test_the_copy_buttons_have_cmd_shift_keys_named_in_their_tooltips() -> None:
    stand = Stand(ALL_ON, seen_on={Grant.ACCESSIBILITY})
    stand.page.delivered(all_reads(accessibility=Read.OFF))  # The grant is stale, so the help has its command.
    for button, key in ((stand.page.copy_path_button, "c"), (stand.page.copy_command_button, "t")):
        assert str(button.keyEquivalent()) == key
        assert button.keyEquivalentModifierMask() == COMMAND | SHIFT
        assert f"⇧⌘{key.upper()}" in button.toolTip()


def test_the_add_steps_key_reaches_copy_path_through_the_view_with_the_help_open() -> None:
    stand = Stand({**ALL_ON, Grant.ACCESSIBILITY: Read.OFF})
    stand.page.disclosure.setState_(1)
    stand.page.target.fold_(stand.page.disclosure)
    assert not stand.page.fold.isHidden()
    assert stand.page.view().performKeyEquivalent_(key_event("c", COMMAND | SHIFT))
    assert stand.clicks.calls[-1] == ("copy", str(APP))


def test_the_app_icon_drags_the_apps_file_url() -> None:
    item = ui_permissions.drag_item(str(APP), ((0, 0), (48, 48)), None)
    url = item.item()
    assert bool(url.isFileURL())
    assert str(url.path()) == str(APP)


def test_unbundled_the_add_step_hides_the_icon_path_and_button() -> None:
    clicks = Clicks()
    model = GrantModel(clicks.actions())
    page = PermissionsPage(model, Reads(), on_main=Queue(), start=lambda _w: None)
    page.view()
    assert page.icon.isHidden()
    assert page.path_label.isHidden()
    assert page.copy_path_button.isHidden()


def test_showing_the_page_starts_the_microphone_read_and_poll_timer_and_hiding_stops_them() -> None:
    stand = Stand()
    stand.page.shown(focus=False)
    assert len(stand.started) == 1
    assert stand.page.polling.timer is not None
    stand.page.reader.busy = False  # As if the first read came back.
    center = AppKit.NSNotificationCenter.defaultCenter()
    center.postNotificationName_object_(AppKit.NSApplicationDidBecomeActiveNotification, None)
    support.spin(0.05)
    assert len(stand.started) == 2  # Back in the app, the page reads again at once.
    assert stand.log.lines == []
    stand.page.hidden()
    assert stand.page.polling.timer is None
    assert stand.page.polling.observer is None


def test_the_poll_reads_only_while_the_page_can_be_seen_and_the_clock_still_redraws() -> None:
    stand = Stand(ALL_OFF)
    stand.page.visible = lambda: False
    stand.page.poll()
    assert stand.started == []
    stand.page.visible = lambda: True
    stand.page.poll()
    assert len(stand.started) == 1


def test_a_read_on_the_worker_reaches_the_rows_through_the_main_queue() -> None:
    stand = Stand()
    stand.page.reader.reads = Reads(
        accessibility=lambda: True,
        input_monitoring=lambda: True,
        microphone=lambda: grants.MicrophoneAccess.GRANTED,
    )
    stand.page.reader.refresh(microphone=True)
    stand.started[0]()
    assert stand.row(Grant.MICROPHONE)["status"].stringValue() == "Checking…"
    assert stand.page.summary_views["title"].stringValue() == "Checking permissions…"
    stand.queue.drain()
    assert stand.row(Grant.MICROPHONE)["status"].stringValue() == "On"
    assert stand.page.summary_views["title"].stringValue() == "All set"


def test_coming_back_to_the_app_reads_the_microphone_and_shows_the_recovery() -> None:
    stand = Stand(ALL_OFF)
    stand.page.target.rowButton_(stand.row(Grant.INPUT_MONITORING)["button"])
    stand.page.became_active()
    assert len(stand.started) == 1
    assert not stand.page.fold.isHidden()


def test_reduce_motion_or_offscreen_swaps_the_symbol_at_once() -> None:
    view = AppKit.NSImageView.alloc().init()
    image = design.symbol("checkmark.circle.fill", "On")
    design.set_symbol(view, image, animate=True)  # Offscreen, so there is no transition.
    assert view.image() is image


def test_the_factory_wires_the_badge_to_the_shell() -> None:
    factory = ui_permissions.page_factory(
        Clicks().actions(),
        seen_on=("accessibility",),
        off_at_start=frozenset(),
        app_path=APP,
        bundle_id=BUNDLE,
        reads=Reads(),
        on_main=Queue(),
    )
    shell = Shell({PERMISSIONS.name: factory}, Actions(relaunch=str, open_log=str))
    shell.prepare(PERMISSIONS.name)
    page = shell.page()
    assert isinstance(page, PermissionsPage)
    page.polling.stop()
    page.delivered(ALL_OFF)
    assert PERMISSIONS.name in shell.model.attention
    assert page.model.out_of_date(Grant.ACCESSIBILITY)
    assert page.model.row(Grant.ACCESSIBILITY).button is Do.FIX
    shell.close()


def run_for(seconds: float) -> None:
    end = time.monotonic() + seconds
    runloop.run_main_loop(lambda: time.monotonic() >= end)


@support.screen
def test_on_screen_the_poll_reads_on_the_worker_and_closing_stops_it(tmp_path: Path) -> None:
    runloop.use_accessory_policy()
    shell, slot = ui_demo.make_shell("permissions", tmp_path)
    try:
        shell.show_automatically(slot)
        page = shell.page()
        assert isinstance(page, PermissionsPage)
        run_for(SCREEN_S)
        assert page.model.reads  # The worker's reads arrived through the main queue.
        assert page.polling.timer is not None
    finally:
        shell.close()
    deadline = time.monotonic() + WAIT_S
    while shell.is_open and time.monotonic() < deadline:
        run_for(0.05)
    assert page.polling.timer is None


def test_waiting_and_stale_cards_fit_at_the_minimum_window_with_no_text_cut() -> None:
    factory = ui_permissions.page_factory(
        Clicks().actions(),
        seen_on=("input_monitoring",),
        off_at_start=frozenset(),
        app_path=APP,
        bundle_id=BUNDLE,
        reads=Reads(),
        on_main=Queue(),
    )
    shell = Shell({PERMISSIONS.name: factory}, Actions(relaunch=str, open_log=str))
    shell.prepare(PERMISSIONS.name)
    page = shell.page()
    assert isinstance(page, PermissionsPage)
    page.polling.stop()
    page.model.asked_at[Grant.ACCESSIBILITY] = page.model.clock()
    page.delivered({**ALL_ON, Grant.ACCESSIBILITY: Read.OFF, Grant.INPUT_MONITORING: Read.OFF})
    shell.window.setContentSize_(ui_window.WINDOW_MIN)
    shell.window.contentViewController().splitView().setPosition_ofDividerAtIndex_(ui_window.SIDEBAR_MAX_PT, 0)
    shell.window.contentView().layoutSubtreeIfNeeded()
    states = {g: page._drawn[g].state for g in ui_permissions.ROWS}
    assert states[Grant.ACCESSIBILITY] is ui_permissions.CardState.WAITING
    assert states[Grant.INPUT_MONITORING] is ui_permissions.CardState.STALE
    for grant in ui_permissions.ROWS:
        card, parts = page.cards[grant], page.parts[grant]
        line = card.line
        needed = line.cell().cellSizeForBounds_(((0, 0), (line.frame().size.width, 10_000))).height
        assert needed <= line.frame().size.height + 1, grant
        for view in (card.name, parts["status"], parts["button"]):
            if not view.isHidden():
                assert view.intrinsicContentSize().width <= view.frame().size.width + 1, (grant, view)
    shell.close()
