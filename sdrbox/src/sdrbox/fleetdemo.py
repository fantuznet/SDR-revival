"""A made-up fleet for `sdrbox --simulate demo serve`: three boxes to look at.

One runs well, one has a radio missing, one stopped answering. Everything goes
through the same code as real boxes (fleet.py): only the question to the
machine is answered here. Start and Stop work, in memory.
"""

from __future__ import annotations

import json
import math
import re
import time
import urllib.parse
from dataclasses import replace
from typing import Any

from .fleetnode import MESSAGES_PATH
from .remotes import Remote

STEP = 20.0  # one more decode every 20 s, the same ones in turn

REMOTES = [
    Remote("attic", "attic-pi.example", key_file="/demo/attic.key", radios=True),
    Remote("garden", "garden-pi.example", key_file="/demo/garden.key", radios=False),
    Remote("clubhouse", "10.8.0.4", key_file="/demo/clubhouse.key", radios=False),
]


def _radio(name: str, driver: str, active: str = "", problem: str = "") -> dict:
    return {
        "name": name, "driver": driver, "present": not problem, "problem": problem,
        "active": active, "in_use": False,
    }  # fmt: skip


def _station(name: str, device: str, what: str, state: str = "running", hour: int = 0, **more):
    return {
        "name": name, "device": device, "what": what, "state": state,
        "autostart": True, "restarts": 0, "error": "", "hour": hour, **more,
    }  # fmt: skip


BOXES: dict[str, dict[str, Any]] = {
    "attic": {
        "host": "attic-pi",
        "board": {"key": "pi4", "model": "Raspberry Pi 4 Model B Rev 1.5"},
        "system": {"temp_c": 51.6, "load": 0.92, "cpus": 4, "uptime_s": 1_209_600,
                   "memory": {"total": 4_000_000_000, "available": 2_900_000_000},
                   "disk": {"total": 250_000_000_000, "free": 181_000_000_000}},
        "radios": [_radio("rtl-adsb", "rtlsdr", "adsb"), _radio("rtl-ism", "rtlsdr", "sensors"),
                   _radio("airspy", "airspy")],
        "stations": [_station("adsb", "rtl-adsb", "readsb @ 1090 MHz"),
                     _station("sensors", "rtl-ism", "rtl_433 @ 433.92 MHz", hour=214),
                     _station("airspy-shared", "airspy", "free for SDR++ / GNU Radio", "stopped",
                              autostart=False)],
        "health": {"PASS": 9, "WARN": 0, "FAIL": 0, "problems": []},
        "control": True,
        "messages": True,
    },
    "garden": {
        "host": "garden-pi",
        "board": {"key": "pi3", "model": "Raspberry Pi 3 Model B Plus Rev 1.3"},
        "system": {"temp_c": 63.4, "load": 1.87, "cpus": 4, "uptime_s": 266_400,
                   "memory": {"total": 1_000_000_000, "available": 390_000_000},
                   "disk": {"total": 32_000_000_000, "free": 19_500_000_000}},
        "radios": [_radio("rtl-aprs", "rtlsdr", "aprs"),
                   _radio("rtl-ais", "rtlsdr", problem="not plugged in")],
        "stations": [_station("aprs", "rtl-aprs", "direwolf @ 144.8 MHz", hour=37),
                     _station("ais", "rtl-ais", "ais-catcher @ 162 MHz", "failed", restarts=5,
                              error="radio rtl-ais is not plugged in")],
        "health": {"PASS": 5, "WARN": 1, "FAIL": 1, "problems": [
            {"device": "rtl-ais", "check": "present", "status": "FAIL", "detail": "not plugged in"},
            {"device": "storage", "check": "USB disk", "status": "WARN",
             "detail": "none attached: recordings go to the SD card"}]},
        "control": False,
        "messages": False,
    },
}  # fmt: skip

# What the boxes have planned: radio, what, station, hours from now, minutes long, status.
PLANS = {
    "attic": [
        ("airspy", "METEOR-M2 4", "meteor", 1.6, 14, "planned"),
        ("airspy", "METEOR-M2 3", "meteor", 4.1, 13, "planned"),
        ("airspy", "night-airband", "airspy-shared", 9.0, 120, "planned"),
        ("rtl-ism", "METEOR-M2 4", "meteor-rtl", 1.6, 14, "skipped"),
    ],
}

HEARD = {
    "attic": [
        ("sensors", "ism", "Demo-TH 71", "Weather sensor", "temperature 4.2 °C · humidity 81 %"),
        ("sensors", "ism", "Demo-TH 12", "Weather sensor", "temperature 19.8 °C · humidity 44 %"),
        ("sensors", "ism", "Demo-Rain 5", "Rain gauge", "rain 12.4 mm"),
    ],
    "garden": [
        ("aprs", "aprs", "N0CALL-9", "Car", "course 210° · speed 48 km/h"),
        ("aprs", "aprs", "N0CALL-13", "Weather station", "wind 14 km/h · temperature 5 °C"),
    ],
}


def places(name: str, now: float) -> list[dict]:
    """What the made-up boxes add to the map: a car, a weather station, two aircraft."""
    from .trafficmap import DEMO_HOME

    lat, lon = DEMO_HOME
    turn = now / 1200 % 1 * 2 * math.pi
    if name == "garden":
        return [
            {"kind": "aprs", "ident": "N0CALL-9", "station": "aprs", "time": now - 20,
             "lat": lat + 0.32 + 0.05 * math.sin(turn), "lon": lon + 0.4 + 0.08 * math.cos(turn),
             "course": round(math.degrees(-turn)) % 360, "speed_kmh": 48, "symbol": "/>"},
            {"kind": "aprs", "ident": "N0CALL-13", "station": "aprs", "time": now - 340,
             "lat": lat + 0.41, "lon": lon + 0.22, "symbol": "/_", "comment": "Weather station"},
        ]  # fmt: skip
    return [
        {"kind": "adsb", "ident": hexid, "label": flight, "station": "adsb", "time": now - 2,
         "lat": lat + 0.9 + 0.3 * math.sin(turn + i), "lon": lon + 0.7 + 0.5 * math.cos(turn + i),
         "alt_m": 10_400 - 3000 * i, "speed_kmh": 820,
         "course": round(math.degrees(-turn - i)) % 360}
        for i, (hexid, flight) in enumerate((("4ca001", "DEMO41"), ("4ca002", "DEMO42")))
    ]  # fmt: skip


def messages(name: str, asked: dict[str, str], now: float) -> dict:
    """A page of a made-up message log: the decodes of HEARD in turn, for a day back."""
    source, rows, newest = f"demo-{name}", HEARD[name], int(now // STEP)
    after = int(asked.get("after") or 0)
    anew = asked.get("source") != source or not 0 < after <= newest
    after = max(0 if anew else after, newest - int(86400 / STEP))
    last = min(newest, after + int(asked.get("limit") or 1))
    page = []
    for turn in range(after + 1, last + 1):
        station, kind, ident, label, text = rows[turn % len(rows)]
        page.append({"id": turn, "time": turn * STEP, "station": station, "kind": kind,
                     "ident": ident, "label": label, "data": {"text": text}})  # fmt: skip
    return {
        "source": source, "anew": anew, "messages": page,
        "after": last, "at": last * STEP, "newest": newest,
    }  # fmt: skip


class Demo:
    """Answers for one made-up box (stands in for fleet.Asker)."""

    expires = None

    def __init__(self, remote: Remote):
        self.name = remote.name
        self.started = time.time() - 86400
        self.states: dict[str, str] = {}

    def __call__(self, method: str, path: str, timeout: float) -> tuple[int, bytes]:
        box = BOXES.get(self.name)
        if box is None:
            return 0, b"no route to host"
        if method == "POST":
            found = re.fullmatch(r".*/stations/([^/]+)/(start|stop)", path)
            if not box["control"] or not found:
                return 403, b'{"detail": "this box is shared for looking only"}'
            if found[1] not in {s["name"] for s in box["stations"]}:
                return 404, b'{"detail": "unknown station"}'
            self.states[found[1]] = "running" if found[2] == "start" else "stopped"
        elif path.endswith("/places"):
            return 200, json.dumps({"places": places(self.name, time.time())}).encode()
        elif path.startswith(MESSAGES_PATH):
            asked = {k: v[0] for k, v in urllib.parse.parse_qs(path.partition("?")[2]).items()}
            return 200, json.dumps(messages(self.name, asked, time.time())).encode()
        return 200, json.dumps(self.report(box)).encode()

    def report(self, box: dict) -> dict:
        from . import __version__

        now = time.time()
        stations = [{**s, "state": self.states.get(s["name"], s["state"])} for s in box["stations"]]
        running = {s["device"]: s["name"] for s in stations if s["state"] == "running"}
        rows = HEARD[self.name]
        turn = int(now // STEP)
        return {
            **box,
            "format": 1,
            "version": __version__,
            "time": now,
            "started": self.started,
            "unnamed": 0,
            "radios": [{**r, "active": running.get(r["name"], "")} for r in box["radios"]],
            "stations": stations,
            "plan": [
                {
                    "radio": radio,
                    "title": title,
                    "station": station,
                    "status": status,
                    "start": begin,
                    "end": begin + 60 * minutes,
                    "booked": False,
                }
                for radio, title, station, hours, minutes, status in PLANS.get(self.name, ())
                for begin in [round((self.started + 86400) // 3600 * 3600 + 3600 * hours)]
            ],
            "hour": sum(s["hour"] for s in stations),
            "decodes": [
                dict(
                    zip(
                        ("station", "kind", "ident", "label", "text"),
                        rows[(turn - i) % len(rows)],
                        strict=True,
                    ),
                    received=(turn - i) * STEP,
                )
                for i in range(8)
            ],
        }


def asker(remote: Remote) -> Any:
    """Made-up answers for a made-up box, real questions to a real one."""
    from .fleet import Asker

    return Demo(remote) if replace(remote, messages=False) in REMOTES else Asker(remote)
