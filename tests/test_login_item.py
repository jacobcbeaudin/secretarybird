"""Test the login item against a stand-in service, so nothing registers for real."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, override

import pytest

from secretarybird.macos import login_item
from secretarybird.macos.login_item import LoginItem, Result, Status, Switch
from tests import support

_files = support.only_tmp_files


@dataclass
class StandInError:
    domain_: str = "SMAppServiceErrorDomain"
    code_: int = 1

    def domain(self) -> str:
        return self.domain_

    def code(self) -> int:
        return self.code_


@dataclass
class StandInService:
    """Fake an SMAppService that records each call and changes the status as macOS would."""

    value: int = Status.NOT_FOUND
    fail: StandInError | None = None
    approval: bool = False  # When True, register leaves the service waiting for approval.
    calls: list[str] = field(default_factory=list)

    def status(self) -> int:
        return int(self.value)

    def registerAndReturnError_(self, _error: None) -> tuple[bool, Any]:
        self.calls.append("register")
        if self.fail is not None:
            return False, self.fail
        self.value = Status.REQUIRES_APPROVAL if self.approval else Status.ENABLED
        return True, None

    def unregisterAndReturnError_(self, _error: None) -> tuple[bool, Any]:
        self.calls.append("unregister")
        if self.fail is not None:
            return False, self.fail
        self.value = Status.NOT_REGISTERED
        return True, None


def item(service: StandInService) -> LoginItem:
    return LoginItem(lambda: service)


@pytest.mark.parametrize(
    ("status", "shown"),
    [
        (Status.NOT_REGISTERED, Switch(on=False, needs_approval=False)),
        (Status.ENABLED, Switch(on=True, needs_approval=False)),
        (Status.REQUIRES_APPROVAL, Switch(on=False, needs_approval=True)),
        (Status.NOT_FOUND, Switch(on=False, needs_approval=False)),
    ],
)
def test_only_enabled_shows_on_and_requires_approval_has_its_own_line(status: Status, shown: Switch) -> None:
    assert login_item.switch(item(StandInService(status)).status()) == shown


def test_a_status_a_later_macos_adds_reads_as_off() -> None:
    assert item(StandInService(7)).status() is Status.NOT_FOUND


@pytest.mark.parametrize("status", [Status.NOT_REGISTERED, Status.NOT_FOUND])
def test_turning_off_when_nothing_is_registered_calls_nothing(status: Status) -> None:
    service = StandInService(status)
    assert item(service).turn_off() == Result(status)
    assert service.calls == []


@pytest.mark.parametrize("status", [Status.ENABLED, Status.REQUIRES_APPROVAL])
def test_turning_on_when_the_item_is_there_calls_nothing(status: Status) -> None:
    service = StandInService(status)
    assert item(service).turn_on() == Result(status)
    assert service.calls == []


@pytest.mark.parametrize("status", [Status.NOT_REGISTERED, Status.NOT_FOUND])
def test_turning_on_registers_and_reads_the_status_after(status: Status) -> None:
    service = StandInService(status)
    assert item(service).turn_on() == Result(Status.ENABLED)
    assert service.calls == ["register"]


def test_a_register_that_waits_for_approval_reports_it() -> None:
    result = item(StandInService(Status.NOT_FOUND, approval=True)).turn_on()
    assert result == Result(Status.REQUIRES_APPROVAL)
    assert login_item.switch(result.status) == Switch(on=False, needs_approval=True)


@pytest.mark.parametrize("status", [Status.ENABLED, Status.REQUIRES_APPROVAL])
def test_turning_off_a_registered_item_unregisters(status: Status) -> None:
    service = StandInService(status)
    assert item(service).turn_off() == Result(Status.NOT_REGISTERED)
    assert service.calls == ["unregister"]


def test_a_failed_register_hands_back_the_errors_domain_and_code() -> None:
    service = StandInService(Status.NOT_FOUND, fail=StandInError("SMAppServiceErrorDomain", 1))
    result = item(service).turn_on()
    assert result == Result(Status.NOT_FOUND, "SMAppServiceErrorDomain", 1)
    assert result.failed


def test_a_failed_call_without_an_error_still_fails() -> None:
    class Silent(StandInService):
        @override
        def registerAndReturnError_(self, _error: None) -> tuple[bool, Any]:
            return False, None

    assert item(Silent()).turn_on().failed


def test_the_service_is_made_once_and_only_when_first_asked() -> None:
    made: list[int] = []

    def make() -> StandInService:
        made.append(1)
        return StandInService()

    login = LoginItem(make)
    assert made == []
    login.status()
    login.turn_on()
    assert made == [1]


def test_open_login_items_opens_the_login_items_pane() -> None:
    opened: list[str] = []
    assert login_item.open_login_items(lambda url: opened.append(url) or True)
    assert opened == ["x-apple.systempreferences:com.apple.LoginItems-Settings.extension"]


def test_the_two_calls_get_the_out_parameter_metadata_so_the_error_reaches_python() -> None:
    """PyObjC's own metadata lacks the out modifier, so the app adds it."""
    service = login_item.service()
    for name in ("registerAndReturnError_", "unregisterAndReturnError_"):
        assert getattr(service, name).__metadata__()["arguments"][2]["type"] == b"o^@"
