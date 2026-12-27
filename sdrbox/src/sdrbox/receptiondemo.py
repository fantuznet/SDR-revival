"""Two weeks of made-up receptions for `sdrbox --simulate demo` (reception.py)."""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from . import coverage
from .reach3d import FREQS, LEVELS, LOSS, Place, classify, elevation, ground_key, merge, slant_km
from .reachmiss import AFTER

if TYPE_CHECKING:
    from .reception import History


class Demo:
    """Two weeks of made-up receptions in the made-up landscape: the antenna
    first behind a chimney, then moved, with a metal roof still in the way."""

    MOVED_DAYS_AGO = 6.0
    DAYS = 14.0
    AT_1KM = 12.0  # dB: 330 km in free space at the decoder's limit below
    LIMIT_DB = -38.0
    LABELS = ("Behind the chimney", "Moved to the ridge of the roof")

    def __init__(self, home: tuple[float, float], place: Place, devices: tuple[str, str], now: float,
                 heights: Callable[[list[tuple[float, float]]], dict], seed: int = 5):  # fmt: skip
        self.home, self.place, self.devices, self.now = home, place, devices, now
        self.heights = heights
        self.rng = random.Random(seed)
        # Every minute of every aircraft: (setup, aircraft, time, reception, heard)
        self.minutes: dict[tuple[int, str], list[tuple[float, dict, bool]]] = {}
        # (serial number, start, direction, drift) of each balloon, for reachballoon.py
        self.balloons: list[tuple[str, float, float, float]] = []

    @staticmethod
    def pattern(setup: int, az: float, deg: float) -> float:
        """The made-up antenna's gain (dB): a collinear with something beside it."""
        gain = 1.2 * math.cos(math.radians(2 * az - 40)) - 11 * max(0.0, deg / 90) ** 0.8
        wall, half, low, loss = ((318, 36, 26, 16.0), (205, 24, 7, 13.0))[setup]
        off = abs(coverage.angle_diff(az, wall))
        if off < half and deg < low:
            gain -= loss * min(1.0, (half - off) / 8)
        return gain

    def _aircraft(self, setup: int, start: float, end: float) -> Iterable[tuple]:
        rng = self.rng
        t = start
        k = 0
        while t < end:
            t += rng.expovariate(1 / 600.0)
            k += 1
            track = rng.choice((35, 62, 118, 215, 242, 298, 305, 340)) + rng.uniform(-9, 9)
            side = rng.uniform(-260, 260)
            alt = rng.choice((3200, 5200, 8800, 10100, 10700, 11300, 11900)) * rng.uniform(
                0.97, 1.03
            )
            ident = f"demo{k:05x}"
            along = -330.0
            while along < 330:
                along += 16.0 + rng.uniform(-2, 2)  # one stored position a minute
                km = math.hypot(side, along)
                az = (track + math.degrees(math.atan2(side, along))) % 360
                yield t + (along + 330) * 4.2, ident, az, km, alt

    def aircraft(self, setup: int, device: str, az: float, km: float, alt: float,
                 rng: random.Random) -> dict | None:  # fmt: skip
        """One reception of an aircraft, or None when it is too weak."""
        base = self.place.ground_m
        sight, agl = self.place.sight(device)
        deg = elevation(km, alt - base - agl)
        path, lost = classify(sight, az, km, deg, FREQS["adsb"])
        if path == "beyond" and 50 < az < 175 and km > 60 and rng.random() < 0.5:
            lost = rng.uniform(9, 15)  # bounced off a mountain on the other side
        level = self.AT_1KM - 20 * math.log10(slant_km(km, alt - base)) - lost
        level += self.pattern(setup, az, deg) + rng.gauss(0, 1.6)
        if level < self.LIMIT_DB:
            return None
        lat, lon = coverage.destination(*self.home, az, km)
        return {"lat": lat, "lon": lon, "alt_m": alt, "level": min(level, -1.5), "freq": None}

    def receptions(self) -> Iterable[tuple[int, str, str, str, float, dict, float | None]]:
        """(setup, kind, device, ident, time, reception, ground)."""
        moved = self.now - self.MOVED_DAYS_AGO * 86400
        first = self.now - self.DAYS * 86400
        rng = self.rng
        device, second = self.devices
        for setup, start, end in ((0, first, moved), (1, moved, self.now)):
            for ts, ident, az, km, alt in self._aircraft(setup, start, end):
                if ts >= end or km < 2:
                    continue
                heard = self.aircraft(setup, device, az, km, alt, rng)
                lat, lon = coverage.destination(*self.home, az, km)
                there = {"lat": lat, "lon": lon, "alt_m": alt, "level": None, "freq": None}
                self.minutes.setdefault((setup, ident), []).append((ts, there, bool(heard)))
                if heard:
                    yield setup, "adsb", device, ident, ts, heard, None
        # APRS stations on the ground: some in sight, some behind the hills.
        spots = []
        for k in range(46):
            km = 4 + 78 * rng.random() ** 1.3
            spots.append(
                (f"HB9D{k:02d}", *coverage.destination(*self.home, rng.uniform(0, 360), km))
            )
        grounds = self.heights([(la, lo) for _, la, lo in spots])
        for ident, la, lo in spots:
            ground = grounds.get(ground_key("aprs", la, lo))
            r = {"lat": la, "lon": lo, "alt_m": None, "level": None, "freq": None}
            got = self.place.cell(r, "aprs", second, ident, 0.0, ground)
            if got is None or got[1][LOSS] > 30 + 6 * rng.random():
                continue
            for _ in range(rng.randint(4, 30)):
                ts = rng.uniform(first, self.now)
                yield int(ts >= moved), "aprs", second, ident, ts, r, ground
        # Radiosondes: a slow climb to 30 km, high above the horizon.
        for day in range(int(self.DAYS)):
            for hour in (0, 12):
                t0 = first + day * 86400 + hour * 3600
                az, km, drift = 231 + rng.uniform(-3, 3), 38.0, rng.uniform(0.2, 1.1)
                self.balloons.append((f"RS{day:02d}{hour:02d}", t0, az, drift))
                for minute in range(0, 95, 3):
                    alt = 600 + minute * 310
                    az2 = az - drift * minute * 0.8
                    lat, lon = coverage.destination(
                        *self.home, az2 % 360, abs(km - drift * minute * 0.5) + 3
                    )
                    r = {"lat": lat, "lon": lon, "alt_m": alt, "level": None, "freq": None}
                    got = self.place.cell(r, "other", second, "sonde", 0.0, None)
                    if got is None or got[1][LOSS] > 25:
                        continue
                    ts = t0 + minute * 60
                    yield int(ts >= moved), "other", second, f"RS{day:02d}{hour:02d}", ts, r, None

    def watched(self) -> Iterable[tuple[int, str, float, dict, bool]]:
        """The minutes a real box would know of: between two receptions of an
        aircraft, and the few before the first and after the last one."""
        for (setup, ident), minutes in self.minutes.items():
            heard = [i for i, m in enumerate(minutes) if m[2]]
            if heard:
                for ts, r, was in minutes[max(0, heard[0] - AFTER) : heard[-1] + AFTER + 1]:
                    yield setup, ident, ts, r, was

    def fill(self, history: History) -> list[int]:
        """Both antenna setups; returns their numbers."""
        history.clear()
        ids = [
            history.add_setup(self.now - self.DAYS * 86400, self.LABELS[0], self.home),
            history.add_setup(self.now - self.MOVED_DAYS_AGO * 86400, self.LABELS[1], self.home),
        ]
        batch: dict[int, dict[tuple, list]] = {i: {} for i in ids}
        for setup, kind, device, ident, ts, r, ground in self.receptions():
            got = self.place.cell(r, kind, device, ident, ts, ground)
            if got:
                merge(batch[ids[setup]], (int(ts // 86400), *got[0]), got[1])
        history.add(batch, {"last_ts": self.now})
        batch = {i: {} for i in ids}
        for setup, ident, ts, r, heard in self.watched():
            got = self.place.cell(r, "adsb", self.devices[0], ident, ts, None)
            if got:
                got[1][LEVELS] = int(heard)
                merge(batch[ids[setup]], (int(ts // 86400), *got[0]), got[1])
        history.add(batch, table="watched")
        return ids


# (heading, passes that far to the side in km, metres up, km/h, minutes ahead,
# km flown before it starts again)
FLIGHTS = (
    ("SWR14K", 62, -48, 11300, 850, 0, 660), ("DLH9CX", 242, 95, 10700, 830, 21, 660),
    ("EZY38QT", 118, 30, 9400, 800, 9, 660), ("AFR61VB", 298, -120, 11900, 870, 33, 660),
    ("KLM84R", 35, 160, 10400, 840, 14, 660), ("BAW7ME", 340, -70, 11600, 860, 27, 660),
    ("RYR3TD", 215, 18, 8200, 760, 38, 660), ("SWR92B", 305, 62, 5600, 610, 5, 660),
    ("AUA45P", 92, -14, 10100, 820, 17, 660), ("HBZKL", 160, 9, 3100, 230, 24, 120),
    ("TAP88F", 238, -180, 11000, 850, 42, 660), ("HBXAB", 20, -6, 1900, 220, 11, 120),
    ("SAS66N", 200, -135, 10900, 840, 29, 660),
    # Behind the ridge all the time: heard off the mountain on the other side.
    ("IBE31C", 8, 96, 8900, 780, 3, 170),
)  # fmt: skip


def live_rows(home: tuple[float, float], place: Place, device: str, now: float,
              trail: float) -> list[tuple]:  # fmt: skip
    """Aircraft that fly over the demo now: (time, radio, kind, ident, label,
    reception), one position every 20 s. The same at the same time for all."""
    demo = Demo(home, place, (device, device), now, lambda points: {})
    out = []
    first = math.floor((now - trail) / 20) * 20.0
    for k, (label, track, side, alt, speed, ahead, span) in enumerate(FLIGHTS):
        ident = f"4b1f{k:02x}"
        t = first
        while t <= now + 20:
            at = min(t, now)
            along = ((at / 60 + ahead) * speed / 60) % span - span / 2
            started = math.floor((at / 60 + ahead) * speed / 60 / span)
            if started == math.floor((now / 60 + ahead) * speed / 60 / span):
                km = max(2.0, math.hypot(side, along))
                az = (track + math.degrees(math.atan2(side, along))) % 360
                got = demo.aircraft(1, device, az, km, alt, random.Random(f"{ident}{t}"))
                if got:
                    out.append((at, device, "adsb", ident, label, got))
            t += 20.0
    return out
