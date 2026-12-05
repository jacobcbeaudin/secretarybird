"""Keep the encryption key in the login Keychain as one generic password per account. No value is ever logged."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import Foundation
import Security

from secretarybird.dbkey import Item, KeychainError

KEY_SERVICE = "Secretarybird encryption key"
ENCODING = "ascii"  # The value is hex.


def security() -> Any:
    """Return the Security module. This is the only way to the Keychain, so tests can refuse it."""
    return Security


def _query(account: str) -> dict[Any, Any]:
    sec = security()
    return {
        sec.kSecClass: sec.kSecClassGenericPassword,
        sec.kSecAttrService: KEY_SERVICE,
        sec.kSecAttrAccount: account,
        sec.kSecAttrSynchronizable: False,  # The item is never synced to iCloud.
    }


def _value(value: str) -> Any:
    raw = value.encode(ENCODING)
    return Foundation.NSData.dataWithBytes_length_(raw, len(raw))


def read(account: str) -> Item | None:
    sec = security()
    query = {**_query(account), sec.kSecReturnData: True, sec.kSecReturnAttributes: True}
    status, found = sec.SecItemCopyMatching(query, None)
    if status == sec.errSecItemNotFound:
        return None
    if status != 0:
        raise KeychainError(status)
    data = bytes(found[sec.kSecValueData])
    when = found.get(sec.kSecAttrModificationDate)
    try:
        value = data.decode(ENCODING)
    except UnicodeDecodeError:
        value = ""  # The item is not a Secretarybird key, and dbkey reports it as such.
    return Item(value, None if when is None else _datetime(when))


def _datetime(when: Any) -> datetime:
    return datetime.fromtimestamp(when.timeIntervalSince1970(), tz=UTC)


def add(account: str, value: str) -> None:
    """Add the item. If one already exists, this raises `errSecDuplicateItem` and the item keeps its value."""
    sec = security()
    status, _ = sec.SecItemAdd({**_query(account), sec.kSecValueData: _value(value)}, None)
    if status != 0:
        raise KeychainError(status)


def update(account: str, value: str) -> None:
    sec = security()
    status = sec.SecItemUpdate(_query(account), {sec.kSecValueData: _value(value)})
    if status != 0:
        raise KeychainError(status)


def delete(account: str) -> None:
    sec = security()
    status = sec.SecItemDelete(_query(account))
    if status not in {0, sec.errSecItemNotFound}:
        raise KeychainError(status)
