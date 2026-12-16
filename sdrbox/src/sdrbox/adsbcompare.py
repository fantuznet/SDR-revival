"""Compare ADS-B receivers that hear the same sky.

Each ADS-B station keeps writing its own aircraft.json (readsb/dump1090)
while the merged readsb feeds the map. Fed one snapshot of every station's
aircraft.json per tick, this works out, per receiver and over a sliding
window:

    msg_rate        Mode S messages per second (readsb's own counter)
    aircraft        aircraft heard in the last minute / with a position
    seen            different aircraft heard in the window
    only            of those, how many no other receiver heard (and the share)
    range           furthest position, and the furthest per bearing sector
                    (coverage: which way each antenna sees far)
    signal          median signal difference (dB) against the other receivers
                    on the aircraft both hear at the same moment: sensitivity
                    of radio + antenna + cable, with the aircraft as the source

plus the same for all receivers together ("merged"). Pure Python, no
hardware: the dashboard panel, `sdrbox adsb compare` and the tests use it.
"""

from __future__ import annotations

import math
import statistics
from collections import deque
from dataclasses import dataclass, field

EARTH_KM = 6371.0
SECTORS = 24  # 15 degrees each
RATE_SPAN = 60.0  # seconds of message counts behind msg_rate
HEARD = 60.0  # an aircraft counts as heard when its last message is this recent
FRESH = 5.0  # signals compared only for messages this recent in both receivers
POS_FRESH = 30.0  # positions older than this are not counted for range
MAX_KM = 600.0  # beyond radio horizon of any airliner: a bad position, ignored


def distance_bearing(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    """Great-circle distance (km) and initial bearing (degrees) from a to b."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    dist = 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(h)))
    y = math.sin(dlon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return dist, (math.degrees(math.atan2(y, x)) + 360) % 360


class WindowMax:
    """Largest value seen in the last `window` seconds (monotonic deque)."""

    def __init__(self) -> None:
        self._q: deque[tuple[float, float]] = deque()

    def add(self, t: float, v: float) -> None:
        while self._q and self._q[-1][1] <= v:
            self._q.pop()
        self._q.append((t, v))

    def get(self, since: float) -> float:
        while self._q and self._q[0][0] < since:
            self._q.popleft()
        return self._q[0][1] if self._q else 0.0


@dataclass
class Source:
    name: str
    counts: deque = field(default_factory=deque)  # (t, total messages)
    heard: dict[str, float] = field(default_factory=dict)  # hex -> last heard
    sectors: list[WindowMax] = field(default_factory=lambda: [WindowMax() for _ in range(SECTORS)])
    furthest: WindowMax = field(default_factory=WindowMax)
    signal: deque = field(default_factory=deque)  # (t, dB against the others)
    now_aircraft: int = 0
    now_positions: int = 0
    rssi: dict[str, float] = field(default_factory=dict)  # this tick, fresh only
    updated: float = 0.0


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


class Comparison:
    def __init__(
        self,
        location: tuple[float, float] | None = None,
        window: float = 900.0,
    ):
        self.location = location
        self.window = float(window)
        self.sources: dict[str, Source] = {}
        self.started = 0.0
        self.merged_sectors = [WindowMax() for _ in range(SECTORS)]

    def reset(self, now: float) -> None:
        """Forget everything (e.g. after swapping an antenna)."""
        self.sources.clear()
        self.merged_sectors = [WindowMax() for _ in range(SECTORS)]
        self.started = now

    # -- input -------------------------------------------------------------
    def update(self, docs: dict[str, dict | None], now: float) -> None:
        """One tick: the newest aircraft.json of each receiver (None = no
        file yet). Receivers left out of `docs` are dropped."""
        if not self.started:
            self.started = now
        for gone in [n for n in self.sources if n not in docs]:
            del self.sources[gone]
        for name, doc in docs.items():
            src = self.sources.setdefault(name, Source(name))
            src.rssi = {}
            if isinstance(doc, dict):
                self._feed(src, doc, now)
        self._compare_signals(now)

    def _feed(self, src: Source, doc: dict, now: float) -> None:
        base = _num(doc.get("now")) or now
        src.updated = base
        total = _num(doc.get("messages"))
        if total is not None:
            if src.counts and total < src.counts[-1][1]:
                src.counts.clear()  # the decoder restarted
            if not src.counts or base > src.counts[-1][0]:
                src.counts.append((base, total))
            while src.counts and src.counts[0][0] < base - RATE_SPAN:
                src.counts.popleft()
        aircraft = positions = 0
        for ac in doc.get("aircraft") or []:
            if not isinstance(ac, dict) or not ac.get("hex"):
                continue
            seen = _num(ac.get("seen"))
            seen = 0.0 if seen is None else seen
            if seen > HEARD:
                continue
            hexid = str(ac["hex"]).lower().lstrip("~")
            aircraft += 1
            src.heard[hexid] = max(src.heard.get(hexid, 0.0), now - seen)
            rssi = _num(ac.get("rssi"))
            if rssi is not None and seen <= FRESH and rssi > -49.5:
                src.rssi[hexid] = rssi
            lat, lon = _num(ac.get("lat")), _num(ac.get("lon"))
            seen_pos = _num(ac.get("seen_pos"))
            if lat is None or lon is None or (seen_pos is not None and seen_pos > POS_FRESH):
                continue
            positions += 1
            if self.location is None:
                continue
            dist, brg = distance_bearing(self.location, (lat, lon))
            if dist > MAX_KM:
                continue
            k = int(brg // (360 / SECTORS)) % SECTORS
            src.sectors[k].add(now, dist)
            src.furthest.add(now, dist)
            self.merged_sectors[k].add(now, dist)
        src.now_aircraft, src.now_positions = aircraft, positions

    def _compare_signals(self, now: float) -> None:
        """For each aircraft two or more receivers hear right now: how much
        stronger each one hears it than the average of the others."""
        live = [s for s in self.sources.values() if s.rssi]
        if len(live) < 2:
            return
        common: dict[str, list[Source]] = {}
        for s in live:
            for h in s.rssi:
                common.setdefault(h, []).append(s)
        for h, group in common.items():
            if len(group) < 2:
                continue
            for s in group:
                others = [o.rssi[h] for o in group if o is not s]
                s.signal.append((now, s.rssi[h] - sum(others) / len(others)))
        for s in live:
            while s.signal and s.signal[0][0] < now - self.window:
                s.signal.popleft()

    # -- output ------------------------------------------------------------
    def report(self, now: float) -> dict:
        since = now - self.window
        heard = {}
        for s in self.sources.values():
            for h in [h for h, t in s.heard.items() if t < since]:
                del s.heard[h]
            heard[s.name] = set(s.heard)
        union = set().union(*heard.values()) if heard else set()
        rows = []
        for s in self.sources.values():
            others = set().union(*(v for k, v in heard.items() if k != s.name))
            only = heard[s.name] - others
            rate = None
            if len(s.counts) >= 2 and s.counts[-1][0] > s.counts[0][0]:
                rate = (s.counts[-1][1] - s.counts[0][1]) / (s.counts[-1][0] - s.counts[0][0])
            sig = [d for _, d in s.signal]
            rows.append(
                {
                    "name": s.name,
                    "msg_rate": None if rate is None else round(rate, 1),
                    "aircraft": s.now_aircraft,
                    "positions": s.now_positions,
                    "seen": len(heard[s.name]),
                    "only": len(only),
                    "only_share": round(len(only) / len(heard[s.name]), 3) if heard[s.name] else 0,
                    "share_of_all": round(len(heard[s.name]) / len(union), 3) if union else 0,
                    "max_km": round(s.furthest.get(since), 1),
                    "sectors_km": [round(w.get(since), 1) for w in s.sectors],
                    "signal_db": round(statistics.median(sig), 1) if sig else None,
                    "signal_n": len(sig),
                    "updated": s.updated,
                }
            )
        merged_sectors = [round(w.get(since), 1) for w in self.merged_sectors]
        rates = [r["msg_rate"] for r in rows if r["msg_rate"] is not None]
        merged = {
            "name": "merged",
            "msg_rate": round(sum(rates), 1) if rates else None,
            "aircraft": len(
                set().union(
                    *(
                        {h for h, t in s.heard.items() if t >= now - HEARD}
                        for s in self.sources.values()
                    )
                )
            )
            if self.sources
            else 0,
            "seen": len(union),
            "max_km": max(merged_sectors) if merged_sectors else 0.0,
            "sectors_km": merged_sectors,
            "best_single": max((r["seen"] for r in rows), default=0),
        }
        return {
            "window_s": self.window,
            "since": max(self.started, since),
            "sector_deg": 360 // SECTORS,
            "has_location": self.location is not None,
            "receivers": rows,
            "merged": merged,
        }


def format_table(rep: dict) -> str:
    """The report as a plain text table (for `sdrbox adsb compare`)."""
    head = ["receiver", "msg/s", "now", "pos", "seen", "only", "only%", "max km", "signal dB"]
    lines = []
    for r in rep["receivers"]:
        lines.append(
            [
                r["name"],
                "-" if r["msg_rate"] is None else f"{r['msg_rate']:.0f}",
                str(r["aircraft"]),
                str(r["positions"]),
                str(r["seen"]),
                str(r["only"]),
                f"{r['only_share'] * 100:.0f}",
                f"{r['max_km']:.0f}" if rep["has_location"] else "-",
                "-" if r["signal_db"] is None else f"{r['signal_db']:+.1f} (n={r['signal_n']})",
            ]
        )
    m = rep["merged"]
    lines.append(
        [
            "merged",
            "-" if m["msg_rate"] is None else f"{m['msg_rate']:.0f}",
            str(m["aircraft"]),
            "",
            str(m["seen"]),
            "",
            "",
            f"{m['max_km']:.0f}" if rep["has_location"] else "-",
            "",
        ]
    )
    widths = [max(len(x[i]) for x in [head, *lines]) for i in range(len(head))]
    out = [
        "  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip()
        for row in [head, *lines]
    ]
    return "\n".join(out) + "\n"
