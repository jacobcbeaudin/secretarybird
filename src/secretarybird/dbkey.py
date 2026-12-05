"""The history's key: made, kept in the Keychain, shown as a recovery key, restored; the start-up rule."""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from secretarybird import store
from secretarybird.logs import log

if TYPE_CHECKING:
    from pathlib import Path

KEY_ACCOUNT = "secretarybird.db"
PENDING_ACCOUNT = "secretarybird.db pending"  # a rotation's new key, from older versions
REPLACED_ACCOUNT = "secretarybird.db replaced"  # the main value a restore replaced; never read by the app
KEY_BYTES = 32
GROUP_CHARS = 4
CHECK_CHARS = 4  # the last group: base32(sha256(key))
BODY_CHARS = 52  # base32 of 32 bytes, unpadded
GROUPS_PER_LINE = 7
LOOKALIKES = str.maketrans({"0": "O", "1": "I", "8": "B"})  # digits not in base32, read as letters
FINGERPRINT_CONTEXT = b"secretarybird confirmed"
FINGERPRINT_BYTES = 4  # short, so it says nothing useful about the key


@dataclass(frozen=True)
class Key:
    """The history's 32-byte key in memory; its hex goes only to the pragma and the Keychain, never to a log."""

    raw: bytes = field(repr=False)

    @classmethod
    def new(cls) -> Key:
        return cls(secrets.token_bytes(KEY_BYTES))

    @classmethod
    def from_hex(cls, text: str) -> Key | None:
        if not store.KEY_HEX.fullmatch(text):
            return None
        return cls(bytes.fromhex(text))

    def hex(self) -> str:
        return self.raw.hex()

    def recovery(self) -> str:
        """Base32 of the key plus a checksum, in dashed groups of four."""
        body = base64.b32encode(self.raw).decode("ascii").rstrip("=")
        check = base64.b32encode(hashlib.sha256(self.raw).digest()).decode("ascii")[:CHECK_CHARS]
        chars = body + check
        return "-".join(chars[at : at + GROUP_CHARS] for at in range(0, len(chars), GROUP_CHARS))

    def recovery_lines(self) -> tuple[str, str]:
        groups = self.recovery().split("-")
        return "-".join(groups[:GROUPS_PER_LINE]), "-".join(groups[GROUPS_PER_LINE:])

    def last_group(self) -> str:
        return self.recovery().rsplit("-", 1)[1]


def canonical(text: str) -> str:
    """Typed text as recovery key characters."""
    return re.sub(r"[^A-Z2-7]", "", text.upper().translate(LOOKALIKES))


def parse(text: str) -> Key | None:
    """The key a typed recovery key stands for; None for a typo."""
    chars = canonical(text)
    if len(chars) != BODY_CHARS + CHECK_CHARS:
        return None
    padding = "=" * (-BODY_CHARS % 8)
    try:
        raw = base64.b32decode(chars[:BODY_CHARS] + padding)
    except ValueError:
        return None
    key = Key(raw)
    if len(raw) != KEY_BYTES or canonical(key.recovery()) != chars:  # also catches the 52nd character's spare bit
        return None
    return key


def fingerprint(key: Key) -> str:
    """Hash prefix of a confirmed key, for state.json."""
    return hashlib.sha256(FINGERPRINT_CONTEXT + key.raw).digest()[:FINGERPRINT_BYTES].hex()


STATUS_NAMES = {
    -25291: "errSecNotAvailable",
    -25293: "errSecAuthFailed",
    -25299: "errSecDuplicateItem",
    -25300: "errSecItemNotFound",
    -25308: "errSecInteractionNotAllowed",
    -128: "errSecUserCanceled",
    -34018: "errSecMissingEntitlement",
}


@dataclass(frozen=True)
class Item:
    value: str = field(repr=False)
    modified: datetime | None = None  # the item's mdat


class KeychainError(Exception):
    """A failed Keychain call: the status, never a value."""

    def __init__(self, status: int) -> None:
        self.status = status
        self.name = STATUS_NAMES.get(status, f"OSStatus {status}")
        super().__init__(self.name)


class Keychain(Protocol):
    def read(self, account: str) -> Item | None: ...
    def add(self, account: str, value: str) -> None: ...
    def update(self, account: str, value: str) -> None: ...
    def delete(self, account: str) -> None: ...


class Outcome(StrEnum):
    OPEN = "open"
    FIRST_RUN = "first_run"
    ASK = "ask"  # no Keychain key opens the history
    CANNOT_OPEN = "cannot_open"


LEFTOVER_WAL = "Move secretarybird.db-wal and -shm out of the folder, then Relaunch."
OPEN_THE_APP_ONCE = "Open Secretarybird.app once: it makes the history's encryption key."
OPEN_THE_APP = "Open Secretarybird.app: it finishes changing the history's encryption key."
OPEN_THE_APP_TO_RESTORE = "Open Secretarybird.app to restore the history's encryption key."
NOT_A_KEY = "The Keychain item is not a Secretarybird encryption key."


@dataclass(frozen=True)
class Started:
    outcome: Outcome
    key: Key | None = None
    reason: str = ""  # cannot open: why, and what to do
    changed: bool = False  # made or promoted: a saved recovery key may be stale
    since: datetime | None = None


def cannot(reason: str) -> Started:
    return Started(Outcome.CANNOT_OPEN, reason=reason)


def keychain_failed(error: KeychainError) -> Started:
    return cannot(f"The Keychain could not be read or written ({error.name}); Relaunch to try again.")


def history_failed(error: BaseException) -> Started:
    if isinstance(error, store.SchemaError):
        return cannot(str(error))
    return cannot(f"The history could not be opened ({store.error_name(error)}).")


def opens(folder: Path, key: Key) -> BaseException | None:
    """None when `key` opens the history read-only, else the error."""
    try:
        store.probe(folder, key)
    except (store.Error, store.SchemaError, OSError) as error:
        return error
    return None


def not_a_database(error: BaseException) -> bool:
    return store.error_name(error) == store.NOT_A_DATABASE


def start(folder: Path, keychain: Keychain, *, app: bool) -> Started:
    """Decide how the history opens; never raises. With `app=False` it never writes the Keychain or a file."""
    try:
        return _start(folder, keychain, app=app)
    except KeychainError as error:
        return keychain_failed(error)
    except Exception as error:
        log.exception("dbkey.start_failed", error_type=type(error).__name__)  # a bug: keep its stack
        return history_failed(error)


def _start(folder: Path, keychain: Keychain, *, app: bool) -> Started:
    main = keychain.read(KEY_ACCOUNT)
    main_key = Key.from_hex(main.value) if main is not None else None
    db, wal = store.db_path(folder), store.wal_path(folder)
    if not db.exists():
        if wal.exists() and wal.stat().st_size:  # a read-only reader leaves an empty one
            return cannot(LEFTOVER_WAL)
        if not app:
            return cannot(OPEN_THE_APP_ONCE)
        if main is not None and main_key is None:
            return cannot(NOT_A_KEY)
        return first_run(folder, keychain, main, main_key)
    if main_key is not None:
        error = opens(folder, main_key)
        if error is None:
            if app:
                clear_pending(keychain)
            return Started(Outcome.OPEN, main_key, since=main.modified if main is not None else None)
        if not not_a_database(error):
            return history_failed(error)
    # older versions' rotation left this pending key; the promotion can go after the next release
    pending = keychain.read(PENDING_ACCOUNT)
    pending_key = Key.from_hex(pending.value) if pending is not None else None
    if pending_key is not None:
        error = opens(folder, pending_key)
        if error is None:
            if not app:
                return cannot(OPEN_THE_APP)
            return promoted(keychain, main, pending_key)
        if not not_a_database(error):
            return history_failed(error)
    if app:
        return Started(Outcome.ASK)
    return cannot(OPEN_THE_APP_TO_RESTORE)


def first_run(folder: Path, keychain: Keychain, main: Item | None, main_key: Key | None) -> Started:
    """Make the key if there is none (add-only, read back), then the history."""
    changed = main_key is None
    since = main.modified if main is not None else None
    if main_key is None:
        made = Key.new()
        keychain.add(KEY_ACCOUNT, made.hex())  # add-only: never overwrite an item the read missed
        back = keychain.read(KEY_ACCOUNT)
        if back is None or back.value != made.hex():
            return cannot(
                "The encryption key read back from the Keychain is not the one written; Relaunch to try again."
            )
        main_key, since = made, back.modified
        log.info("dbkey.created")
    store.create(folder, main_key)
    return Started(Outcome.FIRST_RUN, main_key, changed=changed, since=since)


def clear_pending(keychain: Keychain) -> None:
    """Delete a leftover pending item; a failure is only logged."""
    try:
        keychain.delete(PENDING_ACCOUNT)
    except KeychainError as error:
        log.warning("dbkey.pending_clear_failed", error_type=error.name)


def promoted(keychain: Keychain, main: Item | None, key: Key) -> Started:
    """Make the pending key, which opens the history, the main item."""
    if main is None:
        keychain.add(KEY_ACCOUNT, key.hex())
    else:
        keychain.update(KEY_ACCOUNT, key.hex())
    clear_pending(keychain)  # the main item opens now: a leftover is only logged
    log.info("dbkey.promoted")
    return Started(Outcome.OPEN, key, changed=True, since=datetime.now(UTC))


class Restored(StrEnum):
    OK = "ok"
    TYPO = "typo"
    WRONG = "wrong"
    DAMAGED = "damaged"
    OTHER_VERSION = "other_version"
    KEYCHAIN_ERROR = "keychain_error"


@dataclass(frozen=True)
class Restore:
    result: Restored
    key: Key | None = None
    error: str = ""  # the error's name


def restore(folder: Path, keychain: Keychain, typed: str) -> Restore:
    """Put a recovery key back in the Keychain, only once it opens the history."""
    key = parse(typed)
    if key is None:
        return done(Restore(Restored.TYPO))
    error = opens(folder, key)
    if error is not None:
        if not_a_database(error):
            return done(Restore(Restored.WRONG))
        if isinstance(error, store.SchemaError):
            return done(Restore(Restored.OTHER_VERSION))
        return done(Restore(Restored.DAMAGED, error=store.error_name(error)))
    try:
        main = keychain.read(KEY_ACCOUNT)
        if main is None:
            keychain.add(KEY_ACCOUNT, key.hex())
        elif main.value != key.hex():
            keep(keychain, main.value)
            keychain.update(KEY_ACCOUNT, key.hex())
        keychain.delete(PENDING_ACCOUNT)
    except KeychainError as error:
        return done(Restore(Restored.KEYCHAIN_ERROR, error=error.name))
    return done(Restore(Restored.OK, key))


def keep(keychain: Keychain, value: str) -> None:
    """Keep the main value a restore replaces, as one extra item."""
    if keychain.read(REPLACED_ACCOUNT) is None:
        keychain.add(REPLACED_ACCOUNT, value)
    else:
        keychain.update(REPLACED_ACCOUNT, value)


def done(restored: Restore) -> Restore:
    log.info("dbkey.restored", result=str(restored.result), error_type=restored.error)
    return restored


def show_recovery(started: Started, confirmed: str, *, login_start: bool) -> bool:
    """Whether the recovery window opens."""
    if started.key is None or started.outcome not in {Outcome.OPEN, Outcome.FIRST_RUN}:
        return False
    return confirmed != fingerprint(started.key) and (not login_start or started.changed)
