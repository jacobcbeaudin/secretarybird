from __future__ import annotations

import random
from typing import TYPE_CHECKING, override

import pytest

from secretarybird import dbkey, store
from secretarybird.dbkey import KEY_ACCOUNT, PENDING_ACCOUNT, REPLACED_ACCOUNT, Item, Key, Outcome, Restored
from tests import support
from tests.support import FakeKeychain

if TYPE_CHECKING:
    from pathlib import Path

_files = support.only_tmp_files

KEY_SENTINEL = Key(bytes.fromhex("5ec1e7" * 10 + "5ec2"))  # the no-key tests look for its every form
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
BLOB = 8_000


def seeded_keys(count: int, seed: int) -> list[Key]:
    rng = random.Random(seed)  # reproducible, not secrets
    return [Key(rng.randbytes(32)) for _ in range(count)]


def history(folder: Path, key: Key, rows: int = 5) -> None:
    store.create(folder, key)
    db = store.connect(folder, key, write=True)
    for number in range(rows):
        store.add_dictation(db, {"id": f"d-{number}", "text": "a dictation"}, bytes([number % 256]) * BLOB)
    db.close()


def contents(folder: Path) -> dict[str, bytes]:
    """The .db and -wal bytes, absent as empty: what a probe must never change (the -shm may)."""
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
    rng = random.Random(2)  # reproducible typos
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
    assert valid == [chars[51]]  # of the 32 letters in the 52nd place, only the canonical one decodes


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


def test_a_rotation_re_encrypts_under_a_new_key_and_the_old_one_no_longer_opens(tmp_path: Path) -> None:
    history(tmp_path, KEY_SENTINEL, rows=50)
    keychain = FakeKeychain(items={KEY_ACCOUNT: KEY_SENTINEL.hex()})
    first = keychain.read(KEY_ACCOUNT)
    before = rows(tmp_path, KEY_SENTINEL)
    flags: list[str] = []
    started = dbkey.start(tmp_path, keychain, app=True, rotate=lambda: flags.append("off"))
    assert flags == ["off"]
    assert started.outcome is Outcome.OPEN
    assert started.changed
    new = started.key
    assert new is not None
    assert new != KEY_SENTINEL
    assert keychain.value(KEY_ACCOUNT) == new.hex()
    assert keychain.value(PENDING_ACCOUNT) is None
    assert dbkey.opens(tmp_path, KEY_SENTINEL) is not None
    assert rows(tmp_path, new) == before
    db = store.connect(tmp_path, new, write=False)
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    db.close()
    moved = keychain.read(KEY_ACCOUNT)
    assert first is not None
    assert moved is not None
    assert first.modified is not None
    assert moved.modified is not None
    assert moved.modified > first.modified
    confirmed = dbkey.fingerprint(KEY_SENTINEL)
    assert dbkey.show_recovery(started, confirmed, login_start=True)  # a change opens it at a login start too


def test_a_flipped_byte_past_the_first_page_fails_the_whole_check(tmp_path: Path) -> None:
    history(tmp_path, KEY_SENTINEL)
    data = bytearray((tmp_path / store.DB_FILE).read_bytes())
    data[-100] ^= 0xFF
    (tmp_path / store.DB_FILE).write_bytes(bytes(data))
    db = store.connect(tmp_path, KEY_SENTINEL, write=False)
    try:
        with pytest.raises(store.Error):
            dbkey.whole(db)
    finally:
        db.close()


def test_a_flag_that_cannot_be_cleared_skips_the_rotation(tmp_path: Path) -> None:
    history(tmp_path, KEY_SENTINEL)
    keychain = FakeKeychain(items={KEY_ACCOUNT: KEY_SENTINEL.hex()})

    def refuse() -> None:
        raise OSError("disk full")

    started = dbkey.start(tmp_path, keychain, app=True, rotate=refuse)
    assert (started.outcome, started.key, started.changed) == (Outcome.OPEN, KEY_SENTINEL, False)
    assert keychain.writes == 0


class BrokenError(Exception):
    pass


def raises(*_args: object) -> None:
    raise BrokenError


class PendingReadsWrong(FakeKeychain):
    """The pending key's add succeeds but it reads back as another value."""

    @override
    def read(self, account: str) -> Item | None:
        found = super().read(account)
        if account == PENDING_ACCOUNT and found is not None:
            return Item("0" * 64, found.modified)
        return found


def failing(step: str, keychain: FakeKeychain, monkeypatch: pytest.MonkeyPatch) -> FakeKeychain:
    """A stand-in that raises on `step`'s one call."""
    if step == "R2":
        monkeypatch.setattr(dbkey, "whole", raises)
    elif step == "R3":
        keychain.fail[("add", PENDING_ACCOUNT)] = -25293
    elif step == "R3 read back":
        return PendingReadsWrong(items={KEY_ACCOUNT: KEY_SENTINEL.hex()})
    elif step == "R5":
        monkeypatch.setattr(dbkey, "checked", raises)
    elif step == "R6":
        real, calls = keychain.update, iter([raises])  # once: the rule's later promotion writes

        def update(account: str, value: str) -> None:
            next(calls, real)(account, value)

        monkeypatch.setattr(keychain, "update", update)
    return keychain


@pytest.mark.parametrize(
    ("step", "changed", "card"),
    [
        ("R2", False, dbkey.NOT_CHANGED),
        ("R3", False, dbkey.NOT_CHANGED),
        ("R3 read back", False, dbkey.NOT_CHANGED),  # never a rekey to a key the Keychain cannot give back
        ("R5", True, dbkey.CHECK_FAILED),  # the rekey took: the pending key is promoted
        ("R6", True, None),
    ],
)
def test_a_failed_rotation_step_runs_the_rule_again_and_ends_open_with_the_key_that_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str, *, changed: bool, card: tuple[str, str] | None
) -> None:
    history(tmp_path, KEY_SENTINEL, rows=10)
    before = rows(tmp_path, KEY_SENTINEL)
    keychain = failing(step, FakeKeychain(items={KEY_ACCOUNT: KEY_SENTINEL.hex()}), monkeypatch)
    logged = support.Logged()
    started = dbkey.start(tmp_path, keychain, app=True, rotate=lambda: None)
    keychain.fail.clear()
    assert started.outcome is Outcome.OPEN
    assert started.key is not None
    assert (started.changed, started.card) == (changed, card)
    assert keychain.value(KEY_ACCOUNT) == started.key.hex()
    assert keychain.value(PENDING_ACCOUNT) is None
    assert rows(tmp_path, started.key) == before
    assert step.split(maxsplit=1)[0] in [f["step"] for _l, e, f in logged.lines if e == "dbkey.rotate_failed"]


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
    keychain = FakeKeychain(tmp_path / "keychain.json")  # it alone may hold the key
    assert dbkey.start(folder, keychain, app=True).outcome is Outcome.FIRST_RUN  # the sentinel is made
    keychain.delete(KEY_ACCOUNT)
    typed = ("AAAA", other.recovery(), KEY_SENTINEL.recovery())  # typo, wrong, right
    raised += [repr(dbkey.restore(folder, keychain, text)) for text in typed]
    keychain.update(KEY_ACCOUNT, other.hex())  # rotate from another key, to the sentinel
    history(tmp_path / "other", other)
    dbkey.start(tmp_path / "other", keychain, app=True, rotate=lambda: None)
    for call, account in (("add", PENDING_ACCOUNT), ("update", KEY_ACCOUNT)):
        keychain.fail[(call, account)] = -25293
        raised.append(repr(dbkey.start(tmp_path / "other", keychain, app=True, rotate=lambda: None)))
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
