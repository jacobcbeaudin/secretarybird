"""Turn the app's own login item on and off through SMAppService for Open at login."""

from __future__ import annotations

import functools
import importlib
from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable

SERVICE_MANAGEMENT = "/System/Library/Frameworks/ServiceManagement.framework"
# PyObjC's metadata lacks the out modifier on the NSError ** (argument 2), so the error would be lost.
OUT_ERROR = {"arguments": {2: {"type_modifier": b"o"}}}
OUT_SELECTORS = (b"registerAndReturnError:", b"unregisterAndReturnError:")
LOGIN_ITEMS_URL = "x-apple.systempreferences:com.apple.LoginItems-Settings.extension"


class Status(IntEnum):
    """SMAppServiceStatus."""

    NOT_REGISTERED = 0
    ENABLED = 1
    REQUIRES_APPROVAL = 2
    NOT_FOUND = 3


class Service(Protocol):
    """Describe the SMAppService calls the app uses. The two out-parameter calls return (ok, error)."""

    def status(self) -> int: ...
    def registerAndReturnError_(self, error: None, /) -> tuple[bool, Any]: ...
    def unregisterAndReturnError_(self, error: None, /) -> tuple[bool, Any]: ...


@functools.cache
def _service_class() -> Any:
    objc: Any = importlib.import_module("objc")
    found: dict[str, Any] = {}
    objc.loadBundle("ServiceManagement", found, bundle_path=SERVICE_MANAGEMENT, scan_classes=True)
    for selector in OUT_SELECTORS:
        objc.registerMetaDataForSelector(b"SMAppService", selector, OUT_ERROR)
    return found["SMAppService"]


def service() -> Service:
    return _service_class().mainAppService()


@dataclass(frozen=True)
class Switch:
    """Describe what the Settings page shows for a status."""

    on: bool
    needs_approval: bool


def switch(status: Status) -> Switch:
    return Switch(on=status is Status.ENABLED, needs_approval=status is Status.REQUIRES_APPROVAL)


@dataclass(frozen=True)
class Result:
    status: Status
    error_domain: str = ""
    error_code: int = 0

    @property
    def failed(self) -> bool:
        return bool(self.error_domain)


def _status(value: int) -> Status:
    try:
        return Status(value)
    except ValueError:
        return Status.NOT_FOUND  # Treat an unknown status as off.


class LoginItem:
    """Control the app's login item.

    Every method may block on a daemon, so call it on a worker thread.
    """

    def __init__(self, make: Callable[[], Service] = service) -> None:
        self._make = make
        self._service: Service | None = None

    def _get(self) -> Service:
        if self._service is None:
            self._service = self._make()
        return self._service

    def status(self) -> Status:
        return _status(int(self._get().status()))

    def turn_on(self) -> Result:
        now = self.status()
        if now in {Status.ENABLED, Status.REQUIRES_APPROVAL}:
            return Result(now)
        return self._call(self._get().registerAndReturnError_)

    def turn_off(self) -> Result:
        """Turn the login item off. Skip the call when not registered, because unregistering then fails with code 1."""
        now = self.status()
        if now in {Status.NOT_REGISTERED, Status.NOT_FOUND}:
            return Result(now)
        return self._call(self._get().unregisterAndReturnError_)

    def _call(self, call: Callable[[None], tuple[bool, Any]]) -> Result:
        ok, error = call(None)
        after = self.status()
        if ok:
            return Result(after)
        if error is None:
            return Result(after, "unknown", 0)
        return Result(after, str(error.domain()), int(error.code()))


def open_login_items(open_url: Callable[[str], bool] | None = None) -> bool:
    return (open_url or open_url_now)(LOGIN_ITEMS_URL)


def open_url_now(url: str) -> bool:
    appkit: Any = importlib.import_module("AppKit")
    return bool(appkit.NSWorkspace.sharedWorkspace().openURL_(appkit.NSURL.URLWithString_(url)))
