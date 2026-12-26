"""A level meter for turning and moving the antenna, from senders that never change.

Aircraft come and go, so a better place for the antenna shows only after an hour of them. An
airport's ground station sends the same message every second, day and night, and so do
vehicles and aircraft that stand still. How strong those arrive changes with the antenna
alone. A real ground station scattered by 0.4 dB over an hour, and moving the antenna gave
12 dB.

The count of messages says little: it stays at one a second until the signal is nearly gone.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field

LOOK_S = 1.0  # between two looks at the files
KEEP_S = 180.0
NEEDS_S = 20.0  # to tell that a sender is steady
SHORT_S = 6.0  # what the needle shows
ZERO_S = 20.0  # what "set to zero" averages
FEW_A_MINUTE = 20  # messages; an aircraft at a gate sends more
SILENT_S = 10.0
STILL_M = 150.0
GROUND = ("adsb_icao_nt", "adsb_other")  # senders without a transponder, as readsb calls them
MOST = 400  # senders


@dataclass
class Sender:
    looks: deque = field(default_factory=deque)  # time, messages so far, level
    heard: float = 0.0
    place: tuple[float, float] | None = None
    moves: bool = False
    ground: bool = False
    zero: float | None = None

    def level(self, now: float, seconds: float) -> float | None:
        """The mean over the last seconds, None if nothing came."""
        got = [x for t, _, x in self.looks if now - t <= seconds]
        return sum(got) / len(got) if got else None

    def a_minute(self, now: float) -> float:
        recent = [(t, n) for t, n, _ in self.looks if now - t <= 60]
        if len(recent) < 2 or recent[-1][0] <= recent[0][0]:
            return 0.0
        return 60 * (recent[-1][1] - recent[0][1]) / (now - recent[0][0])


def _number(value) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return float(value) if ok else None


def _metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    return 111_200 * math.hypot(b[0] - a[0], (b[1] - a[1]) * math.cos(math.radians(a[0])))


class Meter:
    """Feed it aircraft.json files, every second or two while somebody looks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._senders: dict[tuple[str, str], Sender] = {}
        self._last = -math.inf
        self.zeroed: float | None = None

    def due(self, now: float) -> bool:
        return now - self._last >= LOOK_S

    def add(self, docs: Iterable[tuple[str, dict | None]], now: float) -> None:
        """The aircraft.json of each receiver, by its name."""
        with self._lock:
            self._last = now
            for name, doc in docs:
                rows = doc.get("aircraft") if isinstance(doc, dict) else None
                for row in rows if isinstance(rows, list) else ():
                    if isinstance(row, dict) and isinstance(row.get("hex"), str):
                        self._row((name, row["hex"]), row, now)
            for key, s in list(self._senders.items()):
                while s.looks and now - s.looks[0][0] > KEEP_S:
                    s.looks.popleft()
                if not s.looks and s.zero is None:
                    del self._senders[key]
            while len(self._senders) > MOST:
                del self._senders[next(iter(self._senders))]

    def _row(self, key: tuple[str, str], row: dict, now: float) -> None:
        count, level, age = (_number(row.get(k)) for k in ("messages", "rssi", "seen"))
        if None in (count, level, age):
            return
        s = self._senders.setdefault(key, Sender())
        lat, lon = _number(row.get("lat")), _number(row.get("lon"))
        if None not in (lat, lon):
            s.place = s.place or (lat, lon)
            s.moves = s.moves or _metres(s.place, (lat, lon)) > STILL_M
        # Whoever says an altitude flies. An aircraft may say nothing at all, so only what
        # is known to be on the ground counts.
        s.moves = s.moves or _number(row.get("alt_baro")) is not None
        s.ground = row.get("alt_baro") == "ground" or row.get("type") in GROUND
        if s.looks and count < s.looks[-1][1]:  # the receiver began anew
            s.looks.clear()
        if not s.looks or count > s.looks[-1][1]:
            s.heard = now - age
            s.looks.append((now, count, level))

    def _steady(self, s: Sender, now: float) -> bool:
        if s.moves or not s.ground:
            return False
        if s.zero is not None:  # it was, when the zero was set: silent now says something
            return True
        long = bool(s.looks) and now - s.looks[0][0] >= NEEDS_S and now - s.heard < SILENT_S
        return long and s.a_minute(now) >= FEW_A_MINUTE

    def set_zero(self, now: float) -> bool:
        """From now on `read` says how much better or worse than this moment."""
        with self._lock:
            steady = [s for s in self._senders.values() if self._steady(s, now)]
            levels = [(s, s.level(now, ZERO_S)) for s in steady]
            levels = [(s, level) for s, level in levels if level is not None]
            if not levels:
                return False
            for s in self._senders.values():
                s.zero = None
            for s, level in levels:
                s.zero = level
            self.zeroed = now
            return True

    def read(self, now: float) -> dict:
        """What to show. `change` in dB is the mean of the senders heard now and at zero."""
        with self._lock:
            senders, changes = [], []
            for (receiver, address), s in self._senders.items():
                if not self._steady(s, now):
                    continue
                level = s.level(now, SHORT_S) if now - s.heard < SILENT_S else None
                change = level - s.zero if level is not None and s.zero is not None else None
                if change is not None:
                    changes.append(change)
                senders.append(
                    {
                        "hex": address,
                        "receiver": receiver,
                        "level": None if level is None else round(level, 1),
                        "change": None if change is None else round(change, 1),
                        "a_minute": round(s.a_minute(now)),
                        "silent_s": round(max(0.0, now - s.heard)),
                    }
                )
        senders.sort(key=lambda r: (r["level"] is None, -(r["level"] or 0)))
        return {
            "senders": senders,
            "change": round(sum(changes) / len(changes), 1) if changes else None,
            "zeroed": self.zeroed,
            "needs_s": NEEDS_S,
        }


def demo_doc(now: float) -> dict:
    """A made-up ground station for a simulated box, whose antenna somebody turns slowly."""
    level = -24 + 4 * math.sin(now / 25) + 0.4 * math.sin(now * 7)
    row = {"hex": "4b3fff", "type": GROUND[0], "messages": int(now), "seen": now % 1}
    return {"now": now, "aircraft": [{**row, "rssi": round(level, 1)}]}


def watch(meter: Meter, docs, seconds: float, tell) -> bool:
    """A line every two seconds. Zero is the first moment with a steady sender."""
    end, found = time.time() + seconds, False
    while (now := time.time()) < end:
        meter.add(docs(), now)
        found = found or meter.set_zero(now)
        tell(sentence(meter.read(now)))
        time.sleep(2.0)
    return found


def sentence(reading: dict) -> str:
    """One line for the terminal."""
    senders = reading["senders"]
    if not senders:
        return "no steady sender heard yet"
    heard = [s for s in senders if s["level"] is not None]
    if not heard:
        return f"nothing heard for {min(s['silent_s'] for s in senders)} s: worse than before"
    best = heard[0]
    change = "" if reading["change"] is None else f"{reading['change']:+5.1f} dB   "
    more = "" if len(heard) == 1 else f", {len(heard)} senders"
    return f"{change}{best['level']:.1f} dBFS, {best['a_minute']} messages a minute{more}"
