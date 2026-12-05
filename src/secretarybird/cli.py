"""Command-line entry point for `secretarybird dictate`, `check` and `app`.

`app` runs the Dock app, which is the only mode that loads AppKit's windows.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import replace
from pathlib import Path

from secretarybird import dictionary, logs, startup, state, store
from secretarybird.dictation import Entry, clock_ns
from secretarybird.engine import ModelError
from secretarybird.indicator import DrawSlot
from secretarybird.interrupts import Interrupts
from secretarybird.logs import log
from secretarybird.macos import grants, keychain, timers
from secretarybird.settings import DEFAULT_FILE, Settings, SettingsError, load
from secretarybird.stamp import Mode

COMMANDS = ("dictate", "check", "app")


def dictate_command(settings: Settings) -> int:
    keys = startup.KeyQueue(settings.dictation_key)
    interrupts = Interrupts(wake=keys.wake)
    interrupts.install()
    started = clock_ns()
    app = grants.responsible_app()
    lock = saver = None
    try:
        lock = startup.take_lock(store.DATA_FOLDER, Mode.TERMINAL)
        saver = startup.open_history(store.DATA_FOLDER, keychain, state.DEFAULT_FILE)
        if warnings := startup.check_grants(app):
            log.warning("setup.warning", grant=startup.ACCESSIBILITY, lines=warnings)
        model = startup.load_model(settings, startup.load_hung)
        stamp = startup.read_stamp(Mode.TERMINAL, settings)
        tap = startup.start_tap(keys, app, timers.after)
    except (startup.SetupError, ModelError) as error:
        failed = error if isinstance(error, startup.SetupError) else startup.SetupError(startup.Step.MODEL, str(error))
        startup.stopped(failed.step, failed.lines)
        for opened in (saver, lock):
            if opened is not None:
                opened.close()
        return startup.EXIT_SETUP
    slot = DrawSlot()
    indicator, close_indicator = startup.make_indicator(settings, slot=slot)
    out = startup.outside(model, keys, interrupts, indicator, stamp=stamp, slot=slot)
    out = replace(out, save=saver.save, dictionary=dictionary.Current().read)
    startup.say_ready(settings, started, "Ctrl-C stops", stamp)
    entries: list[Entry] = []
    interrupts.hand_off()
    try:
        startup.run_loop(out, settings, entries)
    except KeyboardInterrupt:
        pass
    finally:
        startup.wind_down(tap, close_indicator, entries, lock, saver)
    return 0


def arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="secretarybird", description="Hold a key, speak, release: the text is pasted."
    )
    parser.add_argument(
        "command",
        choices=COMMANDS,
        help=(
            "dictate: hold the key, speak, release, until Ctrl-C; check: a fast self-check of this Mac; "
            "app: run as the Dock app (the app bundle starts this)"
        ),
    )
    parser.add_argument(
        "--config", type=Path, help="a TOML file of settings (default ~/.config/secretarybird/settings.toml)"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = arguments(argv)
    path = args.config or DEFAULT_FILE
    try:
        if args.command == "app":
            # Import here because only app mode loads AppKit's app and windows.
            from secretarybird import app

            logs.configure(Mode.APP)
            # The app reads the settings itself so that it can show an error in its window.
            return int(app.main(path))
        return terminal_command(args.command, path)
    except KeyboardInterrupt:
        return 130


def terminal_command(name: str, path: Path) -> int:
    try:
        settings = load(path)
    except SettingsError as error:
        startup.stopped(startup.Step.SETTINGS, [f"settings: {error}"])
        return startup.EXIT_SETUP
    if name == "check":
        # Import here because only the check needs its stand-ins.
        from secretarybird.check import run_check

        return run_check(settings)
    return dictate_command(settings)


def entry() -> None:
    code = main()
    try:
        sys.stdout.flush()
    except OSError:
        # The terminal has hung up. Point stdout and stderr at /dev/null so that exiting cannot raise.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.dup2(devnull, sys.stderr.fileno())
    sys.exit(code)
