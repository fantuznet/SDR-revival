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
# What the text of a value that needs a second look has in it; most lines have none.
# Fewer than 200 digits and an exponent below 100 always fit a float.
SUSPECT = re.compile(r"NaN|Infinity|\\u[dD][89a-fA-F]|[\ud800-\udfff]|[eE]\+?\d{3}|\d{200}")
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"?|[][{}]', re.DOTALL)  # a string, or a bracket


def loads(text: str) -> Any:
    """json.loads, with null for what is no number or too deep inside, and U+FFFD for
    half a character."""
    if text.count("[") + text.count("{") > MAX_DEPTH:
        text = _shallow(text)
    value = json.loads(text)
    return _clean(value) if SUSPECT.search(text) else value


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
