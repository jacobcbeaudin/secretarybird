"""Provide a made-up dictionary and past dictations for the Dictionary page demo."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from secretarybird import dbkey, dictionary, history, private, tomlfile
from secretarybird.dictionary import DictionaryFile, Term
from secretarybird.macos import runloop
from secretarybird.ui.dictionary import factory

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from secretarybird.ui.shell import PageFactory


DEMO_TERMS = (
    Term("400 IM", ("former IM", "four hundred I M")),
    Term("NeMo", ("nemo",)),
    Term("README", ("read me",)),
    Term("Linear"),
    Term("decode_greedy", ("decode greedy",)),
)
DEMO_TEXTS = (
    "We ship the former IM fix after lunch.",
    "Open the read me and check the linear ramp.",
    "Nemo has a decode greedy path.",
    "Then the four hundred I M swim.",
)


class DemoReader(history.Reader):
    def __init__(self, folder: Path, texts: Sequence[str]) -> None:
        super().__init__(folder, dbkey.Key.new())  # The demo never opens this history.
        self.texts = tuple(texts)

    @override
    def dictations(self) -> history.Lines[history.Dictation]:
        made = (history.Dictation.from_record({"id": f"demo-{n}", "text": t}) for n, t in enumerate(self.texts))
        return history.Lines(tuple(d for d in made if d is not None))


def demo_page(folder: Path) -> PageFactory:
    private.make_private_folder(folder)
    path = folder / "dictionary.toml"
    path.write_text("# made up for the demo\n" + dictionary.encode(dictionary.check(DEMO_TERMS)))
    writer = tomlfile.Writer(runloop.on_main_queue, name="demo-writer")
    return factory(DictionaryFile(path), DemoReader(folder, DEMO_TEXTS), writer)
