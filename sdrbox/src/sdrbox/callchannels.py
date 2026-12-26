"""The channels of a `command: calls` station (sdrbox/calls.py), for all who start or guard it."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .units import parse_freq

NAME = "calls"
MAX_CHANNELS = 16  # sdrdsp/calls/live.py
DMR_RANGE = (30e6, 1e9)


class CallsError(ValueError):
    pass


def parse_channels(value: Any, at_least: int = 1) -> list[int]:
    """'438.5125M, 438.7M' or a list of frequencies, for `command: calls` and the panel."""
    if isinstance(value, str) and len(value) <= 1024:
        value = [part for part in re.split(r"[,;\n]+", value) if part.strip()]
    if value is None:
        value = []
    if not isinstance(value, list) or not at_least <= len(value) <= MAX_CHANNELS:
        raise CallsError(f"channels: name {at_least} to {MAX_CHANNELS} frequencies")
    out = []
    for item in value:
        try:
            if not isinstance(item, str | int | float) or len(str(item)) > 32:
                raise ValueError
            hz = parse_freq(item)
        except (ValueError, OverflowError):
            raise CallsError("channels: use frequencies such as 438.5125M") from None
        if not DMR_RANGE[0] <= hz <= DMR_RANGE[1]:
            raise CallsError("DMR lives between 30 MHz and 1 GHz")
        if hz not in out:
            out.append(hz)
    return out


def folder(data_dir: Path) -> Path:
    return Path(data_dir) / NAME
