"""Cycle the pill through every state with a made-up voice level: `pixi run pill-demo [-- SECONDS | --png FOLDER]`."""

from __future__ import annotations

import math
import sys
import threading
import time
from pathlib import Path
from typing import Any

import AppKit

from secretarybird.indicator import State
from secretarybird.keys import name_of
from secretarybird.logs import log
from secretarybird.macos.runloop import run_main_loop, use_accessory_policy
from secretarybird.pill.cards import attach
from secretarybird.pill.shape import SIZES, Display
from secretarybird.pill.view import Look, Pill, paint, paint_tag, tag_frame, tag_text, tag_width

LEVEL_S = 0.04  # Matches the microphone's block rate.
MICROPHONE = "MacBook Pro Microphone"
SHOTS = {"short": MICROPHONE, "long": "Sam\u2019s AirPods Pro \u2013 Find My"}  # Made-up microphone names.
BACKGROUNDS = {"light": 0.93, "dark": 0.14}  # The grey level behind the pill.
CANVAS, SCALE = (300.0, 100.0), 2
HEIGHTS = (0.2, 0.55, 0.95, 0.5, 0.85, 0.35, 0.7, 0.45, 0.2, 0.1)
SCRIPT: tuple[tuple[str, float], ...] = (
    ("rest", 1.5),
    ("recording", 3.0),
    ("transcribing", 1.5),
    ("rest", 1.0),
    ("copied", 2.0),
    ("trouble", 1.5),
)  # (step, seconds)


def voice(t: float) -> float:
    """Return a made-up voice level that rises and falls like speech."""
    return max(0.0, 0.55 + 0.45 * math.sin(7.0 * t) * math.sin(1.9 * t))


def cycle(pill: Pill, stop: threading.Event) -> None:
    """Send the states from a worker thread, as the dictation loop does, until `stop`."""
    while not stop.is_set():
        for step, seconds in SCRIPT:
            if step == "recording":
                pill.microphone(MICROPHONE)
            if step == "trouble":
                pill.notice("No sound from the microphone", "Check the input, then hold the key again.")
                pill.show(State.TROUBLE)
            else:
                pill.show(State(step))
            end = time.monotonic() + seconds
            while time.monotonic() < end and not stop.is_set():
                if step == "recording":
                    pill.level(voice(time.monotonic()))
                stop.wait(LEVEL_S)
            if stop.is_set():
                return


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--png"]:
        for path in snapshot(Path(args[1])):
            print(path)
        return 0
    return demo("right_option", float(args[0]) if args else math.inf)


def shot(name: str, grey: float) -> Any:
    """Draw the Recording state with its tag over a plain grey, offscreen at 2x."""
    w, h = CANVAS
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(  # noqa: E501
        None, int(w * SCALE), int(h * SCALE), 8, 4, True, False, AppKit.NSDeviceRGBColorSpace, 0, 0
    )
    rep.setSize_(CANVAS)
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    try:
        AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(grey, grey, grey, 1.0).set()
        AppKit.NSRectFill(((0, 0), CANVAS))
        size = SIZES[State.RECORDING]
        paint(Look(State.RECORDING, hover=False, size=size, heights=HEIGHTS), w)
        text = tag_text(name)
        (x, y), (tw, _) = tag_frame(w, size[1], tag_width(text))
        move = AppKit.NSAffineTransform.transform()
        move.translateXBy_yBy_(x, y)
        move.concat()
        paint_tag(text, tw, Display())
    finally:
        AppKit.NSGraphicsContext.restoreGraphicsState()
    return rep


def snapshot(folder: Path) -> list[Path]:
    """Write PNGs of the short and long tag over light and dark backgrounds, without a window."""
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for kind, name in SHOTS.items():
        for look, grey in BACKGROUNDS.items():
            path = folder / f"recording-{kind}-{look}.png"
            png = shot(name, grey).representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
            path.write_bytes(bytes(png))
            paths.append(path)
    return paths


def demo(key: str, limit: float = math.inf) -> int:
    """Show the pill for this key, cycling the states until Ctrl-C or `limit` seconds."""
    use_accessory_policy()
    pill = Pill()
    overlay = attach(pill, name_of(key))
    stop = threading.Event()
    worker = threading.Thread(target=cycle, args=(pill, stop), name="pill-demo", daemon=True)
    worker.start()
    log.info("demo.started")
    end = time.monotonic() + limit
    try:
        run_main_loop(lambda: time.monotonic() >= end)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        worker.join()
        overlay.close()
        pill.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
