"""Every clipboard call; the clipboard ends holding what it held before or the dictated text, or logged as empty."""

from __future__ import annotations

import threading
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING

from secretarybird.logs import log

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass(frozen=True)
class App:
    name: str
    bundle_id: str
    window: int | None = None  # top window number, never its title


ACCESS_DEFAULT, ACCESS_ASK, ACCESS_ALLOW, ACCESS_DENY = 0, 1, 2, 3  # NSPasteboardAccessBehavior
READABLE = frozenset({ACCESS_DEFAULT, ACCESS_ALLOW})  # a never-asked app reports Default
CONCEALED_CLEAR_S = 90.0  # clear a concealed item this long after, if nothing was copied since
NS_PER_S = 1_000_000_000
RESTORED_DIGITS = 1  # `late_ms` to 0.1 ms
LOCK_WAIT_S = 1.0  # a `restore_now` from another thread waits this long for a stuck clipboard call


@dataclass(frozen=True)
class Desktop:
    """What the paste touches, as plain functions."""

    frontmost: Callable[[], App | None]
    accessibility: Callable[[], bool]
    save: Callable[[], object]
    write: Callable[[str, bool], int]  # (text, transient) -> change count
    count: Callable[[], int]
    restore: Callable[[object], None]
    post: Callable[[], None]
    own_bundle_id: str | None = None  # None unbundled
    access: Callable[[], int] = lambda: ACCESS_DEFAULT
    concealed: Callable[[object], bool] = lambda _saved: False  # org.nspasteboard.ConcealedType
    clear: Callable[[], None] = lambda: None


REPLACEMENT = "\ufffd"
SURROGATES = ("\ud800", "\udfff")  # NSPasteboard refuses what UTF-8 cannot encode

NOT_SAVED = object()


class Outcome(StrEnum):
    PASTED = "pasted"
    COPIED = "copied"
    EMPTY = "empty"
    FAILED = "failed"


@dataclass(frozen=True)
class Pasted:
    outcome: Outcome
    reason: str = ""
    posted_ns: int | None = None
    unread: bool = False  # macOS asks or denies, so nothing is restored
    joined: bool = False  # pasted after its `lead`


class RestoreResult(StrEnum):
    """What came of a restore, in `clipboard.restored`."""

    RESTORED = "restored"
    CHANGED = "changed"  # copied since: the new contents are kept
    UNREAD = "unread"  # change count unreadable: left as it is
    FAILED = "failed"  # could not put back: the text is left on it
    EMPTIED = "emptied"  # could not put back nor write the text again: left empty


class Stage(StrEnum):
    """Where the one restore stands; no `Pending` is idle."""

    SAVED = "saved"  # held before the write; `ours` is an inherited write's, or None
    WRITTEN = "written"  # the text is on it, not yet posted: due at once
    DUE = "due"  # posted: restore at `due_ns`
    CLEAR = "clear"  # given back: clear a concealed item at `due_ns`


@dataclass
class Pending:
    """The one restore still to come."""

    saved: object = field(repr=False)
    ours: int | None  # the change count of the write to restore over
    due_ns: int
    dictation: str
    concealed: bool
    text: str = field(default="", repr=False)  # written again if a restore fails
    stage: Stage = Stage.DUE


def why_not_paste(target: App | None, desktop: Desktop) -> str:
    """Why the text must be copied rather than pasted, or ""."""
    try:
        front, granted = desktop.frontmost(), desktop.accessibility()
    except Exception as error:  # cannot tell where the text would go: copy it
        return f"the frontmost app or the Accessibility grant could not be read ({type(error).__name__})"
    if front is None or target is None:
        return "the frontmost app could not be read"
    if desktop.own_bundle_id is not None and front.bundle_id == desktop.own_bundle_id:  # never into Secretarybird
        return f"{front.name} itself is frontmost, so the text is not pasted into it"
    if (front.name, front.bundle_id) != (target.name, target.bundle_id):
        return f"the frontmost app changed from {target.name} to {front.name}"
    if front.window != target.window:  # another Slack channel's window, another mail draft
        return f"the front window of {front.name} changed"
    if not granted:
        return "Accessibility is not granted, so the paste cannot be posted"
    return ""


def for_the_clipboard(text: str) -> tuple[str, int]:
    """The text with each lone surrogate as U+FFFD, and how many were replaced."""
    low, high = SURROGATES
    replaced = sum(low <= char <= high for char in text)
    if not replaced:
        return text, 0
    return "".join(REPLACEMENT if low <= char <= high else char for char in text), replaced


def replaced_note(count: int) -> str:
    """The reason's note for replaced characters: a count, never the text."""
    many = count != 1
    return (
        f"{count} character{'s' if many else ''} of the text could not be encoded as UTF-8 "
        f"and {'were' if many else 'was'} written to the clipboard as U+FFFD"
    )


class Clipboard:
    """The paste, the copy and the one pending restore. Loop thread only, except `restore_now` at a hang or quit."""

    def __init__(
        self,
        desktop: Desktop,
        now: Callable[[], int],
        shield: Callable[[], AbstractContextManager[object]],
    ) -> None:
        self.desktop, self._now, self._shield = desktop, now, shield
        self.pending: Pending | None = None
        self._lock = threading.RLock()  # `restore_now` may come from another thread

    def paste(
        self,
        text: str,
        target: App | None,
        *,
        copy_reason: str,
        restore_delay_s: float,
        on_posted: Callable[[], None] = lambda: None,
        dictation: str = "",
        lead: str = "",
    ) -> Pasted:
        """`on_posted` runs once Cmd+V is posted; it must return at once and not raise."""
        text, replaced = for_the_clipboard(text)
        with self._lock:
            pasted = self._paste(text, target, copy_reason, restore_delay_s, on_posted, dictation, lead)
        if not replaced:
            return pasted
        return replace(pasted, reason="; ".join(note for note in (pasted.reason, replaced_note(replaced)) if note))

    def copy(self, text: str) -> bool:
        """An ordinary copy, left on the clipboard; whether it was written."""
        self.restore_now()  # first, so this write is never restored over
        with self._lock, self._shield():
            _ours, error, _emptied = _write(for_the_clipboard(text)[0], NOT_SAVED, self.desktop, transient=False)
        return not error

    def copy_concealed(self, text: str) -> bool:
        """Copy a secret, concealed and cleared after CONCEALED_CLEAR_S; whether it was written."""
        self.restore_now()  # first, so this write is never restored over
        with self._lock:
            with self._shield():
                ours, error, _emptied = _write(text, NOT_SAVED, self.desktop, transient=True)
            if error:
                return False
            due = self._now() + round(CONCEALED_CLEAR_S * NS_PER_S)
            self.pending = Pending(NOT_SAVED, ours, due, "", concealed=True, stage=Stage.CLEAR)
            return True

    def due_in(self) -> float | None:
        pending = self.pending
        if pending is None:
            return None
        return max(0.0, (pending.due_ns - self._now()) / NS_PER_S)

    def poll(self) -> None:
        with self._lock:
            pending = self.pending
            if pending is not None and self._now() >= pending.due_ns:
                with self._shield():
                    self._settle(pending)

    def restore_now(self, *, shielded: bool = True) -> None:
        """Waits at most LOCK_WAIT_S for a call in flight. Raises only a stop held by the shield; unshielded, never.

        From a thread other than the loop's, pass `shielded=False`: the loop's shield would raise its stop there.
        """
        if not self._lock.acquire(timeout=LOCK_WAIT_S):
            log.warning("clipboard.busy", waited_s=LOCK_WAIT_S)
            return
        try:
            pending = self.pending
            if pending is None:
                return
            with suppress(Exception), self._shield() if shielded else nullcontext():
                if pending.stage is not Stage.CLEAR:
                    self._settle(pending)
                if self.pending is not None:  # no later poll will clear it
                    self._settle(self.pending)
            self.pending = None
        finally:
            self._lock.release()

    def _paste(
        self,
        text: str,
        target: App | None,
        copy_reason: str,
        restore_delay_s: float,
        on_posted: Callable[[], None],
        dictation: str,
        lead: str,
    ) -> Pasted:
        if not text:
            return Pasted(Outcome.EMPTY, "nothing was heard")
        saved, problem, unread = self._save(dictation)  # held in `pending` from here, so any exit gives it back
        reason = copy_reason or why_not_paste(target, self.desktop) or problem
        joined = bool(lead) and not reason
        if joined:
            text = lead + text
        with self._shield():
            ours, error, emptied = _write(text, saved, self.desktop, transient=not reason and not unread)
            if not error and self.pending is not None:  # due at once, should a stop come before the post
                self.pending = replace(self.pending, stage=Stage.WRITTEN, ours=ours, text=text, due_ns=self._now())
        if error:
            self.pending = None
            left = ", and it is left empty" if emptied else ""
            return Pasted(Outcome.FAILED, f"the clipboard could not be written ({error}){left}")
        if reason:
            self.pending = None  # a copy is meant to stay
            return Pasted(Outcome.COPIED, reason)
        try:
            self.desktop.post()
        except Exception as failure:  # never retry: it could paste twice
            self.pending = None
            return Pasted(Outcome.COPIED, f"the paste could not be posted ({type(failure).__name__})")
        except BaseException:  # a stop: Cmd+V may be out, so the app gets its usual time to read the text
            self._posted(restore_delay_s)
            raise
        posted = self._now()
        pending = self._posted(restore_delay_s)
        on_posted()
        if unread:
            return Pasted(Outcome.PASTED, UNREAD_NOTE, posted, unread=True, joined=joined)
        if pending is not None:
            with suppress(Exception):
                pending.concealed = bool(self.desktop.concealed(saved))
        return Pasted(Outcome.PASTED, "", posted, joined=joined)

    def _posted(self, restore_delay_s: float) -> Pending | None:
        """Due `restore_delay_s` from now."""
        if self.pending is not None:
            due = self._now() + round(restore_delay_s * NS_PER_S)
            self.pending = replace(self.pending, stage=Stage.DUE, due_ns=due)
        return self.pending

    def _save(self, dictation: str) -> tuple[object, str, bool]:
        """(save, copy reason, unread): the pending save if nothing was copied since, else a fresh one."""
        pending, self.pending = self.pending, None  # inherited or dropped
        if pending is not None and pending.stage is not Stage.CLEAR:
            try:
                if self.desktop.count() == pending.ours:
                    self.pending = replace(pending, dictation=dictation, stage=Stage.SAVED, due_ns=self._now())
                    return pending.saved, "", False
            except Exception as error:  # cannot tell if the user copied since: save afresh
                log.warning("clipboard.count_failed", error_type=type(error).__name__)
        try:
            readable = self.desktop.access() in READABLE
        except Exception as error:  # read as before the setting existed
            log.warning("clipboard.access_failed", error_type=type(error).__name__)
            readable = True
        if not readable:
            return NOT_SAVED, "", True
        try:
            saved = self.desktop.save()
        except Exception:
            return NOT_SAVED, "the clipboard could not be saved first, so it is not pasted over", False
        self.pending = Pending(saved, None, self._now(), dictation, concealed=False, stage=Stage.SAVED)
        return saved, "", False

    def _settle(self, pending: Pending) -> None:
        """Restore `pending` and log it, or clear a concealed item still ours."""
        self.pending = None
        if pending.ours is None:  # saved, never written over
            return
        if pending.stage is Stage.CLEAR:
            with suppress(Exception):
                if self.desktop.count() == pending.ours:
                    self.desktop.clear()
            return
        now = self._now()
        result, error_type = _restore(pending.text, pending.saved, pending.ours, self.desktop)
        log.info(
            "clipboard.restored",
            dictation=pending.dictation,
            late_ms=round((now - pending.due_ns) / 1e6, RESTORED_DIGITS),
            still_ours=result in {RestoreResult.RESTORED, RestoreResult.FAILED, RestoreResult.EMPTIED},
            result=str(result),
            error_type=error_type,
        )
        if result is RestoreResult.RESTORED and pending.concealed:
            with suppress(Exception):
                due = now + round(CONCEALED_CLEAR_S * NS_PER_S)
                self.pending = replace(pending, ours=self.desktop.count(), due_ns=due, stage=Stage.CLEAR)


UNREAD_NOTE = "the clipboard was not read (macOS asks or denies it for this app), so it is not restored"


def _write(text: str, saved: object, desktop: Desktop, *, transient: bool) -> tuple[int, str, bool]:
    """Write the text: (change count, "", False) or (0, error type, whether the clipboard was left empty)."""
    try:
        return desktop.write(text, transient), "", False
    except Exception as error:  # a failed write cleared the clipboard
        error_type = type(error).__name__  # never the message: it could quote the text or the clipboard
        if saved is NOT_SAVED:
            _left_empty("write", error_type, "")
            return 0, error_type, True
        try:
            desktop.restore(saved)
        except Exception as second:
            _left_empty("write", error_type, type(second).__name__)
            return 0, error_type, True
        return 0, error_type, False


def _restore(text: str, saved: object, ours: int, desktop: Desktop) -> tuple[RestoreResult, str]:
    """Put the saved clipboard back if it still holds our write."""
    try:
        changed = desktop.count() != ours
    except Exception as error:  # cannot tell if the user copied since: leave it
        return RestoreResult.UNREAD, type(error).__name__
    if changed:
        return RestoreResult.CHANGED, ""
    try:
        desktop.restore(saved)
    except Exception as error:  # a failed restore cleared the clipboard: write the text again
        try:
            desktop.write(text, False)
        except Exception as second:
            _left_empty("restore", type(error).__name__, type(second).__name__)
            return RestoreResult.EMPTIED, type(error).__name__
        return RestoreResult.FAILED, type(error).__name__
    return RestoreResult.RESTORED, ""


def _left_empty(after: str, error_type: str, second_type: str) -> None:
    """The one way the clipboard ends neither as it was nor holding the text."""
    log.error("clipboard.left_empty", after=after, error_type=error_type, second_error_type=second_type)
