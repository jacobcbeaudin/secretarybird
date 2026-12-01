"""Touch ID or the login password (LAPolicyDeviceOwnerAuthentication) before the recovery key is shown again."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

import LocalAuthentication

if TYPE_CHECKING:
    from collections.abc import Callable


class Asked(StrEnum):
    PASSED = "passed"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"


def ask(reason: str, answer: Callable[[Asked], None], on_main: Callable[[Callable[[], None]], None]) -> None:
    """Show the sheet; `answer` is called once, on the main thread. Main thread only."""
    context = LocalAuthentication.LAContext.alloc().init()
    policy = LocalAuthentication.LAPolicyDeviceOwnerAuthentication
    can, _error = context.canEvaluatePolicy_error_(policy, None)
    if not can:
        answer(Asked.UNAVAILABLE)  # no login password: the caller falls back to a plain alert
        return

    def replied(passed: bool, _error: object) -> None:
        on_main(lambda: answer(Asked.PASSED if passed else Asked.DENIED))

    context.evaluatePolicy_localizedReason_reply_(policy, reason, replied)
