"""Stand-in for `sdrdsp netwatch` with --simulate demo: made-up networks, no signal processing.

Prints the lines the real job prints, for the same made-up scene that
`sdrdsp netwatch sim` transmits to itself (sdrdsp/netwatch_sim.py), so the
dashboard can be tried without radios. Every radio hears it a little
differently. 901 is the shared country code that no country uses.
"""

from __future__ import annotations

import json
import random
import time
import zlib
from collections.abc import Callable, Iterator

from .netplan import RATES, parse_dwell, parse_slices

BLOCK_S = 2.5
CLEAR = "clear: no air-interface encryption offered or seen"
CLOSED = "signalling encrypted"
OPEN_NET, CLOSED_NET = "901-9999", "901-8888"
MAIN = 420_112_500
SITE_5 = {"model": "small", "net": 31, "site": 5}


def _cell(hz: int, main: int, la: int, traffic: float, **more) -> dict:
    return {
        "frequency_hz": hz, "tetra": True, "network": OPEN_NET, "country": "Shared code (test)",
        "colour_code": 3, "location_area": la, "main_carrier": hz == main, "cell_hz": main,
        "air_encryption": False, "security": None, "encryption": CLEAR, "traffic_share": traffic,
        "neighbours": [], "granted": [], "radio_error_ppm": None, **more,
    }  # fmt: skip


def _near(hz: int, la: int) -> dict:
    return {"main_carrier_hz": hz, "location_area": la, "network": OPEN_NET, "load": "low"}


CARRIERS = (
    _cell(MAIN, MAIN, 7, 0.15, neighbours=[_near(424_012_500, 8), _near(429_987_500, 9)],
          granted=[{"carrier_hz": 420_512_500, "times": 3}, {"carrier_hz": 426_737_500, "times": 1}]),
    _cell(420_512_500, MAIN, 7, 0.6),
    _cell(426_737_500, MAIN, 7, 0.3),
    _cell(424_012_500, 424_012_500, 8, 0.2),
    _cell(428_400_000, 428_400_000, 70, 0.4, network=CLOSED_NET, colour_code=9,
          air_encryption=True, encryption=CLOSED, security="class 3 (changing keys)"),
)  # fmt: skip


def _slot(slot: str, voice: int, encryption: str | None = None) -> dict:
    return {"slot": slot, "voice_bursts": voice, "data_bursts": 0, "encryption": encryption}


def _channel(hz: int, voice: int = 0, **more) -> dict:
    return {
        "frequency_hz": hz, "type": "conventional", "colour_code": 1, "system": None,
        "control_channel": False, "trunking": None, "makers": [],
        "encryption": "clear" if voice else "unknown",
        "slots": [_slot("1", voice, "clear" if voice else None), _slot("2", 0)], **more,
    }  # fmt: skip


CHANNELS = (
    _channel(438_700_000, 20),
    _channel(439_100_000, type="tier3", colour_code=3, system=SITE_5, control_channel=True,
             neighbours=[{"model": "small", "net": 31, "site": 6, "channel": 44, "online": True}],
             channel_plan=[{"channel": 206, "frequency_hz": 438_212_500}],
             granted=[{"channel": 206, "times": 2}, {"channel": 91, "times": 1}]),
    _channel(438_212_500, 30, type="tier3", colour_code=3, system=SITE_5, makers=["Motorola"],
             encryption="encrypted"),
)  # fmt: skip


def result(system: str, hz: float, rate: float, device: str = "", seed: int = 0) -> dict:
    """What a radio tuned to hz would report for one block."""
    rng = random.Random(zlib.crc32(f"{device}:{seed}".encode()))
    antenna = 14 + zlib.crc32(device.encode()) % 12
    rows = []
    for place, row in enumerate(CARRIERS if system == "tetra" else CHANNELS):
        if abs(row["frequency_hz"] - hz) < rate / 2 - 20_000:
            level = antenna + 3 * (place % 3) + rng.uniform(-1, 1)
            rows.append({**row, "level_db": round(level, 1)})
    kind = "carriers" if system == "tetra" else "channels"
    return {kind: rows, "networks": [], "candidates": len(rows), "capped": False}


def lines(device: str, given: dict, clock: Callable[[], float] = time.time) -> Iterator[dict]:
    """One line per system and block, slice after slice, for ever."""
    slices = parse_slices("slices", given.get("slices"))
    search = parse_slices("search", given.get("search"))
    blocks = max(1, round(parse_dwell(given.get("dwell")) / BLOCK_S))
    rate = float(given.get("rate") or RATES["airspy"])
    count = 0
    while slices or search:
        at = [(s, False) for s in slices]
        if search:
            at.append((search[0], True))
            search = [*search[1:], search[0]]
        for s, searching in at:
            for _ in range(blocks):
                for system in s.systems:
                    yield {
                        "event": "invent", "name": system, "block": count, "t": clock(),
                        "freq": s.hz, "rate": rate, "seconds": BLOCK_S,
                        "watch": {"slice": str(s), "search": searching},
                        "result": result(system, s.hz, rate, device, count),
                    }  # fmt: skip
                count += 1
                yield {}  # the block is over


def run(device: str, given: dict) -> None:  # pragma: no cover - a job of its own
    for line in lines(device, given):
        if line:
            print(json.dumps(line), flush=True)
        else:
            time.sleep(BLOCK_S)
