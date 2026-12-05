"""Provide fake permission grants for the Permissions page demo, so the demo never asks macOS."""

from __future__ import annotations

from typing import TYPE_CHECKING

from secretarybird.macos.grants import Grant, MicrophoneAccess
from secretarybird.ui.permissions import SEEN_KEYS, Actions, Reads, page_factory

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from secretarybird.ui.shell import PageFactory


DEMO_BUNDLE_ID = "local.secretarybird.demo"
DEMO_APP = "Secretarybird.app"


class DemoGrants:
    """Keep grants in memory. A click turns a grant on, and each action prints a line."""

    def __init__(self) -> None:
        self.on = {Grant.MICROPHONE: True, Grant.ACCESSIBILITY: False, Grant.INPUT_MONITORING: True}

    def reads(self) -> Reads:
        return Reads(
            accessibility=lambda: self.on[Grant.ACCESSIBILITY],
            input_monitoring=lambda: self.on[Grant.INPUT_MONITORING],
            microphone=lambda: MicrophoneAccess.GRANTED if self.on[Grant.MICROPHONE] else MicrophoneAccess.NOT_ASKED,
        )

    def request(self, grant: Grant, answered: Callable[[bool], None]) -> None:
        print(f"demo: request {grant}")
        self.on[grant] = True
        answered(True)

    def open_settings(self, grant: Grant) -> None:
        print(f"demo: open Settings at {grant}")
        self.on[grant] = True

    def actions(self) -> Actions:
        return Actions(
            request=self.request,
            open_settings=self.open_settings,
            relaunch=lambda: "the demo does not relaunch",
            copy=lambda text: print(f"demo: copy {text}"),
            remember=lambda seen: print(f"demo: remember seen on {', '.join(seen)}"),
        )


def demo_page(folder: Path) -> PageFactory:
    """Return the Permissions page backed by fake grants, with an empty app bundle created in `folder`."""
    app = folder / DEMO_APP
    app.mkdir(exist_ok=True)
    grants = DemoGrants()
    return page_factory(
        grants.actions(),
        seen_on=(SEEN_KEYS[Grant.ACCESSIBILITY],),
        off_at_start=frozenset({Grant.INPUT_MONITORING}),
        app_path=app,
        bundle_id=DEMO_BUNDLE_ID,
        reads=grants.reads(),
    )
