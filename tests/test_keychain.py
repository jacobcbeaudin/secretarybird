from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from secretarybird.macos import keychain
from tests.support import FakeKeychain

if TYPE_CHECKING:
    from pathlib import Path

ACCOUNT = "secretarybird.db"
VALUE = "ab" * 32
NOT_FOUND = -25300
DUPLICATE = -25299
LOCKED = -25308


class StandIn:
    """Stand in for the Security names that keychain.py uses. Each call is recorded and returns `status`."""

    def __init__(self, status: int = 0, found: dict[str, Any] | None = None) -> None:
        self.status, self.found, self.sent = status, found, []
        names = (
            "kSecClass kSecClassGenericPassword kSecAttrService kSecAttrAccount kSecAttrSynchronizable kSecReturnData "
            "kSecReturnAttributes kSecValueData kSecAttrModificationDate"
        )
        self.module = SimpleNamespace(
            **{name: name for name in names.split()},
            errSecItemNotFound=NOT_FOUND,
            SecItemCopyMatching=lambda q, _r: self._answer(("copy", q), (self.status, self.found)),
            SecItemAdd=lambda q, _r: self._answer(("add", q), (self.status, None)),
            SecItemUpdate=lambda q, change: self._answer(("update", q, change), self.status),
            SecItemDelete=lambda q: self._answer(("delete", q), self.status),
        )

    def _answer(self, sent: tuple[Any, ...], answer: object) -> object:
        self.sent.append(sent)
        return answer


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> StandIn:
    made = StandIn()
    monkeypatch.setattr(keychain, "security", lambda: made.module)
    return made


def test_every_call_names_the_one_item_and_never_syncs(stand_in: StandIn) -> None:
    stand_in.status = NOT_FOUND
    keychain.read(ACCOUNT)
    stand_in.status = 0
    keychain.add(ACCOUNT, VALUE)
    keychain.update(ACCOUNT, VALUE)
    keychain.delete(ACCOUNT)
    assert [s[0] for s in stand_in.sent] == ["copy", "add", "update", "delete"]
    for sent in stand_in.sent:
        query = sent[1]
        assert query["kSecClass"] == "kSecClassGenericPassword"
        assert query["kSecAttrService"] == keychain.KEY_SERVICE
        assert query["kSecAttrAccount"] == ACCOUNT
        assert query["kSecAttrSynchronizable"] is False


def test_add_is_add_only_and_a_duplicate_raises_with_its_name(stand_in: StandIn) -> None:
    stand_in.status = DUPLICATE
    with pytest.raises(keychain.KeychainError, match="errSecDuplicateItem") as raised:
        keychain.add(ACCOUNT, VALUE)
    assert [s[0] for s in stand_in.sent] == ["add"]  # Never an update in place of the add.
    assert raised.value.status == DUPLICATE
    assert VALUE not in repr(raised.value)


def test_read_gives_the_value_and_none_for_no_item(stand_in: StandIn) -> None:
    stand_in.found = {"kSecValueData": VALUE.encode()}
    found = keychain.read(ACCOUNT)
    assert found is not None
    assert found.value == VALUE
    assert VALUE not in repr(found)
    stand_in.status = NOT_FOUND
    assert keychain.read(ACCOUNT) is None


def test_a_locked_keychain_or_any_other_status_raises_never_reads_as_no_item(stand_in: StandIn) -> None:
    stand_in.status = LOCKED
    with pytest.raises(keychain.KeychainError, match="errSecInteractionNotAllowed"):
        keychain.read(ACCOUNT)
    stand_in.status = -1
    with pytest.raises(keychain.KeychainError, match="OSStatus -1"):
        keychain.read(ACCOUNT)


def test_delete_of_no_item_is_not_an_error(stand_in: StandIn) -> None:
    stand_in.status = NOT_FOUND
    keychain.delete(ACCOUNT)
    stand_in.status = LOCKED
    with pytest.raises(keychain.KeychainError):
        keychain.delete(ACCOUNT)


def test_no_test_reaches_the_real_keychain() -> None:
    with pytest.raises(AssertionError, match="reached the Keychain"):
        keychain.read(ACCOUNT)


def test_the_stand_in_keeps_add_only_and_moves_mdat_on_update(tmp_path: Path) -> None:
    for fake in (FakeKeychain(), FakeKeychain(tmp_path / "keychain.json")):
        fake.add(ACCOUNT, VALUE)
        with pytest.raises(keychain.KeychainError, match="errSecDuplicateItem"):
            fake.add(ACCOUNT, "cd" * 32)
        first = fake.read(ACCOUNT)
        fake.update(ACCOUNT, "cd" * 32)
        second = fake.read(ACCOUNT)
        assert first is not None
        assert second is not None
        assert second.value == "cd" * 32
        assert first.modified is not None
        assert second.modified is not None
        assert second.modified > first.modified
        fake.delete(ACCOUNT)
        fake.delete(ACCOUNT)
        assert fake.read(ACCOUNT) is None
    reopened = FakeKeychain(tmp_path / "keychain.json")
    assert reopened.read(ACCOUNT) is None
