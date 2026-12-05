from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import AppKit
import pytest

from secretarybird import logs
from secretarybird.audio_devices import Device
from secretarybird.history import RecentEntry
from secretarybird.paste import App
from secretarybird.requests import Request, RequestKind, Via
from secretarybird.ui import design as ui_design
from secretarybird.ui import menubar
from secretarybird.ui.menubar import (
    CHOICES,
    SEPARATOR,
    Actions,
    Choice,
    Dot,
    Icon,
    Item,
    MenuBarMenu,
    Phase,
    Snapshot,
    Sources,
    Status,
    build,
)
from tests import support

if TYPE_CHECKING:
    from pathlib import Path

_files = support.only_tmp_files
NOW = datetime(2026, 3, 12, 14, 30, 0).astimezone()
NOTES = App("Notes", "com.apple.Notes")
SENTINEL = "zebra-sentinel-words"
CURLY = "Alex\u2019s iPhone Microphone"
BUILT_IN = Device("BuiltInMicrophoneDevice", "MacBook Pro Microphone", "bltn", 1)
IPHONE = Device("iphone-uid", CURLY, "ccwd", 1)
AIRPODS = Device("airpods-uid", "AirPods Pro", "blue", 1)


def entry(ident: str, ago: timedelta, text: str = "one two three", app: str = "Notes") -> RecentEntry:
    return RecentEntry(ident, NOW - ago, app, len(text.split()), text)


TWO_MIN = entry("d2", timedelta(minutes=2), " ".join(["word"] * 23))
YESTERDAY = RecentEntry("d1", datetime(2026, 3, 11, 16, 5).astimezone(), "Notes", 23, "x " * 23)


def snapshot(**changes: Any) -> Snapshot:
    base = Snapshot(
        status=Status(Phase.READY),
        recent=(TWO_MIN,),
        devices=(BUILT_IN, IPHONE),
        default_uid=BUILT_IN.uid,
    )
    return replace(base, **changes)


def top(items: tuple[Item, ...], choice: Choice) -> Item:
    return next(i for i in items if i.title == menubar.TITLES[choice])


def test_the_menu_is_a_status_line_then_eight_choices_in_five_groups_in_a_fixed_order() -> None:
    items = build(snapshot(), NOW)
    assert menubar.choices(items) == [
        "Paste Last Dictation",
        "Copy Last Dictation",
        "Paste Recent",
        "Microphone",
        "Pause Dictation",
        "Open Secretarybird",
        "Settings…",
        "Quit Secretarybird",
    ]
    assert len(menubar.choices(items)) == CHOICES
    assert [i for i, item in enumerate(items) if item.separator] == [1, 5, 8, 11]
    assert items[0].title == "Ready. Hold Right ⌥ to dictate."
    assert [(i.title, i.symbol) for i in items if i.symbol and i.dot is None] == [
        ("Paste Last Dictation", "doc.on.clipboard"),
        ("Copy Last Dictation", "doc.on.doc"),
        ("Paste Recent", "clock.arrow.circlepath"),
        ("Microphone", "mic"),
        ("Pause Dictation", "pause.circle"),
        ("Open Secretarybird", "macwindow"),
        ("Settings…", "gearshape"),
    ]
    assert [(i.key, i.modifiers) for i in items if i.key] == [
        ("v", ("control", "option")),
        ("x", ("control", "option")),
        (",", ("command",)),
        ("q", ("command",)),
    ]


@pytest.mark.parametrize(
    ("status", "words", "dot", "enabled"),
    [
        (Status(Phase.READY), "Ready. Hold Right ⌥ to dictate.", Dot.GREEN, False),
        (Status(Phase.READY, key="left_command"), "Ready. Hold Left ⌘ to dictate.", Dot.GREEN, False),
        (Status(Phase.RECORDING), "Recording…", Dot.GREEN, False),
        (Status(Phase.TRANSCRIBING), "Transcribing…", Dot.GREEN, False),
        (Status(Phase.LOADING), "Loading the speech model…", Dot.GREY, False),
        (Status(Phase.PAUSED), "Paused", Dot.GREY, False),
        (Status(Phase.NOT_RUNNING), "Not running. Open Secretarybird to see why.", Dot.SIGNAL, False),
        (
            Status(Phase.KEY_NOT_HEARD),
            "The dictation key is not heard: relaunch, or check Input Monitoring.",
            Dot.SIGNAL,
            False,
        ),
        (
            Status(Phase.SECURE_INPUT),
            "Secure input is on in another app: key shortcuts may not work, but holding the key should.",
            Dot.SIGNAL,
            False,
        ),
        (
            Status(Phase.NEEDS_ACCESSIBILITY),
            "Accessibility is off: words are copied, not pasted",
            Dot.SIGNAL,
            False,
        ),
        (Status(Phase.NEEDS_MICROPHONE), "Microphone is off: dictation cannot hear you", Dot.SIGNAL, False),
    ],
)
def test_the_status_line_says_the_state_with_its_dot(status: Status, words: str, dot: Dot, enabled: bool) -> None:
    line = build(snapshot(status=status), NOW)[0]
    assert (line.title, line.dot, line.enabled, line.click is not None) == (words, dot, enabled, enabled)


@pytest.mark.parametrize(
    ("phase", "title"),
    [(Phase.NEEDS_ACCESSIBILITY, "Turn On Accessibility…"), (Phase.NEEDS_MICROPHONE, "Turn On Microphone…")],
)
def test_a_missing_grant_says_its_state_then_offers_to_turn_it_on(phase: Phase, title: str) -> None:
    items = build(snapshot(status=Status(phase)), NOW)
    assert not items[0].enabled
    assert (items[1].title, items[1].enabled, items[1].click) == (title, True, menubar.Click(Choice.STATUS))
    assert items[2].separator
    assert len(menubar.choices(items)) == CHOICES  # The Turn On item joins the status group, not the choices.


def test_only_items_that_ask_for_more_carry_an_ellipsis() -> None:
    menus = [build(snapshot(status=Status(phase, paused=paused)), NOW) for phase in Phase for paused in (False, True)]
    choices = [
        item
        for items in menus
        for top_item in items
        for item in (top_item, *top_item.children)
        # A preview is cut with an ellipsis, so skip it.
        if item.click is not None and item.click.choice is not Choice.RECENT
    ]
    assert {i.title for i in choices if i.title.endswith("…")} <= menubar.ASKS_FOR_MORE
    assert "Show All in History" in {i.title for i in choices}


@pytest.mark.parametrize("previews", [True, False])
def test_paste_last_and_copy_last_show_the_age_app_and_words_in_both_preview_modes(previews: bool) -> None:
    today = build(snapshot(previews=previews), NOW)
    assert [top(today, c).subtitle for c in (Choice.PASTE_LAST, Choice.COPY_LAST)] == ["2 min ago, Notes, 23 words"] * 2
    older = build(snapshot(previews=previews, recent=(YESTERDAY,)), NOW)
    assert top(older, Choice.PASTE_LAST).subtitle == "Yesterday 16:05, Notes, 23 words"
    assert all(top(today, c).enabled for c in (Choice.PASTE_LAST, Choice.COPY_LAST))


def test_paste_last_and_copy_last_are_disabled_with_no_dictation_and_while_one_is_in_flight() -> None:
    empty = build(snapshot(recent=()), NOW)
    assert [(top(empty, c).enabled, top(empty, c).subtitle) for c in (Choice.PASTE_LAST, Choice.COPY_LAST)] == [
        (False, "No dictation yet"),
        (False, "No dictation yet"),
    ]
    for phase in (Phase.RECORDING, Phase.TRANSCRIBING, Phase.NOT_RUNNING, Phase.LOADING):
        busy = build(snapshot(status=Status(phase)), NOW)
        assert not top(busy, Choice.PASTE_LAST).enabled
        assert not any(c.enabled for c in top(busy, Choice.RECENT).children if c.click and c.click.value)


def test_a_hot_key_that_did_not_register_takes_its_key_off_the_item() -> None:
    items = build(snapshot(unavailable=frozenset({"paste_last"})), NOW)
    assert (top(items, Choice.PASTE_LAST).key, top(items, Choice.PASTE_LAST).modifiers) == ("", ())
    assert top(items, Choice.COPY_LAST).key == "x"


def test_recent_shows_five_previews_cut_at_forty_characters_then_show_all() -> None:
    long = entry("long", timedelta(minutes=2), "a" * 38 + " tail of the text " + SENTINEL, app="Slack")
    recent = (long, *(entry(f"e{n}", timedelta(hours=n)) for n in range(1, 7)))
    children = top(build(snapshot(recent=recent), NOW), Choice.RECENT).children
    assert len(children) == menubar.RECENT_COUNT + 2
    first = children[0]
    assert first.title == "a" * 38 + " t…"
    assert len(first.title) == menubar.PREVIEW_CHARS + 1
    assert (first.subtitle, first.tooltip, first.click) == (
        "2 min ago, Slack",
        long.text,
        menubar.Click(Choice.RECENT, "long"),
    )
    assert children[1].subtitle == "1 h ago, Notes"
    assert children[-2] == SEPARATOR
    assert children[-1].title == "Show All in History"


def test_recent_without_previews_shows_the_time_the_app_and_the_words_and_no_text() -> None:
    recent = (replace(TWO_MIN, app="Slack", time=datetime(2026, 3, 12, 10, 42).astimezone(), text=SENTINEL), YESTERDAY)
    children = top(build(snapshot(recent=recent, previews=False), NOW), Choice.RECENT).children
    assert [(c.title, c.subtitle, c.tooltip) for c in children[:2]] == [
        ("10:42, Slack, 23 words", "", ""),
        ("Yesterday 16:05, Notes, 23 words", "", ""),
    ]
    assert SENTINEL not in repr(children)


def test_recent_with_nothing_yet_says_so() -> None:
    children = top(build(snapshot(recent=()), NOW), Choice.RECENT).children
    assert [(c.title, c.enabled) for c in children if not c.separator] == [
        ("No dictation yet", False),
        ("Show All in History", True),
    ]


def test_the_microphone_list_has_the_default_first_and_a_check_on_the_chosen_one() -> None:
    children = top(build(snapshot(microphone=IPHONE.uid), NOW), Choice.MICROPHONE).children
    assert [(c.title, c.checked, c.click.value if c.click else None) for c in children] == [
        ("System Default (MacBook Pro Microphone)", False, ""),
        ("MacBook Pro Microphone", False, BUILT_IN.uid),
        (CURLY, True, IPHONE.uid),  # The curly apostrophe is kept exactly.
    ]
    default = top(build(snapshot(), NOW), Choice.MICROPHONE).children
    assert [c.checked for c in default] == [True, False, False]


def test_an_absent_chosen_microphone_is_not_connected_and_a_failed_one_did_not_start() -> None:
    absent = top(build(snapshot(microphone="gone", microphone_name="USB Mic"), NOW), Choice.MICROPHONE).children
    assert (absent[-1].title, absent[-1].checked) == ("USB Mic (not connected)", True)
    failed = top(build(snapshot(microphone=IPHONE.uid, failed=IPHONE.uid), NOW), Choice.MICROPHONE).children
    assert failed[-1].title == f"{CURLY} (did not start)"
    assert top(build(snapshot(default_uid=None), NOW), Choice.MICROPHONE).children[0].title == "System Default"


def pause_item(items: tuple[menubar.Item, ...]) -> menubar.Item:
    return next(i for i in items if i.click == menubar.Click(Choice.PAUSE))


def test_pause_says_what_a_click_does_and_has_no_check() -> None:
    paused = pause_item(build(snapshot(status=Status(Phase.PAUSED, paused=True)), NOW))
    assert (paused.title, paused.symbol, paused.checked) == ("Resume Dictation", "play.circle", False)
    running = pause_item(build(snapshot(), NOW))
    assert (running.title, running.symbol, running.checked) == ("Pause Dictation", "pause.circle", False)


@pytest.mark.parametrize("phase", [Phase.LOADING, Phase.NOT_RUNNING, Phase.RECORDING, Phase.TRANSCRIBING])
def test_pause_says_resume_and_resumes_while_paused_whatever_the_status_line_shows(phase: Phase) -> None:
    stand = StandIns(snap=snapshot(status=Status(phase, paused=True)))
    assert pause_item(build(stand.snap, NOW)).title == "Resume Dictation"
    click(stand.menu(), "Resume Dictation")
    assert stand.calls == ["pause False"]


@pytest.mark.parametrize(
    ("ago", "words"),
    [
        (timedelta(seconds=-5), "Just now"),
        (timedelta(seconds=59), "Just now"),
        (timedelta(minutes=1), "1 min ago"),
        (timedelta(minutes=59, seconds=59), "59 min ago"),
        (timedelta(hours=3), "3 h ago"),
        (timedelta(hours=14, minutes=30, seconds=1), "Yesterday 23:59"),
    ],
)
def test_ages_read_as_the_design_says(ago: timedelta, words: str) -> None:
    assert menubar.age_words(NOW - ago, NOW) == words


def test_from_two_days_ago_the_age_is_the_date_and_the_local_clock() -> None:
    assert menubar.age_words(datetime(2026, 3, 7, 14, 30).astimezone(), NOW) == "7 Mar 14:30"
    assert menubar.age_words(datetime(2025, 2, 6, 9, 5).astimezone(), NOW) == "6 Feb 2025 09:05"


def test_an_unknown_time_has_no_age_and_a_naive_time_is_local() -> None:
    assert menubar.age_words(None, NOW) == ""
    assert menubar.age_words(NOW.replace(tzinfo=None) - timedelta(minutes=2), NOW) == "2 min ago"
    assert ui_design.word_count(1) == "1 word"
    assert ui_design.word_count(48302) == "48,302 words"


@dataclass
class StandIns:
    snap: Snapshot = field(default_factory=snapshot)
    calls: list[str] = field(default_factory=list)
    posted: list[Request] = field(default_factory=list)
    log: support.Logged = field(default_factory=support.Logged)
    broken: bool = False

    def sources(self) -> Sources:
        def status() -> Status:
            if self.broken:
                raise ValueError(SENTINEL)
            return self.snap.status

        return Sources(
            status=status,
            recent=lambda: self.snap.recent,
            previews=lambda: self.snap.previews,
            devices=lambda: self.snap.devices,
            default_uid=lambda: self.snap.default_uid,
            microphone=lambda: (self.snap.microphone, self.snap.microphone_name),
            failed=lambda: self.snap.failed,
            unavailable=lambda: self.snap.unavailable,
        )

    def actions(self) -> Actions:
        def call(name: str) -> Any:
            return lambda *args: self.calls.append(" ".join([name, *map(repr, args)]))

        return Actions(
            post=self.posted.append,
            frontmost=lambda: NOTES,
            pause=call("pause"),
            choose_microphone=call("choose_microphone"),
            open_app=call("open_app"),
            open_settings=call("open_settings"),
            open_history=call("open_history"),
            set_up=call("set_up"),
            quit=call("quit"),
            menu_open=call("menu_open"),
            now=lambda: 42.0,
        )

    def menu(self) -> MenuBarMenu:
        made = MenuBarMenu(self.sources(), self.actions(), clock=lambda: NOW)
        made.target.menuNeedsUpdate_(made.menu)
        return made


def test_the_menu_builds_in_full_without_subtitles_before_macos_14_4(monkeypatch: pytest.MonkeyPatch) -> None:
    full = ns_titles(StandIns().menu().menu)
    monkeypatch.setattr(menubar, "SUBTITLES", False)
    menu = StandIns().menu().menu
    assert ns_titles(menu) == full
    assert ns_named(menu, "Paste Last Dictation").subtitle() is None
    assert ns_named(menu, "Paste Recent").submenu().itemAtIndex_(0).subtitle() is None


def ns_titles(menu: Any) -> list[str]:
    return ["---" if i.isSeparatorItem() else str(i.title()) for i in menu.itemArray()]


def ns_named(menu: Any, title: str) -> Any:
    return next(i for i in menu.itemArray() if str(i.title()) == title)


def test_the_menu_is_rebuilt_from_the_model_when_it_opens() -> None:
    stand = StandIns()
    made = stand.menu()
    menu = made.menu
    assert menu.delegate() is made.target
    assert not menu.autoenablesItems()
    assert ns_titles(menu) == [
        "Ready. Hold Right ⌥ to dictate.",
        "---",
        "Paste Last Dictation",
        "Copy Last Dictation",
        "Paste Recent",
        "---",
        "Microphone",
        "Pause Dictation",
        "---",
        "Open Secretarybird",
        "Settings…",
        "---",
        "Quit Secretarybird",
    ]
    paste = ns_named(menu, "Paste Last Dictation")
    assert (str(paste.keyEquivalent()), str(paste.subtitle())) == ("v", "2 min ago, Notes, 23 words")
    assert paste.keyEquivalentModifierMask() == AppKit.NSEventModifierFlagControl | AppKit.NSEventModifierFlagOption
    assert ns_named(menu, "Settings…").keyEquivalentModifierMask() == AppKit.NSEventModifierFlagCommand
    assert paste.image().accessibilityDescription() == "Paste Last Dictation"
    assert not menu.itemAtIndex_(0).isEnabled()
    assert menu.itemAtIndex_(0).image() is not None
    recent = ns_named(menu, "Paste Recent").submenu()
    assert ns_titles(recent) == [menubar.preview(TWO_MIN.text), "---", "Show All in History"]
    assert str(recent.itemAtIndex_(0).subtitle()) == "2 min ago, Notes"
    microphone = ns_named(menu, "Microphone").submenu()
    assert ns_titles(microphone) == ["System Default (MacBook Pro Microphone)", "MacBook Pro Microphone", CURLY]
    assert microphone.itemAtIndex_(0).state() == AppKit.NSControlStateValueOn
    stand.snap = replace(stand.snap, status=Status(Phase.PAUSED, paused=True), recent=())
    made.target.menuNeedsUpdate_(menu)
    resume = ns_named(menu, "Resume Dictation")
    assert resume.state() == AppKit.NSControlStateValueOff  # The title already says it, so there is no check mark.
    assert resume.image().accessibilityDescription() == "Resume Dictation"
    assert not ns_named(menu, "Paste Last Dictation").isEnabled()


def click(made: MenuBarMenu, title: str, menu: Any = None) -> None:
    item = ns_named(menu if menu is not None else made.menu, title)
    made.target.clicked_(item)


def test_paste_last_copy_last_and_a_recent_click_post_menu_requests() -> None:
    stand = StandIns(snap=snapshot(recent=(entry("abc", timedelta(minutes=1), "hello there"),)))
    made = stand.menu()
    click(made, "Paste Last Dictation")
    click(made, "Copy Last Dictation")
    click(made, "hello there", ns_named(made.menu, "Paste Recent").submenu())
    assert stand.posted == [
        Request(RequestKind.PASTE, NOTES, 42.0, Via.MENU, None),
        Request(RequestKind.COPY, NOTES, 42.0, Via.MENU, None),
        Request(RequestKind.PASTE, NOTES, 42.0, Via.MENU, "abc"),
    ]


def test_pause_microphone_and_the_rest_call_their_actions_and_log_no_names() -> None:
    stand = StandIns(snap=snapshot(devices=(BUILT_IN, IPHONE, AIRPODS)))
    made = stand.menu()
    microphones = ns_named(made.menu, "Microphone").submenu()
    click(made, "Pause Dictation")
    click(made, "AirPods Pro", microphones)
    click(made, "System Default (MacBook Pro Microphone)", microphones)
    click(made, "Show All in History", ns_named(made.menu, "Paste Recent").submenu())
    for title in ("Open Secretarybird", "Settings…", "Quit Secretarybird"):
        click(made, title)
    assert stand.calls == [
        "pause True",
        "choose_microphone 'airpods-uid' 'AirPods Pro'",
        "choose_microphone '' ''",
        "open_history",
        "open_app",
        "open_settings",
        "quit",
    ]
    assert stand.log.lines == [
        ("info", "ui.pause", {"paused": True}),
        ("info", "ui.microphone_chosen", {"kind": "bluetooth", "default": False}),
        ("info", "ui.microphone_chosen", {"kind": "built_in", "default": True}),
    ]
    assert "AirPods" not in repr(stand.log.lines)


def test_resume_and_the_turn_on_item() -> None:
    stand = StandIns(snap=snapshot(status=Status(Phase.PAUSED, paused=True)))
    made = stand.menu()
    click(made, "Resume Dictation")
    stand.snap = replace(stand.snap, status=Status(Phase.NEEDS_ACCESSIBILITY))
    made.target.menuNeedsUpdate_(made.menu)
    assert not made.menu.itemAtIndex_(0).isEnabled()
    assert made.menu.itemAtIndex_(1).isEnabled()
    made.target.clicked_(made.menu.itemAtIndex_(1))
    assert stand.calls == ["pause False", "set_up"]
    assert stand.log.lines == [("info", "ui.pause", {"paused": False})]


def test_opening_and_closing_the_menu_tells_the_loop() -> None:
    stand = StandIns()
    made = stand.menu()
    made.target.menuWillOpen_(made.menu)
    made.target.menuDidClose_(made.menu)
    assert stand.calls == ["menu_open True", "menu_open False"]


def test_a_source_that_fails_leaves_open_and_quit_and_logs_only_the_type() -> None:
    stand = StandIns(broken=True)
    made = stand.menu()
    assert ns_titles(made.menu) == ["Open Secretarybird", "---", "Quit Secretarybird"]
    click(made, "Quit Secretarybird")
    assert stand.calls == ["quit"]
    assert stand.log.lines == [("error", "ui.error", {"where": "menu.build", "error_type": "ValueError"})]


def test_an_action_that_fails_is_logged_by_its_type_and_the_menu_goes_on() -> None:
    stand = StandIns()
    made = MenuBarMenu(stand.sources(), replace(stand.actions(), quit=lambda: int(SENTINEL)), lambda: NOW)
    made.target.menuNeedsUpdate_(made.menu)
    click(made, "Quit Secretarybird")
    # An item left from an earlier, longer menu has a tag past the last action, so its click runs nothing.
    stale = AppKit.NSMenuItem.alloc().init()
    stale.setTag_(len(made._clicks))
    made.target.clicked_(stale)
    assert stand.posted == []
    assert stand.log.lines == [("error", "ui.error", {"where": "menu.quit", "error_type": "ValueError"})]


def test_no_dictated_text_reaches_a_log_line() -> None:
    text = f"private {SENTINEL} words"
    stand = StandIns(snap=snapshot(recent=(entry("s", timedelta(minutes=1), text),)))
    made = stand.menu()
    recent = ns_named(made.menu, "Paste Recent").submenu()
    # The cut preview is only in the menu, so the tooltip holds the full text.
    assert str(recent.itemAtIndex_(0).toolTip()) == text
    for item in [*made.menu.itemArray(), *recent.itemArray()]:
        if item.action() is not None:
            made.target.clicked_(item)
    stand.broken = True
    made.target.menuNeedsUpdate_(made.menu)
    rendered = [logs.LINES[event](dict(fields)) for _, event, fields in stand.log.lines]
    assert stand.log.lines
    assert SENTINEL not in repr(stand.log.lines) + repr(rendered)


def svg_stand() -> tuple[tuple[float, float, float], tuple[Any, ...], tuple[Any, ...], tuple[Any, ...]]:
    """Read the eye, arc, stem and base from the master icon."""
    root = ET.parse(support.REPO / "packaging" / "icon" / "master.svg").getroot()  # noqa: S314
    svg = "{http://www.w3.org/2000/svg}"
    number = re.compile(r"-?\d+(?:\.\d+)?")
    eye = next(c for c in root.iter(f"{svg}circle") if c.get("fill") == "#111114")
    group = next(g for g in root.iter(f"{svg}g") if g.get("stroke-width") == "10")
    arc_path = group.find(f"{svg}path")
    assert arc_path is not None
    values = [float(v) for v in number.findall(arc_path.get("d", ""))]
    arc = tuple(zip(values[::2], values[1::2], strict=True))
    stem, base = (
        ((float(line.get("x1", 0)), float(line.get("y1", 0))), (float(line.get("x2", 0)), float(line.get("y2", 0))))
        for line in group.findall(f"{svg}line")
    )
    return (float(eye.get("cx", 0)), float(eye.get("cy", 0)), float(eye.get("r", 0))), arc, stem, base


def svg_features() -> tuple[tuple[Any, ...], tuple[float, ...], tuple[Any, ...]]:
    """Read the lashes, capsule and beak from the master icon."""
    root = ET.parse(support.REPO / "packaging" / "icon" / "master.svg").getroot()  # noqa: S314
    ns = {"s": "http://www.w3.org/2000/svg"}
    number = re.compile(r"-?\d+(?:\.\d+)?")

    def points(d: str) -> tuple[tuple[float, float], ...]:
        values = [float(v) for v in number.findall(d)]
        return tuple(zip(values[::2], values[1::2], strict=True))

    lash_group = next(g for g in root.iter("{http://www.w3.org/2000/svg}g") if g.get("stroke-width") == "11")
    lashes = tuple(points(p.get("d", "")) for p in lash_group.findall("s:path", ns))
    capsule = next(r for r in root.iter("{http://www.w3.org/2000/svg}rect") if r.get("fill") == "#F4EFE6")
    beak = next(p for p in root.iter("{http://www.w3.org/2000/svg}path") if p.get("fill") == "#FF5A36")
    box = tuple(float(capsule.get(k, "0")) for k in ("x", "y", "width", "height"))
    # It is a capsule, so the code draws it with a radius of half its width.
    assert float(capsule.get("rx", "0")) == box[2] / 2
    return lashes, box, points(beak.get("d", ""))


def test_the_icon_is_the_whole_logo_drawn_from_the_master_svgs_features() -> None:
    lashes, capsule, beak = svg_features()
    assert lashes == menubar.LASHES
    assert capsule == menubar.CAPSULE
    assert beak == menubar.BEAK
    eye, arc, stem, base = svg_stand()
    assert (eye, arc, stem, base) == (menubar.EYE, menubar.STAND, menubar.STEM, menubar.BASE)


def coverage(image: Any, path: Path | None = None) -> list[list[float]]:
    """Return per-pixel alpha at 2x, top row first, and save it as a PNG to `path` when given."""
    side = int(menubar.ICON_PT * menubar.PIXELS_PER_PT)
    has_alpha, planar, bits, samples = True, False, 8, 4
    make = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_  # noqa: E501
    rep = make(None, side, side, bits, samples, has_alpha, planar, AppKit.NSDeviceRGBColorSpace, 0, 0)
    rep.setSize_((menubar.ICON_PT, menubar.ICON_PT))
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    image.drawInRect_(((0, 0), (menubar.ICON_PT, menubar.ICON_PT)))
    AppKit.NSGraphicsContext.restoreGraphicsState()
    if path is not None:
        rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(
            str(path),
            True,  # atomically
        )
    return [[float(rep.colorAtX_y_(x, y).alphaComponent()) for x in range(side)] for y in range(side)]


def test_each_icon_is_a_template_with_a_description_and_its_own_mark(tmp_path: Path) -> None:
    drawn = {}
    for icon in Icon:
        image = menubar.icon_image(icon)
        assert image.isTemplate()
        assert tuple(image.size()) == (menubar.ICON_PT, menubar.ICON_PT)
        assert str(image.accessibilityDescription()) == menubar.ICON_WORDS[icon]
        drawn[icon] = coverage(image, tmp_path / f"{icon.value}.png")
        assert (tmp_path / f"{icon.value}.png").stat().st_size > 0
    bird = drawn[Icon.BIRD]
    rows = [y for y, row in enumerate(bird) if any(a > 0.5 for a in row)]
    assert rows[-1] - rows[0] + 1 == pytest.approx(menubar.GLYPH_HEIGHT_PT * menubar.PIXELS_PER_PT, abs=2)
    filled = {icon: sum(a > 0.5 for row in pixels for a in row) for icon, pixels in drawn.items()}
    assert len(set(filled.values())) == len(Icon)  # Each variant differs from the bird.
    top_right = [row[-8:] for row in drawn[Icon.ATTENTION][:8]]
    assert any(a > 0.5 for row in top_right for a in row)


@pytest.mark.parametrize(
    ("phase", "icon", "dimmed"),
    [
        (Phase.READY, Icon.BIRD, False),
        (Phase.LOADING, Icon.BIRD, True),
        (Phase.RECORDING, Icon.BIRD, False),
        (Phase.TRANSCRIBING, Icon.BIRD, False),
        (Phase.PAUSED, Icon.PAUSED, False),
        (Phase.NEEDS_ACCESSIBILITY, Icon.ATTENTION, False),
        (Phase.NEEDS_MICROPHONE, Icon.ATTENTION, False),
        (Phase.SECURE_INPUT, Icon.ATTENTION, False),
        (Phase.NOT_RUNNING, Icon.ATTENTION, False),
        (Phase.KEY_NOT_HEARD, Icon.ATTENTION, False),
    ],
)
def test_each_phase_has_its_icon(phase: Phase, icon: Icon, dimmed: bool) -> None:
    assert (menubar.icon_for(phase), menubar.dimmed(phase)) == (icon, dimmed)


@support.screen
def test_the_status_item_shows_the_icon_and_follows_the_phase() -> None:
    AppKit.NSApplication.sharedApplication()
    stand = StandIns()
    bar = menubar.MenuBar(MenuBarMenu(stand.sources(), stand.actions(), lambda: NOW))
    try:
        button = bar.item.button()
        assert button.image() is bar.images[Icon.BIRD]
        assert str(button.toolTip()) == "Ready. Hold Right ⌥ to dictate."
        assert bar.item.menu() is bar.menu.menu
        stand.snap = replace(stand.snap, status=Status(Phase.LOADING))
        bar.refresh()
        assert (button.image() is bar.images[Icon.BIRD], button.appearsDisabled()) == (True, True)
        stand.snap = replace(stand.snap, status=Status(Phase.PAUSED))
        bar.refresh()
        assert (button.image() is bar.images[Icon.PAUSED], button.appearsDisabled()) == (True, False)
        support.spin(0.2)
        assert stand.log.lines == []
    finally:
        bar.remove()


def test_a_dictation_in_flight_under_another_phase_turns_off_paste_copy_and_recent() -> None:
    def enabled(status: Status) -> list[bool]:
        items = build(snapshot(status=status), NOW)
        choices = {Choice.PASTE_LAST, Choice.COPY_LAST}
        lasts = [item for item in items if item.click is not None and item.click.choice in choices]
        recent = next(item for item in items if item.title == menubar.TITLES[Choice.RECENT])
        return [item.enabled for item in (*lasts, recent.children[0])]

    assert enabled(Status(Phase.KEY_NOT_HEARD)) == [True] * 3
    assert enabled(Status(Phase.KEY_NOT_HEARD, in_flight=True)) == [False] * 3


@pytest.mark.parametrize(("unread", "words"), [(False, menubar.NO_DICTATION), (True, menubar.NOT_READ)])
def test_with_nothing_recent_the_last_items_say_whether_the_read_failed(unread: bool, words: str) -> None:
    items = build(snapshot(recent=(), unread=unread), NOW)
    choices = {Choice.PASTE_LAST, Choice.COPY_LAST}
    lasts = [item for item in items if item.click is not None and item.click.choice in choices]
    recent = next(item for item in items if item.title == menubar.TITLES[Choice.RECENT])
    assert [(item.subtitle, item.enabled) for item in lasts] == [(words, False)] * 2
    assert recent.children[0].title == words
