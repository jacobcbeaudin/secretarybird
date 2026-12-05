from __future__ import annotations

import json
import math
import platform
from typing import Any

import AppKit
import pytest

from secretarybird import logs
from secretarybird.stamp import Mode
from secretarybird.ui import design as ui_design
from secretarybird.ui.design import (
    ACCENT,
    ACCENT_FILL,
    DARK_CONTROL,
    DARK_WINDOW,
    LIGHT_WINDOW,
    SIGNAL,
    TEXT_CONTRAST_MIN,
    WHITE,
    Display,
    Style,
    contrast,
)
from tests import support

_files = support.only_tmp_files
# The skip goes by the system version, so a macOS 26 run fails if the newer AppKit path is missing.
BEFORE_MACOS_26 = int(platform.mac_ver()[0].split(".")[0]) < 26


def test_spacing_is_on_the_four_point_grid() -> None:
    names = ("SPACE_XS", "SPACE_S", "SPACE_M", "SPACE_L", "MARGIN", "SPACE_XL")
    assert all(getattr(ui_design, name) % 4 == 0 for name in names)


@pytest.mark.parametrize("dark", [False, True])
@pytest.mark.parametrize("high_contrast", [False, True])
def test_white_reads_as_text_on_the_accent_fill(*, dark: bool, high_contrast: bool) -> None:
    assert contrast(WHITE, ACCENT_FILL.pick(dark=dark, high_contrast=high_contrast)) >= TEXT_CONTRAST_MIN


@pytest.mark.parametrize("tone", [ACCENT, SIGNAL])  # Tones drawn as text. ACCENT_FILL is a bezel under white text.
@pytest.mark.parametrize("dark", [False, True])
def test_each_text_tone_reads_as_text_on_the_window_and_on_a_control(tone: ui_design.Tone, *, dark: bool) -> None:
    backgrounds = (DARK_WINDOW, DARK_CONTROL) if dark else (LIGHT_WINDOW, WHITE)
    for high_contrast in (False, True):
        for background in backgrounds:
            assert contrast(tone.pick(dark=dark, high_contrast=high_contrast), background) >= TEXT_CONTRAST_MIN


@pytest.mark.parametrize(
    ("appearance", "window", "control"),
    [("NSAppearanceNameAqua", LIGHT_WINDOW, WHITE), ("NSAppearanceNameDarkAqua", DARK_WINDOW, DARK_CONTROL)],
)
def test_the_backgrounds_the_contrast_is_checked_on_are_the_systems(appearance: str, window: str, control: str) -> None:
    assert resolved(AppKit.NSColor.windowBackgroundColor(), appearance) == window
    assert resolved(AppKit.NSColor.controlBackgroundColor(), appearance) == control


@pytest.mark.parametrize("dark", [False, True])
@pytest.mark.parametrize("high_contrast", [False, True])
def test_signal_reads_as_text_on_a_groups_box_fill(*, dark: bool, high_contrast: bool) -> None:
    fill = ui_design.DARK_BOX if dark else ui_design.LIGHT_BOX
    assert contrast(SIGNAL.pick(dark=dark, high_contrast=high_contrast), fill) >= TEXT_CONTRAST_MIN


def resolved(color: Any, appearance_name: str) -> str:
    """Return the colour's sRGB hex as drawn in a named appearance."""
    out: list[str] = []
    appearance = AppKit.NSAppearance.appearanceNamed_(getattr(AppKit, appearance_name))

    def read() -> None:
        srgb = color.colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
        channels = (srgb.redComponent(), srgb.greenComponent(), srgb.blueComponent())
        out.append("#" + "".join(f"{round(c * 255):02X}" for c in channels))

    appearance.performAsCurrentDrawingAppearance_(read)
    return out[0]


@pytest.mark.parametrize("tone", ui_design.TONES)
def test_each_tone_follows_the_appearance_and_increase_contrast(
    tone: ui_design.Tone, monkeypatch: pytest.MonkeyPatch
) -> None:
    color = ui_design.color(tone)
    monkeypatch.setattr(ui_design, "system_increase_contrast", lambda: False)
    assert resolved(color, "NSAppearanceNameAqua") == tone.light
    assert resolved(color, "NSAppearanceNameDarkAqua") == tone.dark
    monkeypatch.setattr(ui_design, "system_increase_contrast", lambda: True)
    assert resolved(color, "NSAppearanceNameAqua") == tone.contrast_light
    assert resolved(color, "NSAppearanceNameDarkAqua") == tone.contrast_dark


def test_no_motion_token_is_over_the_ceiling() -> None:
    assert max(ui_design.RESIZE_S, ui_design.FADE_S, ui_design.PANEL_S) <= ui_design.MOTION_CEILING_S


def test_a_label_takes_its_style_and_the_secondary_colour() -> None:
    field = ui_design.label("214 dictations", Style.SUBHEADLINE, secondary=True)
    assert field.stringValue() == "214 dictations"
    assert field.font().pointSize() == 11
    assert field.textColor() == AppKit.NSColor.secondaryLabelColor()


def test_a_symbol_carries_its_description_and_a_missing_one_is_named() -> None:
    image = ui_design.symbol("gearshape", "Settings", 16.0)
    assert image.accessibilityDescription() == "Settings"
    with pytest.raises(ValueError, match=r"no SF Symbol named not\.a\.symbol"):
        ui_design.symbol("not.a.symbol", "nothing")


def test_the_keycap_is_one_element_that_speaks_the_keys_words() -> None:
    cap = ui_design.keycap("Right ⌥", "Right Option")
    assert cap.box.cornerRadius() == ui_design.RADIUS_KEYCAP
    assert cap.view.accessibilityLabel() == "Right Option key"
    assert cap.caption.stringValue() == "Right ⌥"
    assert not cap.caption.font().isFixedPitch()  # The system font, as the menus use for keys.
    cap.set_text("Fn", "Fn", held=True)
    assert (cap.caption.stringValue(), cap.view.accessibilityLabel()) == ("Fn", "Fn key, held")
    assert not str(cap.view.accessibilityLabel()).startswith("key ")


def test_the_keycap_takes_its_captions_width_with_no_outside_constraint() -> None:
    cap = ui_design.keycap("Right ⌥", "Right Option")
    stack = ui_design.horizontal([ui_design.label("Hold"), cap.view, ui_design.label("to dictate.")])
    stack.layoutSubtreeIfNeeded()
    width = cap.view.fittingSize().width
    caption = cap.caption.intrinsicContentSize().width
    assert width == pytest.approx(math.ceil(caption) + 2 * ui_design.SPACE_XS, abs=0.5)
    assert caption > 0
    assert cap.view.frame().size.width == pytest.approx(width, abs=1)  # It is laid out at that width in a stack.
    stack.setFrameSize_(stack.fittingSize())
    support.keep_render(stack, "keycap")


def test_the_empty_state_is_a_symbol_a_title_and_a_centred_line_that_wraps_at_320() -> None:
    stack = ui_design.empty_state("waveform", "No dictations yet", "Hold Right ⌥ in any app and speak. " * 4)
    image, title, line = stack.arrangedSubviews()
    assert image.image().size().height >= ui_design.EMPTY_SYMBOL_PT * 0.75  # The symbol's cap height, not its box.
    assert title.font().pointSize() == 15
    assert line.textColor() == AppKit.NSColor.secondaryLabelColor()
    assert line.alignment() == AppKit.NSTextAlignmentCenter
    stack.layoutSubtreeIfNeeded()
    assert line.frame().size.width <= ui_design.EMPTY_LINE_MAX_PT + 4  # A label's frame is 2 pt wider on each side.


def test_under_reduce_motion_a_change_happens_at_once() -> None:
    done: list[str] = []
    ui_design.animate(Display(reduce_motion=True), ui_design.PANEL_S, lambda: done.append("now"))
    assert done == ["now"]


SENTINEL = "SENTINEL-dictated words about the 400 IM fix"


def test_a_views_error_is_logged_by_its_type_only() -> None:
    log = support.Logged()

    def fail() -> None:
        raise ValueError(SENTINEL)

    assert not logs.guarded("history.copy", fail)
    assert log.lines == [("error", "ui.error", {"where": "history.copy", "error_type": "ValueError"})]
    assert SENTINEL not in repr(log.lines)
    assert logs.guarded("history.copy", lambda: None)


def test_in_app_mode_the_logged_line_names_the_type_and_never_the_message(capsys: pytest.CaptureFixture[str]) -> None:
    logs.configure(Mode.APP)

    def fail() -> None:
        raise ValueError(SENTINEL)

    logs.guarded("history.fix", fail)
    (line,) = capsys.readouterr().out.splitlines()
    assert json.loads(line) | {"timestamp": ""} == {
        "event": "ui.error",
        "where": "history.fix",
        "error_type": "ValueError",
        "level": "error",
        "timestamp": "",
    }
    assert "SENTINEL" not in line


def _rows(n: int) -> list[Any]:
    return [ui_design.row(f"Row {k}", "What it does.", AppKit.NSSwitch.alloc().init()) for k in range(n)]


@pytest.mark.parametrize("n", [1, 2, 3])
def test_a_group_puts_a_hairline_between_rows_and_is_named_by_its_heading(n: int) -> None:
    box = ui_design.group(_rows(n), label="Dictation")
    views = box.contentView().arrangedSubviews()
    hairlines = [v for v in views if v.isKindOfClass_(AppKit.NSBox) and v.boxType() == AppKit.NSBoxSeparator]
    assert len(hairlines) == n - 1
    assert views[0] is not hairlines[0] if hairlines else True  # A row comes first, never a hairline.
    assert box.isAccessibilityElement()
    assert box.accessibilityRole() == AppKit.NSAccessibilityGroupRole
    assert box.accessibilityLabel() == "Dictation"


@pytest.mark.parametrize("contrasted", [False, True])
def test_a_group_draws_a_border_only_under_increase_contrast(contrasted: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui_design, "read_display", lambda: Display(increase_contrast=contrasted))
    box = ui_design.group(_rows(2), label="App")
    assert box.borderWidth() == (ui_design.BORDER_PT if contrasted else 0.0)
    assert box.borderColor() == AppKit.NSColor.separatorColor()


def test_a_row_puts_its_description_under_the_title_and_centres_the_control() -> None:
    made = ui_design.row("Sounds", "Short cues when it starts hearing you.", AppKit.NSSwitch.alloc().init())
    words, _gap, control = made.arrangedSubviews()
    title, line = words.arrangedSubviews()
    assert (title.stringValue(), line.stringValue()) == ("Sounds", "Short cues when it starts hearing you.")
    assert line.font().pointSize() == ui_design.font(Style.CALLOUT).pointSize()
    assert line.textColor() == AppKit.NSColor.secondaryLabelColor()
    made.setFrameSize_((560, 60))
    made.layoutSubtreeIfNeeded()
    assert made.alignment() == AppKit.NSLayoutAttributeCenterY
    assert control.frame().origin.y + control.frame().size.height / 2 == pytest.approx(
        words.frame().origin.y + words.frame().size.height / 2, abs=1
    )


@pytest.mark.parametrize(("width", "expected"), [(960.0, ui_design.COLUMN_PT), (560.0, 560.0 - 2 * ui_design.MARGIN)])
def test_a_column_is_at_most_640_wide_and_centred(width: float, expected: float) -> None:
    content = ui_design.vertical(_rows(2))
    holder = ui_design.column(content)
    window = AppKit.NSView.alloc().initWithFrame_(((0, 0), (width, 400)))
    window.widthAnchor().constraintEqualToConstant_(width).setActive_(True)  # A root view has no autoresizing.
    window.addSubview_(holder)
    ui_design.pin(holder, window)
    window.layoutSubtreeIfNeeded()
    frame = content.frame()
    assert frame.size.width == pytest.approx(expected, abs=0.5)
    assert frame.origin.x == pytest.approx((width - expected) / 2, abs=0.5)


class OlderButton:
    """A button from before macOS 26, which has no tintProminence and only a bezel colour."""

    def __init__(self) -> None:
        self.bezel: Any = "unset"

    def respondsToSelector_(self, _selector: bytes) -> bool:
        return False

    def setBezelColor_(self, color: Any) -> None:
        self.bezel = color


@pytest.mark.skipif(BEFORE_MACOS_26, reason="NSButton.setTintProminence: needs macOS 26")
def test_prominent_uses_tint_prominence_where_the_button_has_it() -> None:
    button = AppKit.NSButton.buttonWithTitle_target_action_("Turn On…", None, None)
    assert button.respondsToSelector_(b"setTintProminence:")  # PyObjC 13 has it, so the macOS 26 path is tested.
    ui_design.prominent(button)
    assert button.tintProminence() == AppKit.NSTintProminencePrimary
    ui_design.prominent(button, on=False)
    assert button.tintProminence() == AppKit.NSTintProminenceAutomatic
    assert button.bezelColor() is None


def test_prominent_falls_back_to_the_accent_bezel_before_macos_26() -> None:
    button = OlderButton()
    ui_design.prominent(button)
    assert button.bezel == AppKit.NSColor.controlAccentColor()
    violet = ui_design.color(ACCENT_FILL)
    ui_design.prominent(button, tint=violet)
    assert button.bezel is violet
    ui_design.prominent(button, on=False)
    assert button.bezel is None


def _rendered(view: Any, name: str, width: float = 220.0) -> None:
    view.setFrameSize_((width, max(view.fittingSize().height, ui_design.TILE_MIN_PT)))
    view.layoutSubtreeIfNeeded()
    support.keep_render(view, name)


def test_a_stat_tile_says_its_sentence_in_each_state() -> None:
    tile = ui_design.stat_tile("Today")
    assert tile.view.accessibilityLabel() == "Today, loading"
    assert not tile.bar.isHidden()
    assert tile.row.isHidden()
    _rendered(tile.view, "tile-loading")
    tile.set_value("1,240", "words", "Across 18 dictations")
    assert tile.view.accessibilityLabel() == "Today, 1,240 words, across 18 dictations"
    assert tile.view.accessibilityRole() == AppKit.NSAccessibilityStaticTextRole
    assert tile.bar.isHidden()
    assert not tile.footnote.isHidden()
    assert tile.value.font().pointSize() == ui_design.font(Style.LARGE_TITLE).pointSize()
    _rendered(tile.view, "tile-value")
    tile.set_unknown("Not enough yet", "Dictate for a second or more")
    assert tile.view.accessibilityLabel() == "Today, not enough yet, dictate for a second or more"
    assert tile.unit.isHidden()
    _rendered(tile.view, "tile-unknown")
    assert not any(part.isAccessibilityElement() for part in (tile.caption, tile.value, tile.unit, tile.footnote))
    # The tile is one element that reads its sentence, so nothing is read twice.
    assert not tile.view.accessibilityChildren()


def test_a_tile_with_an_accessory_is_a_group_whose_control_voiceover_can_reach() -> None:
    stepper = AppKit.NSStepper.alloc().init()
    tile = ui_design.stat_tile("Time saved", ui_design.horizontal([ui_design.label("vs typing at"), stepper]))
    tile.set_value("16", "hours", spoken="about 16 hours")
    assert tile.view.accessibilityRole() == AppKit.NSAccessibilityGroupRole
    assert tile.view.accessibilityLabel() == "Time saved, about 16 hours"
    children = [str(c.accessibilityRole()) for c in tile.view.accessibilityChildren()]
    # "vs typing at" and the stepper, so the tile's words are read once.
    assert children == ["AXStaticText", "AXIncrementor"]
    assert tile.footnote.isHidden()
    assert not tile.accessory.isHidden()
    _rendered(tile.view, "tile-accessory")


@pytest.mark.parametrize("contrasted", [False, True])
def test_a_tile_has_a_border_only_under_increase_contrast(contrasted: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui_design, "read_display", lambda: Display(increase_contrast=contrasted))
    tile = ui_design.stat_tile("All time")
    tile.set_value("48,302", "words", "Since 3 Nov")
    assert tile.view.borderWidth() == (ui_design.BORDER_PT if contrasted else 0.0)
    if contrasted:
        _rendered(tile.view, "tile-increase-contrast")


@pytest.mark.parametrize(("share", "kept"), [(-0.5, 0.0), (0.0, 0.0), (0.4, 0.4), (1.0, 1.0), (3.0, 1.0)])
def test_a_share_bar_clamps_its_share_and_is_not_read_out(share: float, kept: float) -> None:
    bar = ui_design.share_bar(share)
    assert bar.share == kept
    assert not bar.isAccessibilityElement()


def test_a_share_bar_fills_its_share_with_the_accent() -> None:
    bar = ui_design.share_bar(0.5)
    bar.setFrameSize_((160.0, ui_design.SHARE_BAR_PT))
    rep = bar.bitmapImageRepForCachingDisplayInRect_(bar.bounds())
    bar.cacheDisplayInRect_toBitmapImageRep_(bar.bounds(), rep)
    support.keep_render(bar, "share-bar")
    middle = rep.pixelsHigh() // 2
    filled = rep.colorAtX_y_(int(rep.pixelsWide() * 0.25), middle)
    track = rep.colorAtX_y_(int(rep.pixelsWide() * 0.75), middle)
    assert filled.alphaComponent() > track.alphaComponent()  # The accent at 0.85 over a faint track.


def test_an_identity_badge_is_a_silent_squircle_with_a_white_symbol() -> None:
    badge = ui_design.identity_badge("mic.fill", AppKit.NSColor.systemOrangeColor(), "Microphone")
    assert badge.cornerRadius() == ui_design.BADGE_RADIUS
    assert not badge.isAccessibilityElement()
    assert badge.fittingSize().width == ui_design.BADGE_PT
    _rendered(badge, "badge", width=ui_design.BADGE_PT)


def test_a_permission_card_is_one_group_named_by_its_title_and_has_no_fixed_height() -> None:
    badge = ui_design.identity_badge("accessibility", AppKit.NSColor.systemBlueColor())
    card = ui_design.permission_card(badge, "Accessibility")
    card.line.setStringValue_("Pastes your words where the cursor is.")
    card.trailing.addArrangedSubview_(AppKit.NSButton.buttonWithTitle_target_action_("Turn On…", None, None))
    assert card.view.isAccessibilityElement()
    assert card.view.accessibilityRole() == AppKit.NSAccessibilityGroupRole
    assert card.view.accessibilityLabel() == "Accessibility"
    fixed = [c for c in card.view.constraints() if c.firstAttribute() == AppKit.NSLayoutAttributeHeight]
    assert all(c.relation() == AppKit.NSLayoutRelationGreaterThanOrEqual for c in fixed)
    narrow = ui_design.permission_card(badge, "Input Monitoring")
    narrow.line.setStringValue_("Notices Right ⌥ in other apps. Never records your typing.")
    narrow.trailing.addArrangedSubview_(ui_design.label("Waiting for System Settings"))
    narrow.view.widthAnchor().constraintEqualToConstant_(420.0).setActive_(True)
    narrow.view.layoutSubtreeIfNeeded()
    assert narrow.view.fittingSize().height > ui_design.CARD_MIN_PT  # The why line wrapped instead of clipping.
    _rendered(card.view, "permission-card", width=560.0)
