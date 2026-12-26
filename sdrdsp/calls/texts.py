"""Text messages of both systems: what one is, and how its characters are read.

Radios say how a text is written, mostly in one of the old 8-bit alphabets or in UTF-16.
A text is kept only when every character of it can be read that way and it looks like
writing. An encrypted message that nothing announced as one does not: its characters
are drawn from everywhere, control codes and unassigned ones among them.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

MAX_TEXT = 1024  # characters

# Letters of one text come from one of these, beside those before U+0590 and signs.
_SCRIPTS = (
    range(0x0590, 0x0900),  # Hebrew, Arabic
    range(0x0900, 0x0E00),  # of India
    range(0x0E00, 0x1000),  # Thai, Lao, Tibetan
    range(0x10A0, 0x1100),  # Georgian
    range(0x3040, 0xA000),  # Japanese, Chinese
    range(0xAC00, 0xD7A4),  # Korean
)
_PLAIN = 0x0590
_FORBIDDEN = {"Cc", "Cn", "Co", "Cs"}  # control codes, unassigned, private, half characters


@dataclass
class Text:
    """A text message that was sent in clear."""

    start: float  # seconds from the start of the stream
    slot: str | None
    colour_code: int | None
    mode: str
    text: str
    form: str  # how it was packed
    system: str = "dmr"


class Once:
    """Radios send a text again until somebody confirms it. This lets it through once."""

    REPEAT_S = 30.0

    def __init__(self):
        self.told: dict[str, float] = {}

    def new(self, text: str, when: float) -> bool:
        self.told = {t: at for t, at in self.told.items() if when - at < self.REPEAT_S}
        first = text not in self.told
        self.told[text] = when
        return first


def readable(text: str) -> str | None:
    """The text without what fills it up, or None where it does not look like writing."""
    text = text.rstrip("\0").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text or len(text) > MAX_TEXT:
        return None
    scripts = set()
    for c in text:
        if c not in "\n\t" and unicodedata.category(c) in _FORBIDDEN:
            return None
        if ord(c) >= _PLAIN and unicodedata.category(c)[0] in "LM":
            scripts.add(next((i for i, s in enumerate(_SCRIPTS) if ord(c) in s), -1))
    return text if len(scripts) <= 1 and any(c.isalnum() for c in text) else None


def decode(data: bytes, charset: str) -> str | None:
    """Text in one of Python's character sets. UTF-16 without a mark is high byte first."""
    if charset == "utf-16" and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        charset = "utf-16-be"
    try:
        return readable(data.decode(charset))
    except UnicodeDecodeError:
        return None


def seven_bits(bits, count: int) -> str | None:
    """`count` characters of 7 bits each, packed without a gap: ISO 646, which is ASCII."""
    values = [int("".join(map(str, map(int, bits[7 * i : 7 * i + 7]))), 2) for i in range(count)]
    return readable("".join(map(chr, values)))
