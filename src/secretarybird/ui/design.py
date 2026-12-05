"""Provide design tokens and shared components for every window. Use them on the main thread only."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import AppKit
import Quartz

if TYPE_CHECKING:
    from collections.abc import Callable


class Style(StrEnum):
    LARGE_TITLE = "NSFontTextStyleLargeTitle"  # 26 pt
    TITLE_2 = "NSFontTextStyleTitle2"  # 17 pt
    TITLE_3 = "NSFontTextStyleTitle3"  # 15 pt
    HEADLINE = "NSFontTextStyleHeadline"  # 13 pt bold
    BODY = "NSFontTextStyleBody"  # 13 pt
    CALLOUT = "NSFontTextStyleCallout"  # 12 pt
    SUBHEADLINE = "NSFontTextStyleSubheadline"  # 11 pt
    CAPTION = "NSFontTextStyleCaption1"  # 10 pt


DICTATED_LINE_HEIGHT = 1.3  # Line-height multiple for dictated text.


SPACE_XS = 4.0
SPACE_S = 8.0
SPACE_M = 12.0
SPACE_L = 16.0
MARGIN = 20.0  # Window margin.
SPACE_XL = 24.0
COLUMN_PT = 640.0  # Maximum width of a page's centred column.

ROW_DICTIONARY_PT = 32.0
ROW_SETTINGS_PT = 44.0
ROW_HISTORY_PT = 64.0


RADIUS_CARD = 16.0
RADIUS_KEYCAP = 5.0
KEYCAP_INSET_PT = 1.0  # Caption inset at the top and bottom.


@dataclass(frozen=True)
class Tone:
    """Hold a named colour as sRGB hex for light and dark, with their Increase Contrast variants."""

    name: str
    light: str
    dark: str
    contrast_light: str
    contrast_dark: str

    def pick(self, *, dark: bool, high_contrast: bool) -> str:
        if high_contrast:
            return self.contrast_dark if dark else self.contrast_light
        return self.dark if dark else self.light


ACCENT = Tone("SecretarybirdAccent", "#5B3DF5", "#9E8BFF", "#4321C9", "#B3A5FF")  # For onboarding and corrections only.
ACCENT_FILL = Tone("SecretarybirdAccentFill", "#5B3DF5", "#5B3DF5", "#4321C9", "#4321C9")  # Bezel under white text.
SIGNAL = Tone("SecretarybirdSignal", "#BD381C", "#FF8A5C", "#A3301A", "#FF9A70")  # Used only for a real problem.
TONES = (ACCENT, ACCENT_FILL, SIGNAL)

WHITE = "#FFFFFF"
LIGHT_WINDOW = "#ECECEC"  # windowBackgroundColor in light mode.
DARK_WINDOW = "#323232"  # windowBackgroundColor in dark mode.
DARK_CONTROL = "#1E1E1E"  # controlBackgroundColor in dark mode.
# The quaternary fill over the window as drawn on the macOS 26 SDK. Older SDKs draw #E6E6E6 and #383838.
LIGHT_BOX = "#F8F8F8"
DARK_BOX = "#242424"
TEXT_CONTRAST_MIN = 4.5  # WCAG AA minimum for body text.

_HIGH_CONTRAST_NAMES = (
    "NSAppearanceNameAccessibilityHighContrastAqua",
    "NSAppearanceNameAccessibilityHighContrastDarkAqua",
)
_DARK_NAMES = ("NSAppearanceNameDarkAqua", "NSAppearanceNameAccessibilityHighContrastDarkAqua")
_ALL_NAMES = ("NSAppearanceNameAqua", *_DARK_NAMES[:1], *_HIGH_CONTRAST_NAMES)
_SRGB_CHANNEL_MAX = 255.0
# Constants for WCAG 2 relative luminance, which uses the sRGB transfer function.
_LINEAR_KNEE = 0.04045
_LINEAR_SLOPE = 12.92
_CURVE_OFFSET = 0.055
_CURVE_SCALE = 1.055
_CURVE_POWER = 2.4
_LUMA = (0.2126, 0.7152, 0.0722)
_FLARE = 0.05


def rgb(hex_value: str) -> tuple[float, float, float]:
    """Convert a "#RRGGBB" value to three channels in 0..1."""
    digits = hex_value.removeprefix("#")
    red, green, blue = (int(digits[i : i + 2], 16) / _SRGB_CHANNEL_MAX for i in (0, 2, 4))
    return red, green, blue


def luminance(hex_value: str) -> float:
    """Return the WCAG 2 relative luminance of an sRGB colour."""

    def linear(channel: float) -> float:
        if channel <= _LINEAR_KNEE:
            return channel / _LINEAR_SLOPE
        return math.pow((channel + _CURVE_OFFSET) / _CURVE_SCALE, _CURVE_POWER)

    return sum(weight * linear(channel) for weight, channel in zip(_LUMA, rgb(hex_value), strict=True))


def contrast(foreground: str, background: str) -> float:
    """Return the WCAG 2 contrast ratio, from 1 to 21."""
    high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (high + _FLARE) / (low + _FLARE)


def ns_color(hex_value: str) -> Any:
    red, green, blue = rgb(hex_value)
    return AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(red, green, blue, 1.0)


def system_increase_contrast() -> bool:
    return bool(AppKit.NSWorkspace.sharedWorkspace().accessibilityDisplayShouldIncreaseContrast())


def appearance_of(appearance: Any) -> tuple[bool, bool]:
    """Return whether an appearance is dark and whether it is high contrast."""
    best = str(appearance.bestMatchFromAppearancesWithNames_([getattr(AppKit, n) for n in _ALL_NAMES]) or "")
    dark = best in {str(getattr(AppKit, n)) for n in _DARK_NAMES}
    # A named appearance never has the high-contrast variant, so the system option is read too.
    high_contrast = best in {str(getattr(AppKit, n)) for n in _HIGH_CONTRAST_NAMES} or system_increase_contrast()
    return dark, high_contrast


def color(tone: Tone) -> Any:
    """Return a dynamic NSColor that follows the appearance."""

    def provide(appearance: Any) -> Any:
        dark, high_contrast = appearance_of(appearance)
        return ns_color(tone.pick(dark=dark, high_contrast=high_contrast))

    return AppKit.NSColor.colorWithName_dynamicProvider_(tone.name, provide)


def success_color() -> Any:
    return AppKit.NSColor.systemGreenColor()


@dataclass(frozen=True)
class Display:
    reduce_motion: bool = False
    reduce_transparency: bool = False
    increase_contrast: bool = False


def read_display() -> Display:
    workspace = AppKit.NSWorkspace.sharedWorkspace()
    return Display(
        reduce_motion=bool(workspace.accessibilityDisplayShouldReduceMotion()),
        reduce_transparency=bool(workspace.accessibilityDisplayShouldReduceTransparency()),
        increase_contrast=bool(workspace.accessibilityDisplayShouldIncreaseContrast()),
    )


BORDER_PT = 1.0  # Box border width under Increase Contrast.


RESIZE_S = 0.100  # Pill resize duration.
FADE_S = 0.120
PANEL_S = 0.200  # Duration of an ease-out height change.
MOTION_CEILING_S = 0.300  # Nothing in the dictation path moves for longer than this.


def ease_out() -> Any:
    return Quartz.CAMediaTimingFunction.functionWithName_(Quartz.kCAMediaTimingFunctionEaseOut)


def animate(display: Display, seconds: float, change: Callable[[], None]) -> None:
    """Run `change` eased over `seconds`, or at once under Reduce Motion."""
    if display.reduce_motion:
        change()
        return

    def group(context: Any) -> None:
        context.setDuration_(seconds)
        context.setTimingFunction_(ease_out())
        context.setAllowsImplicitAnimation_(True)
        change()

    AppKit.NSAnimationContext.runAnimationGroup_(group)


EMPTY_SYMBOL_PT = 32.0
EMPTY_LINE_MAX_PT = 320.0
STATUS_DOT_PT = 8.0


def font(style: Style) -> Any:
    return AppKit.NSFont.preferredFontForTextStyle_options_(getattr(AppKit, style.value), {})


def mono(style: Style) -> Any:
    """Return the monospaced system font at a text style's size."""
    return AppKit.NSFont.monospacedSystemFontOfSize_weight_(font(style).pointSize(), AppKit.NSFontWeightRegular)


def digits(style: Style, weight: float = AppKit.NSFontWeightRegular) -> Any:
    """Return the system font at a text style's size, with fixed-width digits."""
    return AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(font(style).pointSize(), weight)


APP_NAME = "Secretarybird"
ELLIPSIS = "…"


def word_count(words: int) -> str:
    """Format a word count for display, such as "1 word" or "48,302 words"."""
    return "1 word" if words == 1 else f"{words:,} words"


def wrapping(field: Any) -> Any:
    """Let a wrapping label shrink to the window's width instead of widening the window."""
    field.setContentCompressionResistancePriority_forOrientation_(
        AppKit.NSLayoutPriorityDefaultLow, AppKit.NSLayoutConstraintOrientationHorizontal
    )
    return field


def set_symbol(image_view: Any, image: Any, *, animate: bool) -> None:
    """Swap a symbol with a Replace transition when possible, and plainly otherwise."""
    replace = getattr(AppKit, "NSSymbolReplaceContentTransition", None)
    window = image_view.window()
    on_screen = window is not None and bool(window.isVisible())  # A transition never completes offscreen.
    if (
        animate
        and on_screen
        and replace is not None
        and image_view.respondsToSelector_(b"setSymbolImage:withContentTransition:")
    ):
        image_view.setSymbolImage_withContentTransition_(image, replace.transition())
    else:
        image_view.setImage_(image)


class SBFlippedDocument(AppKit.NSView):
    """Serve as a scroll view's document view, flipped so that a page starts at the top."""

    def isFlipped(self) -> bool:
        return True


def scrolling(view: Any) -> Any:
    """Put `view` in a vertical scroll view, top-aligned and full width."""
    document = SBFlippedDocument.alloc().init()
    document.setTranslatesAutoresizingMaskIntoConstraints_(False)
    document.addSubview_(view)
    pin(view, document)
    scroll = AppKit.NSScrollView.alloc().init()
    scroll.setHasVerticalScroller_(True)
    scroll.setDrawsBackground_(False)
    scroll.setDocumentView_(document)
    clip = scroll.contentView()
    document.leadingAnchor().constraintEqualToAnchor_(clip.leadingAnchor()).setActive_(True)
    document.trailingAnchor().constraintEqualToAnchor_(clip.trailingAnchor()).setActive_(True)
    document.topAnchor().constraintEqualToAnchor_(clip.topAnchor()).setActive_(True)
    return scroll


def label(text: str, style: Style = Style.BODY, *, secondary: bool = False, wrapping: bool = False) -> Any:
    field = AppKit.NSTextField.wrappingLabelWithString_(text) if wrapping else AppKit.NSTextField.labelWithString_(text)
    field.setFont_(font(style))
    if secondary:
        field.setTextColor_(AppKit.NSColor.secondaryLabelColor())
    return field


def symbol(name: str, description: str, point_size: float | None = None) -> Any:
    """Return an SF Symbol with its accessibility description. Raise ValueError on an unknown name."""
    image = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, description)
    if image is None:
        raise ValueError(f"no SF Symbol named {name}")
    if point_size is not None:
        config = AppKit.NSImageSymbolConfiguration.configurationWithPointSize_weight_(
            point_size, AppKit.NSFontWeightRegular
        )
        image = image.imageWithSymbolConfiguration_(config)
    return image


@dataclass
class Keycap:
    """Show a key, such as "Right ⌥", in a rounded box sized by its caption."""

    view: Any  # The box sits behind and the caption on top.
    box: Any
    caption: Any

    def set_text(self, text: str, spoken: str, *, held: bool = False) -> None:
        """Set the caption and VoiceOver label, and light the cap while the key is held."""
        self.caption.setStringValue_(text)
        self.view.setAccessibilityLabel_(f"{spoken} key, held" if held else f"{spoken} key")
        lit = AppKit.NSColor.controlAccentColor() if held else AppKit.NSColor.quaternarySystemFillColor()
        self.box.setFillColor_(lit)
        self.caption.setTextColor_(
            AppKit.NSColor.alternateSelectedControlTextColor() if held else AppKit.NSColor.labelColor()
        )


def keycap(text: str, spoken: str) -> Keycap:
    # An NSBox ignores constraints into its content view, so the box sits behind the caption instead.
    caption = AppKit.NSTextField.labelWithString_(text)
    caption.setFont_(font(Style.SUBHEADLINE))
    box = AppKit.NSBox.alloc().init()
    box.setBoxType_(AppKit.NSBoxCustom)
    box.setCornerRadius_(RADIUS_KEYCAP)
    box.setBorderColor_(AppKit.NSColor.separatorColor())
    box.setTitlePosition_(AppKit.NSNoTitle)
    view = AppKit.NSView.alloc().init()
    view.addSubview_(box)
    view.addSubview_(caption)
    pin(box, view)
    pin(caption, view, (KEYCAP_INSET_PT, SPACE_XS, KEYCAP_INSET_PT, SPACE_XS))
    for part in (caption, view):
        part.setContentHuggingPriority_forOrientation_(
            AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationHorizontal
        )
    view.setAccessibilityElement_(True)
    view.setAccessibilityRole_(AppKit.NSAccessibilityStaticTextRole)
    made = Keycap(view, box, caption)
    made.set_text(text, spoken)
    return made


def empty_state(symbol_name: str, title: str, line: str) -> Any:
    """Build an empty state from a symbol, a title and a centred line."""
    image = AppKit.NSImageView.imageViewWithImage_(symbol(symbol_name, title, EMPTY_SYMBOL_PT))
    image.setContentTintColor_(AppKit.NSColor.secondaryLabelColor())
    words = label(line, secondary=True, wrapping=True)
    words.setAlignment_(AppKit.NSTextAlignmentCenter)
    words.setTranslatesAutoresizingMaskIntoConstraints_(False)
    words.widthAnchor().constraintLessThanOrEqualToConstant_(EMPTY_LINE_MAX_PT).setActive_(True)
    words.setPreferredMaxLayoutWidth_(EMPTY_LINE_MAX_PT)
    views = [image, label(title, Style.TITLE_3), words]
    stack = AppKit.NSStackView.stackViewWithViews_(views)
    stack.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
    stack.setAlignment_(AppKit.NSLayoutAttributeCenterX)
    stack.setSpacing_(SPACE_S)
    return stack


def vertical(views: list[Any], spacing: float = SPACE_M) -> Any:
    """Return a top-to-bottom stack, leading-aligned."""
    stack = AppKit.NSStackView.stackViewWithViews_(views)
    stack.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
    stack.setAlignment_(AppKit.NSLayoutAttributeLeading)
    stack.setSpacing_(spacing)
    return stack


def horizontal(views: list[Any], spacing: float = SPACE_S) -> Any:
    """Return a leading-to-trailing stack, centred vertically."""
    stack = AppKit.NSStackView.stackViewWithViews_(views)
    stack.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationHorizontal)
    stack.setAlignment_(AppKit.NSLayoutAttributeCenterY)
    stack.setSpacing_(spacing)
    return stack


def pin(view: Any, to: Any, insets: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)) -> None:
    """Pin `view`'s edges to `to`'s edges, with insets given as (top, leading, bottom, trailing)."""
    top, leading, bottom, trailing = insets
    view.setTranslatesAutoresizingMaskIntoConstraints_(False)
    for constraint in (
        view.topAnchor().constraintEqualToAnchor_constant_(to.topAnchor(), top),
        view.leadingAnchor().constraintEqualToAnchor_constant_(to.leadingAnchor(), leading),
        view.bottomAnchor().constraintEqualToAnchor_constant_(to.bottomAnchor(), -bottom),
        view.trailingAnchor().constraintEqualToAnchor_constant_(to.trailingAnchor(), -trailing),
    ):
        constraint.setActive_(True)


def card_box(content: Any) -> Any:
    """Return a card sized by `content`, with a quaternary fill and a border under Increase Contrast."""
    box = AppKit.NSBox.alloc().init()
    box.setBoxType_(AppKit.NSBoxCustom)
    box.setTitlePosition_(AppKit.NSNoTitle)
    box.setCornerRadius_(RADIUS_CARD)
    box.setBorderWidth_(BORDER_PT if read_display().increase_contrast else 0.0)
    box.setBorderColor_(AppKit.NSColor.separatorColor())
    box.setFillColor_(AppKit.NSColor.quaternarySystemFillColor())
    box.setContentViewMargins_((0.0, 0.0))
    box.setContentView_(content)
    pin(content, box)
    return box


def separator() -> Any:
    line = AppKit.NSBox.alloc().init()
    line.setBoxType_(AppKit.NSBoxSeparator)
    return line


def group(rows: list[Any], spacing: float = SPACE_S, label: str = "") -> Any:
    """Group rows in the System Settings style, with hairlines between them.

    `label` names the group for VoiceOver.
    """
    views: list[Any] = []
    for n, row in enumerate(rows):
        if n:
            views.append(separator())
        views.append(row)
    stack = vertical(views, spacing=spacing)
    stack.setEdgeInsets_(AppKit.NSEdgeInsets(SPACE_M, SPACE_L, SPACE_M, SPACE_L))
    for view in views:
        view.setTranslatesAutoresizingMaskIntoConstraints_(False)
        view.widthAnchor().constraintEqualToAnchor_constant_(stack.widthAnchor(), -2 * SPACE_L).setActive_(True)
    box = card_box(stack)
    if label:
        box.setAccessibilityElement_(True)
        box.setAccessibilityRole_(AppKit.NSAccessibilityGroupRole)
        box.setAccessibilityLabel_(label)
    return box


TILE_MIN_PT = 112.0
TILE_LOADING = (72.0, 28.0)  # Loading bar width and height.
TILE_LOADING_RADIUS = 6.0


@dataclass
class StatTile:
    """Show a number on Home with a caption, a value and unit, and a footnote or an accessory."""

    view: Any
    caption: Any
    value: Any
    unit: Any
    footnote: Any
    bar: Any
    row: Any  # Holds the value and unit.
    accessory: Any = None

    def set_value(self, value: str, unit: str, footnote: str = "", spoken: str = "") -> None:
        """Show a number. `spoken`, when given, replaces "value unit" for VoiceOver."""
        self.value.setStringValue_(value)
        self.value.setFont_(digits(Style.LARGE_TITLE, AppKit.NSFontWeightSemibold))
        self.value.setTextColor_(AppKit.NSColor.labelColor())
        self.unit.setStringValue_(unit)
        self.unit.setHidden_(not unit)
        self.footnote.setStringValue_(footnote)
        self._show(loading=False, footnote=bool(footnote))
        said = spoken or " ".join(p for p in (value, unit) if p)
        self._say(", ".join(p for p in (str(self.caption.stringValue()), said, _lower_first(footnote)) if p))

    def set_loading(self) -> None:
        self._show(loading=True, footnote=False)
        self._say(f"{self.caption.stringValue()}, loading")

    def set_unknown(self, title: str, line: str) -> None:
        """Show a title in place of a number that is not known yet, with the reason under it."""
        self.value.setStringValue_(title)
        self.value.setFont_(font(Style.TITLE_3))
        self.unit.setHidden_(True)
        self.footnote.setStringValue_(line)
        self._show(loading=False, footnote=True)
        self._say(f"{self.caption.stringValue()}, {_lower_first(title)}, {_lower_first(line)}")

    def _show(self, *, loading: bool, footnote: bool) -> None:
        self.bar.setHidden_(not loading)
        self.row.setHidden_(loading)
        if self.accessory is not None:
            self.accessory.setHidden_(loading)
            self.footnote.setHidden_(True)
        else:
            self.footnote.setHidden_(loading or not footnote)

    def _say(self, sentence: str) -> None:
        self.view.setAccessibilityLabel_(sentence)


def silent(*views: Any) -> None:
    """Hide views, and a text field's cell, from VoiceOver because their container speaks for them."""
    for view in views:
        view.setAccessibilityElement_(False)
        if view.respondsToSelector_(b"cell") and view.cell() is not None:
            view.cell().setAccessibilityElement_(False)


def _lower_first(text: str) -> str:
    """Lowercase the first letter, unless the word is an acronym."""
    return text[:1].lower() + text[1:] if text[:1].isupper() and not text[1:2].isupper() else text


def stat_tile(caption: str, accessory: Any = None) -> StatTile:
    """Return a stat tile in its loading state."""
    name = label(caption, Style.SUBHEADLINE, secondary=True)
    value = label("", Style.LARGE_TITLE)
    value.setFont_(digits(Style.LARGE_TITLE, AppKit.NSFontWeightSemibold))
    unit = label("", Style.BODY, secondary=True)
    value.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
    across = AppKit.NSLayoutConstraintOrientationHorizontal  # A long number truncates its unit before itself.
    value.setContentCompressionResistancePriority_forOrientation_(AppKit.NSLayoutPriorityDefaultHigh - 1, across)
    unit.setContentCompressionResistancePriority_forOrientation_(AppKit.NSLayoutPriorityDefaultLow, across)
    row = AppKit.NSStackView.stackViewWithViews_([value, unit])
    row.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationHorizontal)
    row.setAlignment_(AppKit.NSLayoutAttributeFirstBaseline)
    row.setSpacing_(SPACE_XS)
    # A taller tile's extra height goes below the row, not into the value.
    row.setHuggingPriority_forOrientation_(
        AppKit.NSLayoutPriorityDefaultHigh, AppKit.NSLayoutConstraintOrientationVertical
    )
    bar = AppKit.NSBox.alloc().init()
    bar.setBoxType_(AppKit.NSBoxCustom)
    bar.setTitlePosition_(AppKit.NSNoTitle)
    bar.setBorderWidth_(0.0)
    bar.setCornerRadius_(TILE_LOADING_RADIUS)
    bar.setFillColor_(AppKit.NSColor.quaternarySystemFillColor())
    bar.setTranslatesAutoresizingMaskIntoConstraints_(False)
    bar.widthAnchor().constraintEqualToConstant_(TILE_LOADING[0]).setActive_(True)
    bar.heightAnchor().constraintEqualToConstant_(TILE_LOADING[1]).setActive_(True)
    footnote = wrapping(label("", Style.CALLOUT, secondary=True, wrapping=True))
    parts = [name, row, bar, footnote] if accessory is None else [name, row, bar, accessory]
    stack = vertical(parts, spacing=SPACE_XS)
    stack.setDetachesHiddenViews_(True)
    stack.setEdgeInsets_(AppKit.NSEdgeInsets(SPACE_L, SPACE_L, SPACE_L, SPACE_L))
    box = card_box(stack)
    box.heightAnchor().constraintGreaterThanOrEqualToConstant_(TILE_MIN_PT).setActive_(True)
    silent(name, value, unit, footnote, bar)
    box.setAccessibilityElement_(True)
    role = AppKit.NSAccessibilityStaticTextRole if accessory is None else AppKit.NSAccessibilityGroupRole
    box.setAccessibilityRole_(role)
    tile = StatTile(box, name, value, unit, footnote, bar, row, accessory)
    tile.set_loading()
    return tile


BADGE_PT = 28.0
BADGE_RADIUS = 7.0
BADGE_SYMBOL_PT = 15.0
CARD_MIN_PT = 68.0  # The card grows when the line wraps.
CARD_PADDING = (14.0, SPACE_L)  # Vertical and horizontal padding.


def identity_badge(symbol_name: str, tint: Any, description: str = "", size: float = BADGE_PT) -> Any:
    """Return a white SF Symbol on a coloured squircle, as System Settings marks a pane.

    VoiceOver skips the badge.
    """
    scale = size / BADGE_PT
    badge = AppKit.NSBox.alloc().init()
    badge.setBoxType_(AppKit.NSBoxCustom)
    badge.setTitlePosition_(AppKit.NSNoTitle)
    badge.setCornerRadius_(BADGE_RADIUS * scale)
    badge.setFillColor_(tint)
    badge.setBorderWidth_(BORDER_PT if read_display().increase_contrast else 0.0)
    badge.setBorderColor_(AppKit.NSColor.separatorColor())
    badge.setContentViewMargins_((0.0, 0.0))
    image = AppKit.NSImageView.imageViewWithImage_(symbol(symbol_name, description, BADGE_SYMBOL_PT * scale))
    image.setContentTintColor_(AppKit.NSColor.whiteColor())
    holder = AppKit.NSView.alloc().init()
    badge.setContentView_(holder)
    holder.addSubview_(image)
    image.setTranslatesAutoresizingMaskIntoConstraints_(False)
    badge.setTranslatesAutoresizingMaskIntoConstraints_(False)
    for constraint in (
        image.centerXAnchor().constraintEqualToAnchor_(holder.centerXAnchor()),
        image.centerYAnchor().constraintEqualToAnchor_(holder.centerYAnchor()),
        badge.widthAnchor().constraintEqualToConstant_(size),
        badge.heightAnchor().constraintEqualToConstant_(size),
    ):
        constraint.setActive_(True)
    silent(badge, image)
    return badge


@dataclass
class PermissionCard:
    """Show one grant as a card with a badge, a name over a wrapping line, and a trailing slot."""

    view: Any
    name: Any
    line: Any
    trailing: Any  # The page fills this slot.


def permission_card(badge: Any, title: str) -> PermissionCard:
    """Return a permission card that VoiceOver reads as one group named `title`."""
    name = label(title, Style.HEADLINE)
    line = wrapping(label("", Style.CALLOUT, secondary=True, wrapping=True))
    words = vertical([name, line], spacing=2.0)
    trailing = horizontal([], spacing=SPACE_S)
    across = AppKit.NSLayoutConstraintOrientationHorizontal
    trailing.setContentHuggingPriority_forOrientation_(AppKit.NSLayoutPriorityDefaultHigh, across)
    trailing.setContentCompressionResistancePriority_forOrientation_(AppKit.NSLayoutPriorityDefaultHigh, across)
    row = horizontal([badge, words, spacer(), trailing], spacing=SPACE_M)
    top, side = CARD_PADDING
    row.setEdgeInsets_(AppKit.NSEdgeInsets(top, side, top, side))
    box = card_box(row)
    box.heightAnchor().constraintGreaterThanOrEqualToConstant_(CARD_MIN_PT).setActive_(True)
    box.setAccessibilityElement_(True)
    box.setAccessibilityRole_(AppKit.NSAccessibilityGroupRole)
    box.setAccessibilityLabel_(title)
    return PermissionCard(box, name, line, trailing)


SHARE_BAR_PT = 6.0
SHARE_FILL_ALPHA = 0.85


class SBShareBar(AppKit.NSView):
    """Draw a capsule track filled with the accent colour up to `share`, from 0 to 1."""

    share = 0.0

    def drawRect_(self, _rect: Any) -> None:
        bounds = self.bounds()
        radius = bounds.size.height / 2
        AppKit.NSColor.quaternarySystemFillColor().setFill()
        AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bounds, radius, radius).fill()
        if self.share <= 0:
            return
        width = max(bounds.size.height, bounds.size.width * self.share)
        AppKit.NSColor.controlAccentColor().colorWithAlphaComponent_(SHARE_FILL_ALPHA).setFill()
        filled = ((bounds.origin.x, bounds.origin.y), (width, bounds.size.height))
        AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(filled, radius, radius).fill()


def share_bar(share: float) -> Any:
    bar = SBShareBar.alloc().initWithFrame_(((0.0, 0.0), (SHARE_BAR_PT, SHARE_BAR_PT)))
    set_share(bar, share)
    bar.setTranslatesAutoresizingMaskIntoConstraints_(False)
    bar.heightAnchor().constraintEqualToConstant_(SHARE_BAR_PT).setActive_(True)
    bar.setAccessibilityElement_(False)  # The row speaks for it.
    return bar


def set_share(bar: Any, share: float) -> None:
    bar.share = min(1.0, max(0.0, share))
    bar.setNeedsDisplay_(True)


def section(title: str) -> Any:
    return label(title, Style.HEADLINE)


def row(title: str, description: str, *controls: Any) -> Any:
    """Return a settings row with the title over the description and controls at the trailing edge."""
    name = label(title)
    text = [name]
    if description:
        line = label(description, Style.CALLOUT, secondary=True, wrapping=True)
        line.setContentCompressionResistancePriority_forOrientation_(
            AppKit.NSLayoutPriorityDefaultLow, AppKit.NSLayoutConstraintOrientationHorizontal
        )
        text.append(line)
    words = vertical(text, spacing=SPACE_XS / 2)
    made = horizontal([words, spacer(), *controls], spacing=SPACE_S)
    made.setTranslatesAutoresizingMaskIntoConstraints_(False)
    made.heightAnchor().constraintGreaterThanOrEqualToConstant_(ROW_SETTINGS_PT).setActive_(True)
    return made


def spacer() -> Any:
    """Return a flexible gap that pushes the views after it to the end."""
    view = AppKit.NSView.alloc().init()
    view.setContentHuggingPriority_forOrientation_(1.0, AppKit.NSLayoutConstraintOrientationHorizontal)
    return view


def column(view: Any) -> Any:
    """Centre `view` in a column at most COLUMN_PT wide."""
    holder = AppKit.NSView.alloc().init()
    holder.addSubview_(view)
    view.setTranslatesAutoresizingMaskIntoConstraints_(False)
    fill = view.widthAnchor().constraintEqualToAnchor_constant_(holder.widthAnchor(), -2 * MARGIN)
    # Keep this below the window's own size priority. Above it, a capped column resized the window and the
    # sidebar kept moving it left.
    fill.setPriority_(AppKit.NSLayoutPriorityWindowSizeStayPut - 1)
    for constraint in (
        view.centerXAnchor().constraintEqualToAnchor_(holder.centerXAnchor()),
        view.widthAnchor().constraintLessThanOrEqualToConstant_(COLUMN_PT),
        view.leadingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(holder.leadingAnchor(), MARGIN),
        fill,
        view.topAnchor().constraintEqualToAnchor_constant_(holder.topAnchor(), SPACE_XL),
        view.bottomAnchor().constraintEqualToAnchor_constant_(holder.bottomAnchor(), -SPACE_XL),
    ):
        constraint.setActive_(True)
    return holder


def button(title: str, target: Any, action: str, key: str = "") -> Any:
    made = AppKit.NSButton.buttonWithTitle_target_action_(title, target, action)
    made.setKeyEquivalent_(key)
    return made


def prominent(button: Any, *, on: bool = True, tint: Any = None) -> Any:
    """Make `button` the view's one prominent button, or plain again with `on=False`."""
    shown_tint = (tint or AppKit.NSColor.controlAccentColor()) if on else None
    if button.respondsToSelector_(b"setTintProminence:"):  # Available from macOS 26.
        button.setTintProminence_(AppKit.NSTintProminencePrimary if on else AppKit.NSTintProminenceAutomatic)
        button.setBezelColor_(tint if on else None)
    else:
        button.setBezelColor_(shown_tint)
    return button


def announce(view: Any, text: str) -> None:
    """Ask VoiceOver to say `text` now."""
    AppKit.NSAccessibilityPostNotificationWithUserInfo(
        view,
        AppKit.NSAccessibilityAnnouncementRequestedNotification,
        {
            AppKit.NSAccessibilityAnnouncementKey: text,
            AppKit.NSAccessibilityPriorityKey: AppKit.NSAccessibilityPriorityHigh,
        },
    )


def status_color(*, ok: bool = False, signal: bool = False) -> Any:
    """Return green when all is well, SIGNAL for a real problem, and the secondary label colour otherwise."""
    if ok:
        return success_color()
    if signal:
        return color(SIGNAL)
    return AppKit.NSColor.secondaryLabelColor()
