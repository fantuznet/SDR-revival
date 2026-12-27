"""Read JSON that other programs wrote, so that it can be written again.

Python reads NaN, Infinity, numbers too large for a float and half a character
(`"\\ud800"`), but neither a browser nor UTF-8 can take them, and lists so deep that the
dashboard's server cannot write them. One such decode would make every page that lists
it fail. How deep Python itself reads depends on the system (Windows: under 3000).
"""

from __future__ import annotations

import json
import math
import re
import sys
from typing import Any

MAX_DEPTH = 50  # lists and mappings inside one another; decoders use two or three
READABLE = 500  # so many brackets every Python reads, however deep they are
# What the text of a value that needs a second look has in it; most lines have none.
# Fewer than 200 digits and an exponent below 100 always fit a float.
HUGE = re.compile(r"\d(?:[eE]\+?\d{3}|\d{199})")
HALF = re.compile(r"\\u[dD][89a-fA-F]|[\ud800-\udfff]")
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"?|[][{}]', re.DOTALL)  # a string, or a bracket
_read = json.JSONDecoder(parse_constant=lambda _name: None).decode  # NaN and Infinity


def loads(text: str) -> Any:
    """json.loads, with null for what is no number or too deep inside, and U+FFFD for
    half a character. A page may read ten thousand stored results: each check here is
    about as quick as the reading itself."""
    brackets = text.count("[") + text.count("{")
    if brackets > READABLE:
        text = _shallow(text)
    value = _read(text)
    if MAX_DEPTH < brackets <= READABLE and _deep(value):
        text = _shallow(text)
        value = _read(text)
    half = ("\\u" in text or not text.isascii()) and HALF.search(text)
    return _clean(value) if half or HUGE.search(text) else value


def _deep(value: Any) -> bool:
    """Are there lists or mappings more than MAX_DEPTH deep?"""
    level = [value]
    for _ in range(MAX_DEPTH):
        level = [
            v
            for c in level
            for v in (c.values() if isinstance(c, dict) else c)
            if isinstance(v, dict | list)
        ]
        if not level:
            return False
    return True


def _shallow(text: str) -> str:
    """The text with null for each list and mapping deeper than MAX_DEPTH."""
    parts, start, depth = [], 0, 0
    for found in TOKEN.finditer(text):
        if found[0] in ("[", "{"):
            if depth == MAX_DEPTH:
                parts += text[start : found.start()], "null"
            depth += 1
        elif found[0] in ("]", "}"):
            depth -= 1
            if depth == MAX_DEPTH:
                start = found.end()
    return "".join(parts) + text[start:] if depth <= MAX_DEPTH else text


def _clean(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int):
        return value if abs(value) <= sys.float_info.max else None
    if isinstance(value, str):
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    return value
