"""Read JSON that other programs wrote, so that it can be written again.

Python reads NaN, Infinity, numbers too large for a float and half a character
(`"\\ud800"`), but neither a browser nor UTF-8 can take them, and lists thousands deep,
which the dashboard's server cannot write. One such decode would make every page that
lists it fail.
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


def loads(text: str) -> Any:
    """json.loads, with null for what is no number or too deep inside, and U+FFFD for
    half a character."""
    value = json.loads(text)
    deep = text.count("[") + text.count("{") > MAX_DEPTH
    return _clean(value, MAX_DEPTH) if deep or SUSPECT.search(text) else value


def _clean(value: Any, left: int) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int):
        return value if abs(value) <= sys.float_info.max else None
    if isinstance(value, str):
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(value, list | dict) and left < 1:
        return None
    if isinstance(value, list):
        return [_clean(v, left - 1) for v in value]
    if isinstance(value, dict):
        return {_clean(k, left): _clean(v, left - 1) for k, v in value.items()}
    return value
