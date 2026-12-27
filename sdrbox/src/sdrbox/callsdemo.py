"""Stand-in for `sdrdsp calls` with --simulate demo: made-up calls and texts, none received.

Test mode shows as running, so that the panel can be tried with everything it says.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from .callchannels import parse_channels
from .invent import PanelError

HOUR_S = 3600
# system, Hz, slot, colour code, seconds ago, length, wrong bits, seconds missed, allowed
CALLS = (
    ("dmr", 438_512_500, "1", 1, 240, 7.2, 0.0, 0.0, "amateur"),
    ("dmr", 438_512_500, "1", 1, 255, 11.88, 0.0012, 0.0, "amateur"),
    ("dmr", 438_512_500, "2", 1, 610, 3.6, 0.0004, 0.0, "amateur"),
    ("dmr", 451_212_500, "1", 7, 1_830, 21.6, 0.0008, 0.0, "test"),
    ("dmr", 451_212_500, "1", 7, 1_860, 5.04, 0.0461, 0.54, "test"),
    ("tetra", 438_900_000, "3", 12, 3_120, 9.36, 0.0031, 0.0, "amateur"),
    ("dmr", 438_712_500, None, 3, 5_400, 14.4, 0.0189, 0.12, "amateur"),
)
# system, Hz, slot, colour code, seconds ago, text, allowed
TEXTS = (
    (
        "dmr",
        438_512_500,
        "2",
        1,
        420,
        "Radio check at 19:00 on the repeater. Please confirm.",
        "amateur",
    ),
    (
        "tetra",
        438_900_000,
        "1",
        12,
        2_950,
        "Exercise starts at 14:30\nMeet at the club station",
        "amateur",
    ),
    ("dmr", 451_212_500, "1", 7, 1_800, "Test 3 of the new handhelds", "test"),
)
WHO = {"amateur": ("", "amateur band"), "test": ("HB9XYZ", "setting up our own repeater")}


def _entry(what: str, system: str, hz: int, slot: str | None, colour: int, start: float,
           kind: str) -> dict:  # fmt: skip
    day, clock = time.strftime("%Y-%m-%d %H%M%S", time.localtime(start)).split()
    who, reason = WHO[kind]
    return {
        "id": f"{day}/{clock}-{hz / 1e6:.5f}-{slot or 'x'}", "kind": what,
        "system": system, "frequency_hz": hz, "slot": slot, "colour_code": colour, "start": start,
        "allowed": {"kind": kind, "who": who, "reason": reason},
        "until": start + 30 * 24 * HOUR_S, "sound": False,
    }  # fmt: skip


def call(row: tuple, now: float) -> dict:
    system, hz, slot, colour, ago, seconds, errors, missed, kind = row
    about = _entry("speech", system, hz, slot, colour, now - ago, kind)
    return {**about, "seconds": seconds, "missed_s": missed, "error_rate": errors}


def text(row: tuple, now: float) -> dict:
    system, hz, slot, colour, ago, written, kind = row
    return {**_entry("text", system, hz, slot, colour, now - ago, kind), "text": written}


class Box:
    """Answers what `sdrdsp calls` would answer on a box with these calls."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        who, reason = WHO["test"]
        until = clock() + 1.5 * HOUR_S
        self.test: dict | None = {"kind": "test", "who": who, "reason": reason, "keep_days": 3,
                                  "channels": [451_212_500.0], "until": until}  # fmt: skip
        now = clock()
        both = [*(call(row, now) for row in CALLS), *(text(row, now) for row in TEXTS)]
        self.calls = sorted(both, key=lambda c: -c["start"])

    def ask(self, argv: list[str], timeout: float = 0, slot: Any = None) -> dict:
        words = [a for a in argv if not a.startswith("--")]
        given = dict(a[2:].split("=", 1) for a in argv if a.startswith("--") and "=" in a)
        if words[0] == "delete":
            self.calls = [c for c in self.calls if c["id"] not in words[1:]]
            return {"deleted": words[1:]}
        if words[0] == "sound":
            raise PanelError("the demo has no voice decoder")
        if words == ["test", "stop"]:
            self.test = None
        elif words == ["test", "start"]:
            if len(given["who"]) < 3 or len(given["reason"]) < 3:
                raise PanelError("say who answers for it and why listening is allowed")
            channels = [float(a[7:]) for a in argv if a.startswith("--freq=")]
            until = self.clock() + float(given["hours"]) * HOUR_S
            self.test = {
                **given,
                "kind": "test",
                "keep_days": 3,
                "channels": channels,
                "until": until,
            }
        return {
            "total": len(self.calls), "bytes": 10_000 * len(self.calls), "most_bytes": 2 * 1024**3,
            "allowed": {
                "amateur_bands": [[144_000_000, 146_000_000], [430_000_000, 440_000_000]],
                "permanent": None, "test": self.test, "trouble": None, "test_max_hours": 24,
                "voice_decoders": {"dmr": False, "tetra": False},
            },
            "calls": self.calls,
        }  # fmt: skip


def lines(channels: list, now: float, count: int) -> list[dict]:
    """What a recording job prints in its `count`-th minute."""
    channels = parse_channels(channels)
    status = [
        {"system": w.system, "frequency_hz": w.hz, "colour_code": i + 1, "speech_s": round(18.0 * (count + 1) / (i + 1), 1),
         "encrypted": i, "unconfirmed": 0, "closed_data": 2 * i}
        for i, w in enumerate(channels)
    ]  # fmt: skip
    row = (channels[0].system, channels[0].hz, "1", 1, 5, 4.32, 0.0006, 0.0, "amateur")
    one = {**call(row, now), "event": "call", "allowed": "amateur"}
    total = {"kept": count + 1, "not_allowed": 0, "left_out": 0}
    total.update(
        input_s=(count + 1) * 20,
        processing_s=(count + 1) * 6,
        cpu_s=(count + 1) * 5,
        queue=0,
        peak_queue=2,
        queue_limit=8,
        dropped_s=0,
        overflows=0,
        gaps=0,
        at_risk=0,
    )
    return [one, {"event": "calls", "t": now, "channels": status, **total}]


def run(
    channels: list, seconds: float | None = None
) -> None:  # pragma: no cover - a job of its own
    began = time.monotonic()
    end = began + seconds if seconds is not None else float("inf")
    count = 0
    while time.monotonic() < end:
        for line in lines(channels, time.time(), count):
            if line["event"] == "calls":
                elapsed = time.monotonic() - began
                line.update(input_s=elapsed, processing_s=elapsed * 0.3, cpu_s=elapsed * 0.25)
            print(json.dumps(line), flush=True)
        count += 1
        time.sleep(max(0, min(20, end - time.monotonic())))
    final = lines(channels, time.time(), max(count - 1, 0))[-1]
    elapsed = time.monotonic() - began
    final.update(input_s=elapsed, processing_s=elapsed * 0.3, cpu_s=elapsed * 0.25, final=True)
    print(json.dumps(final), flush=True)
