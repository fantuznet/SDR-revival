"""One sender over the whole message log: when it came, how long it stayed, how strong.

The Tracks panel follows everything that was heard lately, seven days at most. This is the
other question: every time one aircraft, ship, callsign or sensor was heard, as far back as
the log goes (30 days unless `store: retention_days` says otherwise).

A *visit* is a time in which it was heard again and again, with no pause of more than half
an hour. Beside the visits there are the messages per hour, the levels of each station over
time, and the hours in which anything of that kind was heard at all: only in those does
"not heard" say something about the sender.

    GET /api/tracks/find?q=SWR123                     who in the log is called that
    GET /api/tracks/history?kind=adsb&ident=4b1805    all of its visits

Recordings that were played again do not count. Tyre sensors are other people's cars: they
are not looked up here, because their visits would say when somebody comes and goes.
DMR, TETRA and TETRAPOL networks have a history of their own (nethistory.py).
"""

from __future__ import annotations

import json
import math
import time
from typing import Any

from . import positions
from .tracks import is_tpms, level_of

PAUSE_S = 1800.0  # a longer silence ends a visit; the live feed says "back after" then
MOST_ROWS = 100_000  # the newest messages of one sender that are read
MOST_VISITS = 300  # in an answer, the newest
MOST_DAYS = 92  # of hours in an answer
POINTS = 400  # of levels per station
FOUND = 50  # senders in an answer
HOUR = 3600


def find(store: Any, q: str, kind: str | None = None) -> dict:
    """The senders with this name, call or number, the one heard last first."""
    q = (q or "").strip()[:80]
    if len(q) < 2:
        return {"senders": [], "why": "type at least two letters or digits"}
    names = store.named(q, kind, FOUND * 2)
    out, cars = [], 0
    for k, ident in names:
        found = store.sender(k, ident)
        if found is None:
            continue
        if is_tpms(k, found["label"], _data(found.pop("data"))):
            cars += 1
            continue
        out.append({"kind": k, "ident": ident, **found})
    out.sort(key=lambda s: -s["last"])
    return {"senders": out[:FOUND], "more": len(out) > FOUND, "tyres": cars}


def _data(raw: Any) -> dict:
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def history(
    store: Any,
    kind: str,
    ident: str,
    here: tuple[float, float] | None = None,
    now: float | None = None,
) -> dict | None:
    """Everything the log has of one sender; None when it has nothing."""
    now = time.time() if now is None else now
    heard: list[tuple] = []  # (time, station, level, unit, km)
    label = None
    count = 0
    for ts, station, name, raw in store.of_sender(kind, ident, MOST_ROWS):
        data = _data(raw)
        count += 1
        if is_tpms(kind, name, data):
            return {"kind": kind, "ident": ident, "tyre": True}
        label = label or name  # the newest comes first
        level = level_of(data) or {}
        pos = positions.position_of(kind, data) if here else None
        km = None
        if pos and positions.position_ident(pos, ident) == ident:
            km = positions.distance_km(here, (pos["lat"], pos["lon"]))
        heard.append((ts, station, level.get("value"), level.get("unit"), km))
    if not heard:
        return None
    heard.sort(key=lambda h: h[0])
    first, last = heard[0][0], heard[-1][0]
    visits = _visits(heard)
    since = max(first, now - MOST_DAYS * 86400)
    hours: dict[int, int] = {}
    for h in heard:
        if h[0] >= since:
            hours[int(h[0] // HOUR)] = hours.get(int(h[0] // HOUR), 0) + 1
    # From the start of the log on: a sender that is new was not heard before, either.
    begin = max(store.beginning() or first, now - MOST_DAYS * 86400)
    return {
        "kind": kind,
        "ident": ident,
        "label": (label or "")[:80] or None,
        "count": count,
        "capped": count >= MOST_ROWS,
        "first": first,
        "last": last,
        "since": begin,
        "until": now,
        "visits": visits[::-1][:MOST_VISITS],
        "visits_total": len(visits),
        "hours": sorted(hours.items()),
        "listened": store.hours_of(kind, begin),
        "levels": _levels(heard),
        "pause_s": PAUSE_S,
    }


def _visits(heard: list[tuple]) -> list[dict]:
    """The times it was there, oldest first."""
    out: list[dict] = []
    for ts, station, level, unit, km in heard:
        v = out[-1] if out else None
        if v is None or ts - v["end"] > PAUSE_S:
            v = {"start": ts, "end": ts, "count": 0, "stations": {}}
            out.append(v)
        v["end"] = ts
        v["count"] += 1
        s = v["stations"].setdefault(station, {"count": 0})
        s["count"] += 1
        if level is not None and level > s.get("best", -math.inf):
            # A station whose decoder changed has levels on two scales: the newer one counts.
            s["best"], s["unit"] = level, unit
        elif level is not None and unit != s.get("unit"):
            s["best"], s["unit"] = level, unit
        if km is not None:
            near, far = v.get("km", (km, km))
            v["km"] = (min(near, km), max(far, km))
    for v in out:
        if "km" in v:
            v["km"] = [round(x, 1) for x in v["km"]]
    return out


def _levels(heard: list[tuple]) -> dict[str, dict]:
    """Per station: its scale, and [time, mean, strongest] of each stretch of time."""
    step = max(float(HOUR), (heard[-1][0] - heard[0][0]) / POINTS)
    units: dict[str, str] = {}
    for _ts, station, level, unit, _km in heard:
        if level is not None:
            units[station] = unit  # the scale it has now
    sums: dict[str, dict[int, list]] = {}
    for ts, station, level, unit, _km in heard:
        if level is None or units[station] != unit:
            continue
        s = sums.setdefault(station, {}).setdefault(int(ts // step), [0, 0.0, -math.inf])
        s[0] += 1
        s[1] += level
        s[2] = max(s[2], level)
    return {
        station: {
            "unit": units[station],
            "points": [
                [round((i + 0.5) * step), round(total / n, 1), best]
                for i, (n, total, best) in sorted(slots.items())
            ],
        }
        for station, slots in sums.items()
    }
