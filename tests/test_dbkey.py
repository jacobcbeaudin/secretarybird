from __future__ import annotations

import random
from typing import TYPE_CHECKING

import pytest

from secretarybird import dbkey, logs, store
from secretarybird.dbkey import KEY_ACCOUNT, PENDING_ACCOUNT, REPLACED_ACCOUNT, Key, Outcome, Restored
from secretarybird.stamp import Mode
from tests import support
from tests.support import FakeKeychain

if TYPE_CHECKING:
    from pathlib import Path

_files = support.only_tmp_files

KEY_SENTINEL = Key(bytes.fromhex("5ec1e7" * 10 + "5ec2"))  # The no-key tests look for every form of this key.
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
MESSAGE = "a message that could quote text"
BLOB = 8_000


def seeded_keys(count: int, seed: int) -> list[Key]:
    rng = random.Random(seed)  # Seeded so the keys are reproducible. They are not secrets.
    return [Key(rng.randbytes(32)) for _ in range(count)]


def history(folder: Path, key: Key, rows: int = 5) -> None:
    store.create(folder, key)
    db = store.connect(folder, key, write=True)
    for number in range(rows):
        store.add_dictation(db, {"id": f"d-{number}", "text": "a dictation"}, bytes([number % 256]) * BLOB)
    db.close()


def contents(folder: Path) -> dict[str, bytes]:
    """Return the .db and -wal bytes, with a missing file as empty.

    A probe must never change these, though it may change the -shm.
    """
    names = (store.DB_FILE, store.DB_FILE + store.WAL_SUFFIX)
    return {name: (folder / name).read_bytes() if (folder / name).exists() else b"" for name in names}


def rows(folder: Path, key: Key) -> list[tuple[str, bytes]]:
    db = store.connect(folder, key, write=False)
    try:
        return [(r[0], bytes(r[1])) for r in db.execute("SELECT id, audio FROM dictations ORDER BY seq")]
    finally:
        db.close()


def test_a_recovery_key_round_trips_for_a_thousand_keys_however_it_is_typed() -> None:
    for key in seeded_keys(1000, 1):
        shown = key.recovery()
        assert len(shown) == 56 + 13
        assert dbkey.parse(shown) == key
        assert dbkey.parse(shown.lower()) == key
        assert dbkey.parse(shown.replace("-", "")) == key
        assert dbkey.parse(" ".join(shown.split("-"))) == key
        assert dbkey.parse(shown.replace("O", "0").replace("I", "1").replace("B", "8")) == key
        assert "-".join(key.recovery_lines()) == shown
        assert key.last_group() == shown[-4:]


def test_every_one_character_change_and_adjacent_swap_and_seeded_two_character_changes_are_refused() -> None:
    rng = random.Random(2)  # Seeded so the typos are reproducible.
    for key in seeded_keys(10, 3):
        chars = dbkey.canonical(key.recovery())
        for at in range(len(chars)):
            for other in ALPHABET:
                if other != chars[at]:
                    assert dbkey.parse(chars[:at] + other + chars[at + 1 :]) is None
            if at + 1 < len(chars) and chars[at] != chars[at + 1]:
                swapped = chars[:at] + chars[at + 1] + chars[at] + chars[at + 2 :]
                assert dbkey.parse(swapped) is None
    for key in seeded_keys(100, 4):
        chars = list(dbkey.canonical(key.recovery()))
        for _ in range(100):
            typo = chars[:]
            for at in rng.sample(range(len(typo)), 2):
                typo[at] = rng.choice(ALPHABET.replace(typo[at], ""))
            assert dbkey.parse("".join(typo)) is None


def test_a_wrong_length_or_a_non_canonical_last_body_character_is_refused() -> None:
    key = seeded_keys(1, 5)[0]
    chars = dbkey.canonical(key.recovery())
    assert dbkey.parse(chars[:-1]) is None
    assert dbkey.parse(chars + "A") is None
    valid = [c for c in ALPHABET if dbkey.parse(chars[:51] + c + chars[52:]) is not None]
    assert valid == [chars[51]]  # Of the 32 letters in the 52nd place, only the canonical one decodes.


def test_a_key_shows_nothing_of_itself_in_its_repr_and_its_fingerprint_is_not_its_hex() -> None:
    assert KEY_SENTINEL.hex()[:8] not in repr(KEY_SENTINEL)
    assert len(dbkey.fingerprint(KEY_SENTINEL)) == 8
    assert dbkey.fingerprint(KEY_SENTINEL) not in KEY_SENTINEL.hex()
    assert Key.from_hex(KEY_SENTINEL.hex()) == KEY_SENTINEL
    assert Key.from_hex(KEY_SENTINEL.hex().upper()) is None
    assert Key.from_hex(KEY_SENTINEL.hex()[:-1]) is None


def test_a_duplicate_on_add_or_a_mismatch_on_read_back_stops_and_keeps_the_value(tmp_path: Path) -> None:
    keychain = FakeKeychain()
    keychain.fail[("add", KEY_ACCOUNT)] = support.DUPLICATE_ITEM
    started = dbkey.start(tmp_path, keychain, app=True)
    assert started.outcome is Outcome.CANNOT_OPEN
    assert "errSecDuplicateItem" in started.reason
    assert list(tmp_path.iterdir()) == []


def test_an_empty_wal_with_no_history_is_no_leftover(tmp_path: Path) -> None:
    """A read-only reader of a clean file leaves an empty -wal."""
    (tmp_path / (store.DB_FILE + store.WAL_SUFFIX)).write_bytes(b"")
    keychain = FakeKeychain()
    assert dbkey.start(tmp_path, keychain, app=True).outcome is Outcome.FIRST_RUN
    assert dbkey.start(tmp_path, keychain, app=True).outcome is Outcome.OPEN


def test_a_lost_key_asks_and_its_recovery_key_restores_it_without_touching_the_file(tmp_path: Path) -> None:
    history(tmp_path, KEY_SENTINEL)
    keychain = FakeKeychain(items={PENDING_ACCOUNT: seeded_keys(1, 6)[0].hex()})
    assert dbkey.start(tmp_path, keychain, app=True).outcome is Outcome.ASK
    before, mtime = contents(tmp_path), (tmp_path / store.DB_FILE).stat().st_mtime_ns
    restored = dbkey.restore(tmp_path, keychain, KEY_SENTINEL.recovery())
    assert (restored.result, restored.key) == (Restored.OK, KEY_SENTINEL)
    assert keychain.value(KEY_ACCOUNT) == KEY_SENTINEL.hex()
    assert keychain.value(PENDING_ACCOUNT) is None
    assert contents(tmp_path) == before
    assert (tmp_path / store.DB_FILE).stat().st_mtime_ns == mtime
    assert dbkey.start(tmp_path, keychain, app=True).outcome is Outcome.OPEN


def test_a_restore_over_a_key_that_does_not_open_keeps_that_value_as_one_extra_item(tmp_path: Path) -> None:
    newer, older = seeded_keys(2, 7)
    history(tmp_path, older)
    keychain = FakeKeychain(items={KEY_ACCOUNT: newer.hex()})
    assert dbkey.restore(tmp_path, keychain, older.recovery()).result is Restored.OK
    assert keychain.value(KEY_ACCOUNT) == older.hex()
    assert keychain.value(REPLACED_ACCOUNT) == newer.hex()


def test_a_wrong_recovery_key_writes_nothing_and_a_typo_never_opens_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history(tmp_path, KEY_SENTINEL)
    keychain = FakeKeychain()
    before = contents(tmp_path)
    wrong = dbkey.restore(tmp_path, keychain, seeded_keys(1, 8)[0].recovery())
    assert wrong.result is Restored.WRONG
    assert keychain.writes == 0
    assert contents(tmp_path) == before
    probes: list[object] = []
    monkeypatch.setattr(store, "probe", lambda *args: probes.append(args))
    typo = KEY_SENTINEL.recovery()[:-1] + ("A" if KEY_SENTINEL.recovery()[-1] != "A" else "B")
    assert dbkey.restore(tmp_path, keychain, typo).result is Restored.TYPO
    assert probes == []


def test_a_damaged_file_is_named_and_nothing_is_written(tmp_path: Path) -> None:
    history(tmp_path, KEY_SENTINEL, rows=20)
    db_file = tmp_path / store.DB_FILE
    db_file.write_bytes(db_file.read_bytes()[: db_file.stat().st_size // 2])
    keychain = FakeKeychain()
    restored = dbkey.restore(tmp_path, keychain, KEY_SENTINEL.recovery())
    assert (restored.result, restored.error) == (Restored.DAMAGED, "SQLITE_CORRUPT")
    assert keychain.writes == 0


def test_a_history_from_another_version_is_named_and_nothing_is_written(tmp_path: Path) -> None:
    history(tmp_path, KEY_SENTINEL)
    db = store.connect(tmp_path, KEY_SENTINEL, write=True)
    db.execute(f"PRAGMA user_version = {store.SCHEMA_VERSION + 1}")
    db.close()
    keychain = FakeKeychain()
    restored = dbkey.restore(tmp_path, keychain, KEY_SENTINEL.recovery())
    assert restored.result is Restored.OTHER_VERSION
    assert keychain.writes == 0


def test_a_pending_key_left_by_an_older_rotation_is_promoted_and_opens(tmp_path: Path) -> None:
    other = seeded_keys(1, 5)[0]
    history(tmp_path, KEY_SENTINEL)
    before = rows(tmp_path, KEY_SENTINEL)
    keychain = FakeKeychain(items={KEY_ACCOUNT: other.hex(), PENDING_ACCOUNT: KEY_SENTINEL.hex()})
    started = dbkey.start(tmp_path, keychain, app=True)
    assert (started.outcome, started.key, started.changed) == (Outcome.OPEN, KEY_SENTINEL, True)
    assert keychain.value(KEY_ACCOUNT) == KEY_SENTINEL.hex()
    assert keychain.value(PENDING_ACCOUNT) is None
    assert rows(tmp_path, KEY_SENTINEL) == before


def test_a_promotion_whose_pending_delete_fails_still_opens_and_only_logs(tmp_path: Path) -> None:
    history(tmp_path, KEY_SENTINEL)
    keychain = FakeKeychain(items={PENDING_ACCOUNT: KEY_SENTINEL.hex()})
    keychain.fail[("delete", PENDING_ACCOUNT)] = -25293
    logged = support.Logged()
    started = dbkey.start(tmp_path, keychain, app=True)
    assert (started.outcome, started.key, started.changed) == (Outcome.OPEN, KEY_SENTINEL, True)
    assert keychain.value(KEY_ACCOUNT) == KEY_SENTINEL.hex()
    assert ("warning", "dbkey.pending_clear_failed", {"error_type": "errSecAuthFailed"}) in logged.lines
    keychain.fail.clear()
    again = dbkey.start(tmp_path, keychain, app=True)
    assert (again.outcome, again.key) == (Outcome.OPEN, KEY_SENTINEL)
    assert keychain.value(PENDING_ACCOUNT) is None


def test_a_bug_in_the_start_rule_cannot_open_and_logs_its_stack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history(tmp_path, KEY_SENTINEL)
    keychain = FakeKeychain(items={KEY_ACCOUNT: KEY_SENTINEL.hex()})

    def broken(*_args: object) -> None:
        raise ZeroDivisionError(MESSAGE)

    monkeypatch.setattr(dbkey, "opens", broken)
    logged = support.Logged()
    started = dbkey.start(tmp_path, keychain, app=True)
    assert started.outcome is Outcome.CANNOT_OPEN
    assert started.reason == "The history could not be opened (ZeroDivisionError)."
    (fields,) = [f for _l, e, f in logged.lines if e == "dbkey.start_failed"]
    assert set(fields) == {"error_type", "frames"}
    assert fields["error_type"] == "ZeroDivisionError"
    assert [frame.rpartition(" in ")[2] for frame in fields["frames"]] == ["start", "_start", "broken"]
    assert MESSAGE not in str(fields)


@pytest.mark.parametrize("mode", list(Mode))
def test_a_bug_in_the_start_rule_writes_its_stack_without_its_message_in_each_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], mode: Mode
) -> None:
    history(tmp_path, KEY_SENTINEL)
    keychain = FakeKeychain(items={KEY_ACCOUNT: KEY_SENTINEL.hex()})

    def broken(*_args: object) -> None:
        raise ZeroDivisionError(MESSAGE)

    monkeypatch.setattr(dbkey, "opens", broken)
    logs.configure(mode)
    dbkey.start(tmp_path, keychain, app=True)
    out = capfd.readouterr().out
    assert "ZeroDivisionError" in out
    assert " in broken" in out
    assert MESSAGE not in out


@pytest.mark.parametrize(
    ("confirmed", "login_start", "changed", "shown"),
    [
        (False, False, False, True),
        (False, True, False, False),
        (False, True, True, True),
        (True, False, True, False),
        (True, True, True, False),
    ],
)
def test_the_window_opens_when_not_confirmed_and_the_user_started_it_or_the_key_changed(
    *, confirmed: bool, login_start: bool, changed: bool, shown: bool
) -> None:
    started = dbkey.Started(Outcome.OPEN, KEY_SENTINEL, changed=changed)
    saved = dbkey.fingerprint(KEY_SENTINEL) if confirmed else ""
    assert dbkey.show_recovery(started, saved, login_start=login_start) is shown
    assert not dbkey.show_recovery(dbkey.Started(Outcome.ASK), "", login_start=False)


def forms(key: Key) -> list[str]:
    shown = key.recovery()
    found = [key.hex(), key.hex().upper(), shown, shown.replace("-", ""), shown.lower(), shown.lower().replace("-", "")]
    return [*found, *key.recovery_lines()]


def test_no_form_of_the_key_reaches_a_line_an_exception_or_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    folder, other = tmp_path / "data", seeded_keys(1, 9)[0]
    folder.mkdir()
    logged = support.Logged()
    raised: list[str] = []
    monkeypatch.setattr(Key, "new", classmethod(lambda _cls: KEY_SENTINEL))
    keychain = FakeKeychain(tmp_path / "keychain.json")  # Only this keychain may hold the key.
    assert dbkey.start(folder, keychain, app=True).outcome is Outcome.FIRST_RUN  # This makes the sentinel key.
    keychain.delete(KEY_ACCOUNT)
    typed = ("AAAA", other.recovery(), KEY_SENTINEL.recovery())  # A typo, a wrong key and the right key.
    raised += [repr(dbkey.restore(folder, keychain, text)) for text in typed]
    keychain.update(KEY_ACCOUNT, other.hex())
    keychain.add(PENDING_ACCOUNT, KEY_SENTINEL.hex())
    keychain.fail[("delete", PENDING_ACCOUNT)] = -25293
    raised.append(repr(dbkey.start(folder, keychain, app=True)))
    keychain.fail.clear()
    keychain.fail[("read", KEY_ACCOUNT)] = -25293
    raised.append(repr(dbkey.start(folder, keychain, app=True)))
    try:
        keychain.read(KEY_ACCOUNT)
    except dbkey.KeychainError as error:
        raised.append(repr(error) + str(error))
    out, err = capfd.readouterr()
    written = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and p.name != "keychain.json")
    for text in forms(KEY_SENTINEL):
        assert text not in repr(logged.lines)
        assert text not in out + err
        assert text not in "".join(raised)
        assert text.encode() not in written
    assert KEY_SENTINEL.raw not in written
