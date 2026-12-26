"""Read JSON that other programs wrote, so that it can be written again.

Python reads NaN, Infinity, numbers too large for a float and half a character
(`"\\ud800"`), but neither a browser nor UTF-8 can take them. One such decode would
make every page that lists it fail.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

# What the text of a value that needs a second look has in it; most lines have none.
SUSPECT = re.compile(r"NaN|Infinity|\\u[dD][89a-fA-F]|[\ud800-\udfff]|[eE]\+?\d{3}|\d{300}")


def loads(text: str) -> Any:
    """json.loads, with null for what is no number and U+FFFD for half a character."""
    value = json.loads(text)
    return _clean(value) if SUSPECT.search(text) else value


def _clean(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    return value
