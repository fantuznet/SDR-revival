"""Stand-in for `sdrdsp netwatch` with --simulate demo: made-up networks, no signal processing.

Prints the lines the real job prints, for the same made-up scene that
`sdrdsp netwatch sim` transmits to itself (sdrdsp/netwatch_sim.py), so the
dashboard can be tried without radios. Every radio hears it a little
differently. 901 is the shared country code that no country uses, and the
TETRAPOL network has a number that was made up too.

The DMR site never sends the frequency of channel 207. Calls begin there right
after it was handed out, so the dashboard finds it by itself. `fill_history`
makes up a month of load for the history. The TETRAPOL cell names channels by
number only, and the dashboard finds the frequencies the same way.
"""

from __future__ import annotations

import json
import math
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
SITE_6 = {**SITE_5, "site": 6}
CONTROL_5, CONTROL_6, BY_TIMING = 439_100_000, 438_900_000, 438_500_000
POL_NET, POL_CODE = "99-1", 21
CALL_EVERY_S = 5.0
HISTORY_DAYS = 45


def _cell(hz: int, main: int, la: int, traffic: float, **more) -> dict:
    return {
        "frequency_hz": hz, "tetra": True, "network": OPEN_NET, "country": "Shared code (test)",
        "colour_code": 3, "location_area": la, "main_carrier": hz == main, "cell_hz": main,
        "air_encryption": False, "security": None, "encryption": CLEAR, "traffic_share": traffic,
        "neighbours": [], "granted": [], "radio_error_ppm": None, **more,
    }  # fmt: skip


def _near(hz: int, la: int) -> dict:
    return {"main_carrier_hz": hz, "location_area": la, "load": "low"}


CARRIERS = (
    _cell(MAIN, MAIN, 7, 0.15, read_share=1.0,
          neighbours=[_near(424_012_500, 8), _near(429_987_500, 9)],
          granted=[{"carrier_hz": 420_512_500, "times": 3}, {"carrier_hz": 426_737_500, "times": 1}]),
    _cell(420_512_500, MAIN, 7, 0.6, read_share=0.82),
    _cell(426_737_500, MAIN, 7, 0.3),
    _cell(424_012_500, 424_012_500, 8, 0.2),
    _cell(428_400_000, 428_400_000, 70, 0.4, network=CLOSED_NET, colour_code=9,
          air_encryption=True, encryption=CLOSED, security="class 3 (changing keys)"),
)  # fmt: skip


def _pol(hz: int, code: int, site: str | None, share: float | None, **more) -> dict:
    """A row as sdrdsp/tetrapol/monitor.py writes it."""
    cell = {"network": POL_NET, "site": site, "connected": True, "simulcast": False}
    return {
        "frequency_hz": hz, "kind": "control" if site else "traffic", "scrambling_code": code,
        **(cell if site else {}), **({} if share is None else {"traffic_share": share}), **more,
    }  # fmt: skip


def _pol_number(hz: int) -> int:
    return (hz - 360_000_000) // 10_000


def _pol_grant(hz: int, code: int, times: int) -> list[int]:
    return [_pol_number(hz), code, times, times, 0]


POL_CELL, POL_NEXT, POL_SILENT = 391_050_000, 393_450_000, 394_650_000
POL_DATA = 391_650_000
POL_CARRIERS = (
    _pol(POL_CELL, POL_CODE, "3-2-5", 0.55, read_share=0.91, location_area=7,
         neighbours=[_pol_number(POL_NEXT), _pol_number(POL_SILENT)],
         granted=[_pol_grant(391_350_000, 41, 2), _pol_grant(390_700_000, 42, 1),
                  _pol_grant(393_850_000, 43, 1)],
         own=[[_pol_number(POL_DATA), 44, "data"]]),
    _pol(POL_NEXT, POL_CODE, "3-2-6", 0.2, location_area=8,
         neighbours=[_pol_number(POL_CELL)]),
    _pol(391_350_000, 41, None, 0.5),
    _pol(390_700_000, 42, None, 0.25),
    _pol(393_850_000, 43, None, 0.1),
    _pol(POL_DATA, 44, None, None, kind="data"),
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
    _channel(CONTROL_5, type="tier3", colour_code=3, system=SITE_5, control_channel=True, read_share=0.97,
             neighbours=[{**SITE_6, "channel": 44, "online": True},
                         {**SITE_5, "site": 7, "channel": 45, "online": True}],
             channel_plan=[{"channel": 206, "frequency_hz": 438_212_500}],
             granted=[{"channel": 206, "times": 2}, {"channel": 91, "times": 1}],
             own_control_channels=[{"channel": 12, "colour_code": 3, "active": True}]),
    _channel(CONTROL_6, type="tier3", colour_code=4, system=SITE_6, control_channel=True),
    _channel(BY_TIMING, type="tier3", colour_code=3, system=SITE_5),
    _channel(438_212_500, 30, type="tier3", colour_code=3, system=SITE_5, makers=["Motorola"], read_share=0.74,
             encryption="encrypted"),
)  # fmt: skip


SCENE = {"tetra": CARRIERS, "dmr": CHANNELS, "tetrapol": POL_CARRIERS}


def _calls(start: float, end: float) -> list[tuple[float, float]]:
    """Made-up calls on channel 207 between two times: the same ones for every radio."""
    out = []
    for k in range(int(start // CALL_EVERY_S) - 1, int(end // CALL_EVERY_S) + 1):
        rng = random.Random(k)
        begin = k * CALL_EVERY_S + rng.uniform(0, 2)
        out.append((begin, begin + rng.uniform(1, 2)))
    return [(a, b) for a, b in out if b > start and a < end]


def _in_time(row: dict, start: float) -> dict:
    """The control channel and channel 207 with what happened in this block."""
    calls = _calls(start, start + BLOCK_S)
    if row["frequency_hz"] == CONTROL_5:
        given = [round(a - 0.3 - start, 2) for a, _ in calls if start <= a - 0.3 < start + BLOCK_S]
        times = [[0.4, 206, 1], [1.7, 206, 2], *([t, 207, 1] for t in given)]
        granted = [*row["granted"], *([{"channel": 207, "times": len(given)}] if given else [])]
        return {**row, "granted": granted, "grant_times": sorted(times)}
    if row["frequency_hz"] == BY_TIMING and calls:
        spans = [[max(0.0, a - start), min(BLOCK_S, b - start)] for a, b in calls]
        spans = [[round(a, 2), round(b, 2)] for a, b in spans]
        slot = _slot("1", round(sum(b - a for a, b in spans) / 0.06), "clear")
        return {**row, "encryption": "clear", "slots": [{**slot, "in_use": spans}, _slot("2", 0)]}
    return row


def result(
    system: str, hz: float, rate: float, device: str = "", seed: int = 0, start: float = 0.0
) -> dict:
    """What a radio tuned to hz would report for one block."""
    rng = random.Random(zlib.crc32(f"{device}:{seed}".encode()))
    antenna = 14 + zlib.crc32(device.encode()) % 12
    rows = []
    for place, row in enumerate(SCENE[system]):
        if abs(row["frequency_hz"] - hz) < rate / 2 - 20_000:
            level = antenna + 3 * (place % 3) + rng.uniform(-1, 1)
            if row.get("traffic_share") is not None:
                row = {**row, "looks": {"blocks": 1, "traffic_share": row["traffic_share"]}}
            rows.append({**_in_time(row, start), "level_db": round(level, 1)})
    kind = "channels" if system == "dmr" else "carriers"
    return {kind: rows, "networks": [], "candidates": len(rows), "capped": False}


def lines(device: str, given: dict, clock: Callable[[], float] = time.time) -> Iterator[dict]:
    """One line per system and block, slice after slice, for ever."""
    slices = parse_slices("slices", given.get("slices"))
    search = parse_slices("search", given.get("search"))
    blocks = max(1, round(parse_dwell(given.get("dwell")) / BLOCK_S))
    # No rate: sdrdsp would pick it for the radio, here the radio's name has to say which.
    own = next((r for driver, r in RATES.items() if driver in device), RATES["airspy"])
    rate = float(given.get("rate") or own)
    count = 0
    while slices or search:
        at = [(s, False) for s in slices]
        if search:
            at.append((search[0], True))
            search = [*search[1:], search[0]]
        for s, searching in at:
            for _ in range(blocks):
                now = clock()
                for system in s.systems:
                    yield {
                        "event": "invent", "name": system, "block": count, "t": now,
                        "freq": s.hz, "rate": rate, "seconds": BLOCK_S,
                        "watch": {"slice": str(s), "search": searching, "blocks": 1, "silent": []},
                        "result": result(system, s.hz, rate, device, count, now - BLOCK_S),
                    }  # fmt: skip
                count += 1
                yield {}  # the block is over


def run(device: str, given: dict) -> None:  # pragma: no cover - a job of its own
    for line in lines(device, given):
        if line:
            print(json.dumps(line), flush=True)
        else:
            time.sleep(BLOCK_S)


def fill_history(history, now: float) -> None:
    """A made-up month and a half of load: busy on working days, one cell that is new
    and one that went silent, and a day on which nobody listened."""
    rng = random.Random(901)
    until = int(now // 3600)
    first = until - 24 * HISTORY_DAYS
    channels = [
        # system, Hz, network, site, role, level, load at its busiest, days it was there
        ("tetra", MAIN, OPEN_NET, MAIN, "control", 24.0, 0.22, (99, 0)),
        ("tetra", 420_512_500, OPEN_NET, MAIN, "traffic", 21.0, 0.75, (99, 0)),
        ("tetra", 426_737_500, OPEN_NET, MAIN, "traffic", 19.0, 0.4, (99, 0)),
        ("tetra", 424_012_500, OPEN_NET, 424_012_500, "control", 15.0, 0.3, (99, 0)),
        ("tetra", 429_987_500, OPEN_NET, 429_987_500, "control", 9.0, 0.2, (99, 4)),
        ("tetra", 428_400_000, CLOSED_NET, 428_400_000, "control", 17.0, 0.5, (99, 0)),
        ("dmr", CONTROL_5, "31 (small)", 5, "control", 22.0, 0.05, (99, 0)),
        ("dmr", 438_212_500, "31 (small)", 5, "traffic", 20.0, 0.6, (99, 0)),
        ("dmr", BY_TIMING, "31 (small)", 5, "traffic", 18.0, 0.35, (99, 0)),
        ("dmr", CONTROL_6, "31 (small)", 6, "control", 12.0, 0.1, (1.5, 0)),
        ("dmr", 438_700_000, "", "", "traffic", 25.0, 0.12, (99, 0)),
        ("tetrapol", POL_CELL, POL_NET, "3-2-5", "control", 20.0, 0.8, (99, 0)),
        ("tetrapol", 391_350_000, POL_NET, "3-2-5", "traffic", 18.0, 0.6, (99, 0)),
        ("tetrapol", POL_NEXT, POL_NET, "3-2-6", "control", 14.0, 0.4, (99, 0)),
    ]
    idle = time.localtime(now - 9 * 86400)[:3]
    for hour in range(first, until):
        ago = (until - hour) / 24
        at = time.localtime(hour * 3600)
        if at[:3] == idle:
            continue
        day = 0.35 if at.tm_wday > 4 else 1.0
        shape = day * (0.08 + 0.92 * math.exp(-(((at.tm_hour - 11) / 4.5) ** 2)))
        rows = []
        for system, hz, net, site, role, level, busy, (came, went) in channels:
            if went <= ago <= came:
                on = 3600.0 if role == "control" else 700.0
                load = min(1.0, busy * shape * rng.uniform(0.7, 1.3))
                db = round(level + rng.uniform(-2, 2), 1)
                handed = round(load * 40) if role == "traffic" and net else 0
                rows.append((system, hz, net, str(site), role, db, on, round(load * on, 2), handed))
        slices = [
            ("tetra", 419_000_000, 431_000_000, 3600.0),
            ("dmr", 438_000_000, 440_000_000, 3600.0),
            ("tetrapol", 390_000_000, 395_000_000, 3600.0),
        ]
        history.add(hour, rows, slices)
