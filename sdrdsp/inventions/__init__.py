"""Inventions: fun and useful things to do with the SDR box, each one runnable.

Every module has META (title, hardware, ratings 1-5), demo(seed) that
simulates a scene and checks its own answer, and run(path, opts) for real
recordings or decoder logs. `python3 -m sdrdsp invent list` shows them;
docs/inventions.md explains the physics, use cases and legal limits.

Everything here only receives. Nothing decrypts, jams or transmits.
"""

from __future__ import annotations

import importlib
from types import ModuleType

MODULES = (
    "passive_radar",
    "aircraft_weather",
    "hydrogen",
    "remote_id",
    "meteors",
    "presence",
    "ism_census",
    "sid",
    "sferics",
    "navaids",
    "doppler_pass",
    "spectrum_watch",
    "clocks",
    "wifi_census",
    "wspr",
    "aprs",
    "inmarsat",
    "coax_light",
    "crystal_tempco",
    "trunk_id",
    "trunk_stats",
    "pmr446",
    "sidereal",
    "refraction",
)


def load(module: str) -> ModuleType:
    return importlib.import_module(f"{__name__}.{module}")


def registry() -> dict[str, ModuleType]:
    """Name (as in META, e.g. 'passive-radar') to module, in catalogue order."""
    return {load(m).META["name"]: load(m) for m in MODULES}


def score(meta: dict) -> int:
    """Overall pick score: inventive and useful count, difficulty costs a little."""
    return 2 * meta["inventiveness"] + 2 * meta["usefulness"] - meta["difficulty"]
