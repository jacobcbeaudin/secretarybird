"""The dictation loop: wait for a key-down, dictate, serve the requests between dictations, repeat."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from secretarybird import dictation
from secretarybird.indicator import Indicator, NoticeKind, State
from secretarybird.interrupts import watchdog
from secretarybird.keys import KeyEvent, KeyKind
from secretarybird.logs import log, scrub
from secretarybird.microphone import NS_PER_S
from secretarybird.paste import Outcome
from secretarybird.requests import Request, RequestKind, Via

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from secretarybird.settings import Settings


IDLE_POLL_S = 0.25  # so Ctrl-C is never kept waiting
REQUEST_LATE_S = 1.0  # a later Paste last is copied, not pasted
MENU_WAIT_S = 2.0  # for the menu to close, then copy
HOTKEY_RELEASE_WAIT_S = 0.5  # for Control and Option to go up
PASTE_LAST_MAX_AGE_S = 600.0  # the hot key refuses an older one
REQUEST_POLL_S = 0.02
CLOCK_FORMAT = "%H:%M"
UNREAD = ("The clipboard is not put back", "Allow pasting from other apps in Privacy & Security.")


class Why(StrEnum):
    """Why a key-down was refused, in `press.dropped`."""

    BUSY = "busy"  # released before the loop was free
    PAUSED = "paused"
    LOADING = "loading"
    RECOVERY = "recovery"  # the recovery window is open


REFUSED: dict[Why, tuple[str, str]] = {  # (what happened, what to do)
    Why.BUSY: ("Still finishing the last dictation", "Hold the key again."),
    Why.PAUSED: ("Paused", "Resume from the menu bar."),
    Why.LOADING: ("Loading the speech model", "Try again in a moment."),
    Why.RECOVERY: ("Save your recovery key first", "Then hold the key again."),
}


def run(out: dictation.Outside, settings: Settings, entries: list[dictation.Entry]) -> None:
    """Wait for a key-down, dictate, repeat, until a stop raises KeyboardInterrupt. One thing at a time."""
    out.indicator.show(State.REST)
    told_unread = told_unsaved = False
    kept: KeyEvent | None = None
    join: dictation.Join | None = None
    busy: tuple[int, int] | None = None  # last key-down to its paste: a request then is dropped
    try:
        while True:
            out.check_stop()
            out.clipboard.poll()
            while kept is None and (request := out.next_request()) is not None:
                serve_request(request, out, settings, busy)
                join = None
            if kept is None:
                refreshed = refresh(out)
                down = out.next_key(min(IDLE_POLL_S, out.clipboard.due_in() or IDLE_POLL_S))
                if down is not None and join is not None:
                    join.saw(down)
                if down is None or down.kind is not KeyKind.DOWN or ignored(out):
                    continue
                free_at = refreshed if refreshed is not None and down.t < refreshed else None  # waited for the refresh
            else:
                down, kept, free_at = kept, None, out.now()
                if ignored(out):
                    continue
            out.presses.busy(on=True)
            begun: list[dictation.Entry] = []
            try:
                dictation.dictate(down, out, settings, alone=False, free_at=free_at, join=join, begun=begun.append)
            finally:  # a stop held until its end still counts and shows it; one that cut it short does not
                for entry in begun:
                    if not entry.stopped:
                        entries.append(entry)
                        dictation.report(entry, out, settings)
            [entry] = begun
            join = dictation.Join.after(entry)
            busy = (down.t, entry.posted_ns or out.now())
            if entry.unread and not told_unread:
                told_unread = True
                out.indicator.notice(*UNREAD, NoticeKind.GRANT)
            if entry.not_saved and not told_unsaved:
                told_unsaved = True
                out.indicator.notice(*dictation.not_saved_card(entry.not_saved), NoticeKind.INFO)
            kept = waiting(out, join)
    finally:
        out.presses.busy(on=False)
        out.wait(min(out.clipboard.due_in() or 0.0, settings.restore_delay_s))  # a slow app still reads the paste
        out.clipboard.restore_now()


def refresh(out: dictation.Outside) -> int | None:
    """Restart PortAudio if its device list went stale, under a watchdog; when it ended, or None."""
    limit_s = dictation.MIC_OPEN_LIMIT_S
    with watchdog(limit_s, dictation.hung(out, "restarting PortAudio", limit_s)):
        took = out.refresh_mic()
    if took is None:
        return None
    log.info("microphone.refreshed", portaudio_refresh_ms=took)
    return out.now()


def ignored(out: dictation.Outside) -> bool:
    """Whether a key-down starts nothing: paused, the recovery window open, or our own Settings page in front."""
    if out.paused():
        refuse(Why.PAUSED, out.indicator)
        return True
    if out.gated():
        refuse(Why.RECOVERY, out.indicator)
        return True
    if out.settings_shown():
        front = out.desktop.frontmost()
        if front is not None and out.desktop.own_bundle_id is not None and front.bundle_id == out.desktop.own_bundle_id:
            log.info("press.ignored_settings")
            out.indicator.show(State.REST)
            return True
    return False


def waiting(out: dictation.Outside, join: dictation.Join | None) -> KeyEvent | None:
    """The key-down that came while busy, if its key is still down; others are refused, chords dropped quietly."""
    candidate: KeyEvent | None = None
    while (event := out.next_key(0)) is not None:
        if join is not None:
            join.saw(event)
        if event.kind is KeyKind.DOWN:
            candidate = event
        elif event.kind is KeyKind.UP and candidate is not None:
            refuse(Why.BUSY, out.indicator)
            candidate = None
        elif event.kind is KeyKind.OTHER and candidate is not None:
            out.indicator.show(State.REST)
            candidate = None
    if candidate is not None and out.dictation_key.up():
        refuse(Why.BUSY, out.indicator)
        candidate = None
    out.presses.busy(on=False)
    return candidate


class CopiedWhy(StrEnum):
    """Why a request copied rather than pasted."""

    ASKED = "asked"  # Copy last
    LATE = "late"
    MENU = "menu"  # the menu stayed open
    NOT_PASTED = "not_pasted"  # paste.why_not_paste


def serve_request(request: Request, out: dictation.Outside, settings: Settings, busy: tuple[int, int] | None) -> None:
    """One Paste last, Copy last or Recent request, with the same paste as a dictation."""
    if request.kind in {RequestKind.COPY_SECRET, RequestKind.COPY_TEXT}:
        copy_secret(request, out)
        return
    asked = round(request.t * NS_PER_S)
    if busy is not None and busy[0] <= asked <= busy[1]:
        out.indicator.notice(*REFUSED[Why.BUSY], NoticeKind.DROPPED)
        tell_request(request, dictation="", seconds=None, outcome="dropped", copied_why="")
        return
    found = out.recent(request.dictation_id)
    if found is None:
        tell_request(request, dictation="", seconds=None, outcome="none", copied_why="")
        return
    age = None if found.time is None else round(out.wall() - found.time.timestamp(), 1)
    paste_asked = request.kind is RequestKind.PASTE
    if paste_asked and request.via is Via.HOTKEY and found.time is not None and (age or 0) > PASTE_LAST_MAX_AGE_S:
        out.indicator.notice(*old_card(found.time), NoticeKind.DROPPED)
        tell_request(request, dictation=found.id, seconds=age, outcome="refused", copied_why="")
        return
    late = (out.now() - asked) / NS_PER_S > REQUEST_LATE_S  # before the waits, which do not count
    why = CopiedWhy.ASKED if not paste_asked else CopiedWhy.LATE if late else None
    scrub.texts = (found.text,)
    try:
        if why is None and not wait_for(lambda: not out.menu_open(), MENU_WAIT_S, out):
            why = CopiedWhy.MENU
        if why is None and request.via is Via.HOTKEY:
            wait_for(lambda: not out.modifiers_down(), HOTKEY_RELEASE_WAIT_S, out)  # then pastes either way
        pasted = out.clipboard.paste(
            found.text,
            request.target,
            copy_reason=f"the request copies ({why})" if why is not None else "",
            restore_delay_s=settings.restore_delay_s,
            dictation=found.id,
        )
        if pasted.outcome == Outcome.COPIED and why is None:
            why = CopiedWhy.NOT_PASTED
        if pasted.outcome == Outcome.COPIED and paste_asked:
            out.indicator.show(State.COPIED)
        tell_request(request, dictation=found.id, seconds=age, outcome=str(pasted.outcome), copied_why=str(why or ""))
    finally:
        scrub.texts = ()


def copy_secret(request: Request, out: dictation.Outside) -> None:
    """A window's Copy: the recovery key concealed, any other text as it is."""
    scrub.texts = (request.secret,)
    try:
        copy = out.clipboard.copy_concealed if request.kind is RequestKind.COPY_SECRET else out.clipboard.copy
        copied = copy(request.secret)
    finally:
        scrub.texts = ()
    request.done(copied)


def tell_request(request: Request, **fields: object) -> None:
    if request.dictation_id is not None:
        log.info("ui.recent_paste", **fields)
    elif request.kind is RequestKind.PASTE:
        log.info("ui.paste_last", **fields)
    else:
        log.info("ui.copy_last", **fields)


def wait_for(done: Callable[[], bool], limit_s: float, out: dictation.Outside) -> bool:
    """Whether `done` came within `limit_s`."""
    deadline = out.now() + round(limit_s * NS_PER_S)
    while not done():
        if out.now() >= deadline:
            return False
        out.sleep(REQUEST_POLL_S)
    return True


def old_card(when: datetime) -> tuple[str, str]:
    return (f"The last dictation is from {when.astimezone().strftime(CLOCK_FORMAT)}", "Paste it from the menu.")


def refuse(why: Why, indicator: Indicator) -> None:
    """Refuse a key-down with its card. Any thread."""
    indicator.show(State.REST)
    indicator.notice(*REFUSED[why], NoticeKind.DROPPED)
    log.info("press.dropped", why=str(why))
