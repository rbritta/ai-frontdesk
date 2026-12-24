"""A reply as the person reads it: without the marks of Markdown WhatsApp shows as they were typed.

The prompt asks for plain text, and a model now and then writes `**10:00**` all the same. What goes is what
WhatsApp does not read: `**bold**`, `__bold__`, a heading's `#`, a link written `[text](address)`. What it does
read stays: `*bold*`, `_italic_`, a list, a word in backticks. No word is taken out, and a mark with no pair
is left as it is."""

from __future__ import annotations

import re

STARS = re.compile(r"(\*{2,3})(?=[^\s*])(.+?)(?<=[^\s*])\1")
# two underscores inside a word are part of it: a file's name, an address
LINES = re.compile(r"(?<!\w)__(?=[^\s_])(.+?)(?<=[^\s_])__(?!\w)")
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(?=\S)", re.MULTILINE)
LINK = re.compile(r"!?\[([^\[\]\n]+)\]\((https?://|mailto:|tel:)([^\s()]+)\)")


def _link(match: re.Match) -> str:
    text, scheme, rest = match.groups()
    address = scheme + rest if scheme.startswith("http") else rest
    return address if text in (address, rest) else f"{text} ({address})"


def without_markdown(text: str) -> str:
    """`text` with those marks taken out, and every word where it was."""
    text = LINES.sub(r"\1", STARS.sub(r"\2", text))
    return LINK.sub(_link, HEADING.sub("", text)).strip()
