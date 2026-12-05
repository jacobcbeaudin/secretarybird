"""Commit-msg hook that refuses a message with a date, a time or a word about when the work was done."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

SCISSORS = "# ------------------------ >8 ------------------------"
EDITOR_TEMPLATE = "# Please enter "
COMMENT = "#"


# Git writes these subjects itself.
EXEMPT_PREFIXES = ("Merge branch '", "Merge commit '", "fixup! ", "squash! ", "amend! ")
REFUSED_WORDS = ("overnight", "today", "yesterday", "tonight")
DATE_PATTERNS = (
    r"\b\d{4}-\d{2}-\d{2}\b",
    r"\b\d{8}T\d{4,6}Z?\b",
    r"\b\d{1,2}/\d{1,2}/\d{2,4}\b",
    (
        r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|june?|july?|aug(?:ust)?|"
        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.? \d{1,2}(?:st|nd|rd|th)?\b"
    ),
    (
        r"\b\d{1,2}(?:st|nd|rd|th)? (?:of )?(?:january|february|march|april|june|july|august|"
        r"september|october|november|december)\b"
    ),
    r"\b\d{1,2}:\d{2}(?::\d{2})?\b",
    r"\b\d{1,2} ?(?:am|pm)\b",
)


def message_text(raw: str) -> str:
    lines = raw.splitlines()
    # Git strips "#" lines only from its editor template, not from messages given with -m or -F.
    from_editor = SCISSORS in lines or any(line.startswith(EDITOR_TEMPLATE) for line in lines)
    kept: list[str] = []
    for line in lines:
        if line == SCISSORS:
            break
        if not (from_editor and line.startswith(COMMENT)):
            kept.append(line)
    return "\n".join(kept).strip()


def problems(raw: str) -> list[str]:
    message = message_text(raw)
    if not message or message.splitlines()[0].startswith(EXEMPT_PREFIXES):
        return []
    out: list[str] = []
    for number, line in enumerate(message.splitlines(), start=1):
        if any(re.search(p, line, re.IGNORECASE) for p in DATE_PATTERNS):
            out.append(f"line {number} holds a date or a time")  # Don't quote the line itself.
        out.extend(
            f"line {number} says when the work was done ({word!r})"
            for word in REFUSED_WORDS
            if re.search(rf"\b{re.escape(word)}\b", line, re.IGNORECASE)
        )
    return out


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: python scripts/commit_msg.py <message file>", file=sys.stderr)
        return 2
    found = problems(Path(args[0]).read_text(encoding="utf-8"))
    for problem in found:
        print(f"commit message: {problem}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
