"""The channels of a `command: calls` station (sdrbox/calls.py), for all who start or guard it."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, NamedTuple

from .units import parse_freq

NAME = "calls"
WEIGHT = {"dmr": 1, "tetra": 2}  # as in sdrdsp/calls/live.py, with MAX_CHANNELS
MAX_CHANNELS = 16
RANGE = (30e6, 1e9)


class CallsError(ValueError):
    pass


class Wanted(NamedTuple):
    """A channel, as `sdrdsp calls live --freq` names it."""

    hz: int
    system: str = "dmr"

    def __str__(self) -> str:
        return str(self.hz) if self.system == "dmr" else f"{self.system}:{self.hz}"


def _wanted(item: Any) -> Wanted:
    system, colon, hz = str(item).strip().rpartition(":")
    system = system.strip().lower() if colon else "dmr"
    if system not in WEIGHT:
        raise CallsError("channels: use 438.5125M for DMR and tetra:420.1125M for TETRA")
    try:
        if not isinstance(item, str | int | float) or len(str(item)) > 32:
            raise ValueError
        found = parse_freq(hz if colon else item)
    except (ValueError, OverflowError):
        raise CallsError("channels: use frequencies such as 438.5125M") from None
    if not RANGE[0] <= found <= RANGE[1]:
        raise CallsError("DMR and TETRA live between 30 MHz and 1 GHz")
    return Wanted(found, system)


def parse_channels(value: Any, at_least: int = 1) -> list[Wanted]:
    """'438.5125M, tetra:420.1125M' or a list of them, for `command: calls` and the panel."""
    if isinstance(value, str) and len(value) <= 1024:
        value = [part for part in re.split(r"[,;\n]+", value) if part.strip()]
    if value is None:
        value = []
    if not isinstance(value, list) or not at_least <= len(value) <= MAX_CHANNELS:
        raise CallsError(f"channels: name {at_least} to {MAX_CHANNELS} frequencies")
    out: dict[int, Wanted] = {}
    for channel in map(_wanted, value):
        if channel.hz in out:
            raise CallsError(f"{channel.hz} Hz appears twice. Choose one mode per frequency.")
        out[channel.hz] = channel
    if sum(WEIGHT[w.system] for w in out.values()) > MAX_CHANNELS:
        raise CallsError(f"channels: a TETRA carrier counts as two, and {MAX_CHANNELS} is the most")
    return list(out.values())


def frequencies(value: Any, at_least: int = 1) -> list[int]:
    return [w.hz for w in parse_channels(value, at_least)]


def folder(data_dir: Path) -> Path:
    return Path(data_dir) / NAME


def recording_options(raw: dict) -> list[str]:
    """Only typed recorder options may cross the station/worker boundary."""
    if raw.get("args"):
        raise CallsError("calls: use seconds and no_sound instead of args")
    flags = []
    if "seconds" in raw:
        seconds = raw["seconds"]
        if type(seconds) not in (int, float) or not 0 < seconds < float("inf"):
            raise CallsError("seconds must be a finite positive number")
        flags.extend(["--seconds", str(seconds)])
    if not isinstance(raw.get("no_sound", False), bool):
        raise CallsError("no_sound must be true or false")
    if raw.get("no_sound"):
        flags.append("--no-sound")
    return flags
