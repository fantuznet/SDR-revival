"""Sky bingo: a plane-spotting bingo card filled in by your ADS-B receiver.

Every day a new 5 x 5 card of things to spot overhead: a heavy jet, a
helicopter, a glider, an aircraft above FL400, one heading exactly north,
one climbing at more than 3000 ft/min, a callsign that is a palindrome,
two aircraft at the same flight level, thirty at once, an emergency
squawk (rare: hope you never get it)... The ADS-B receiver (readsb with an
Airspy R2 or a HackRF at 1090 MHz, or the sdrbox adsb station) marks the
squares as the day goes on, with the callsign and time of the first
sighting. Five in a row is BINGO.

Receive only: ADS-B is a public broadcast meant to be read by anyone.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from ._common import haversine_m, rng

META = {
    "name": "sky-bingo",
    "title": "Sky bingo: a daily plane-spotting card filled in by ADS-B",
    "hardware": "Airspy R2 or HackRF at 1090 MHz with readsb (the sdrbox adsb station)",
    "input": "readsb aircraft.json snapshots (a JSONL file or a folder)",
    "inventiveness": 3,
    "usefulness": 2,
    "difficulty": 1,
    "summary": "A new bingo card every day; your receiver crosses off what flies over",
    "references": [
        (
            "readsb aircraft.json fields",
            "https://github.com/wiedehopf/readsb/blob/dev/README-json.md",
        ),
        (
            "ADS-B emitter categories (Wikipedia: ADS-B)",
            "https://en.wikipedia.org/wiki/Automatic_Dependent_Surveillance%E2%80%93Broadcast",
        ),
    ],
}


def _alt(a):
    v = a.get("alt_baro")
    return v if isinstance(v, int | float) else None


def _num(a, key):
    v = a.get(key)
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def _call(a) -> str:
    v = a.get("flight")
    return v.strip().upper() if isinstance(v, str) else ""


def _track_near(a, deg, tol=2.0):
    t = _num(a, "track")
    return t is not None and abs((t - deg + 180) % 360 - 180) <= tol


def _hex(a) -> str:
    v = a.get("hex")
    return v.lower().lstrip("~") if isinstance(v, str) else ""


def _hex_in(a, lo, hi):
    try:
        return lo <= int(_hex(a), 16) <= hi
    except ValueError:
        return False


# Square: (key, words on the card, test on one aircraft or None for a snapshot test)
SQUARES = [
    ("heavy", "a heavy jet", lambda a, c: a.get("category") == "A5"),
    ("heli", "a helicopter", lambda a, c: a.get("category") == "A7"),
    ("light", "a light aircraft", lambda a, c: a.get("category") == "A1"),
    ("small", "a small airliner or business jet", lambda a, c: a.get("category") == "A2"),
    ("glider", "a glider", lambda a, c: a.get("category") == "B1"),
    ("balloon", "a balloon or airship", lambda a, c: a.get("category") in ("B2", "B4")),
    ("drone", "a drone (UAV category)", lambda a, c: a.get("category") == "B6"),
    ("high", "above FL400", lambda a, c: (_alt(a) or 0) >= 40000),
    ("low", "airborne below 2000 ft", lambda a, c: _alt(a) is not None and 0 < _alt(a) <= 2000),
    ("ground", "an aircraft on the ground", lambda a, c: a.get("alt_baro") == "ground"),
    ("fast", "ground speed over 550 kt", lambda a, c: (_num(a, "gs") or 0) >= 550),
    (
        "slow",
        "airborne slower than 80 kt",
        lambda a, c: 0 < (_num(a, "gs") or 999) <= 80 and (_alt(a) or 0) > 500,
    ),
    ("north", "heading due north", lambda a, c: _track_near(a, 0)),
    ("west", "heading due west", lambda a, c: _track_near(a, 270)),
    ("climb", "climbing over 3000 ft/min", lambda a, c: (_num(a, "baro_rate") or 0) >= 3000),
    ("dive", "descending over 3000 ft/min", lambda a, c: (_num(a, "baro_rate") or 0) <= -3000),
    ("vfr", "squawk 7000 (VFR)", lambda a, c: a.get("squawk") == "7000"),
    (
        "emergency",
        "an emergency squawk 7600/7700",
        lambda a, c: a.get("squawk") in ("7600", "7700"),
    ),
    (
        "palindrome",
        "a palindrome callsign",
        lambda a, c: len(_call(a)) >= 3 and _call(a) == _call(a)[::-1],
    ),
    (
        "triple",
        "a callsign with a triple digit (777)",
        lambda a, c: any(d * 3 in _call(a) for d in "0123456789"),
    ),
    ("swiss", "a Swiss-registered aircraft (4B...)", lambda a, c: _hex_in(a, 0x4B0000, 0x4B7FFF)),
    (
        "french",
        "a French-registered aircraft (38-3B...)",
        lambda a, c: _hex_in(a, 0x380000, 0x3BFFFF),
    ),
    ("v0", "an old transponder (ADS-B version 0)", lambda a, c: a.get("version") == 0),
    ("mlat", "an aircraft found by multilateration", lambda a, c: bool(a.get("mlat"))),
    (
        "far",
        "farther than 250 km",
        lambda a, c: c.get("home") is not None and _dist_km(a, c["home"]) > 250,
    ),
    ("crowd", "30 aircraft at once", None),
    ("samelevel", "two aircraft at the same flight level", None),
]
BY_KEY = {k: (label, test) for k, label, test in SQUARES}


def _dist_km(a, home) -> float:
    lat, lon = _num(a, "lat"), _num(a, "lon")
    if lat is None or lon is None:
        return 0.0
    return haversine_m(home[0], home[1], lat, lon) / 1000


def snapshot_hits(aircraft: list[dict]) -> set[str]:
    hits = set()
    if len(aircraft) >= 30:
        hits.add("crowd")
    levels = [
        int(_alt(a)) for a in aircraft if (_alt(a) or 0) >= 10000 and int(_alt(a)) % 1000 == 0
    ]
    if len(levels) != len(set(levels)):
        hits.add("samelevel")
    return hits


def card(seed: int, home: bool = False) -> list[str]:
    """24 squares (row by row, the middle one is FREE) for a seed, e.g. 20261216."""
    keys = [k for k, _, _ in SQUARES if home or k != "far"]
    r = rng(seed)
    pick = [str(k) for k in r.choice(keys, 24, replace=False)]
    return [*pick[:12], "FREE", *pick[12:]]


def mark(snapshots: list[dict], squares: list[str], home=None) -> dict:
    ctx = {"home": home}
    first: dict[str, dict] = {}
    for snap in snapshots:
        ac = [a for a in snap.get("aircraft", []) if isinstance(a, dict)]
        when = snap.get("now")
        for key in snapshot_hits(ac):
            first.setdefault(key, {"t": when, "who": f"{len(ac)} aircraft"})
        for a in ac:
            for key in squares:
                if key in first or key == "FREE":
                    continue
                test = BY_KEY.get(key, (None, None))[1]
                if test and test(a, ctx):
                    first[key] = {"t": when, "who": _call(a) or _hex(a) or "?"}
    marked = [k == "FREE" or k in first for k in squares]
    grid = np.array(marked).reshape(5, 5)
    lines = int(grid.all(axis=1).sum() + grid.all(axis=0).sum())
    lines += int(np.diag(grid).all()) + int(np.diag(grid[:, ::-1]).all())
    rows = []
    for i in range(5):
        rows.append(
            [
                {"square": "FREE"}
                if squares[5 * i + j] == "FREE"
                else {
                    "square": BY_KEY[squares[5 * i + j]][0],
                    "key": squares[5 * i + j],
                    "seen": first.get(squares[5 * i + j]),
                }
                for j in range(5)
            ]
        )
    return {
        "card": rows,
        "marked": int(sum(marked)) - 1,
        "lines": lines,
        "bingo": lines > 0,
        "shout": "BINGO!" if lines else f"{25 - sum(marked)} to go",
        "snapshots": len(snapshots),
    }


def load(path: str) -> list[dict]:
    p = Path(path)
    files = sorted(p.glob("*.json")) if p.is_dir() else [p]
    snaps = []
    for f in files:
        text = f.read_text(errors="replace")
        lines = text.splitlines() if f.suffix != ".json" else [text]
        for line in lines:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                snap = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(snap, dict) and isinstance(snap.get("aircraft"), list):
                snaps.append(snap)
    return snaps


# -- simulation ----------------------------------------------------------------

BASE = {"hex": "a00001", "flight": "TST123", "alt_baro": 25300, "gs": 420.0, "track": 123.0,
        "baro_rate": 0, "squawk": "1000", "category": "A4", "version": 2, "mlat": [],
        "lat": 46.6, "lon": 7.1}  # fmt: skip

MAKE = {
    "heavy": {"category": "A5"}, "heli": {"category": "A7", "alt_baro": 2500, "gs": 100.0},
    "light": {"category": "A1"}, "small": {"category": "A2"}, "glider": {"category": "B1"},
    "balloon": {"category": "B2"}, "drone": {"category": "B6"}, "high": {"alt_baro": 41000},
    "low": {"alt_baro": 1200}, "ground": {"alt_baro": "ground", "gs": 12.0},
    "fast": {"gs": 580.0}, "slow": {"gs": 70.0, "alt_baro": 3000}, "north": {"track": 359.5},
    "west": {"track": 271.0}, "climb": {"baro_rate": 3500}, "dive": {"baro_rate": -3400},
    "vfr": {"squawk": "7000"}, "emergency": {"squawk": "7700"}, "palindrome": {"flight": "ABBA"},
    "triple": {"flight": "XYZ777"}, "swiss": {"hex": "4b1a2c"}, "french": {"hex": "3944f0"},
    "v0": {"version": 0}, "mlat": {"mlat": ["lat", "lon"]}, "far": {"lat": 49.0, "lon": 7.0},
}  # fmt: skip


def simulate(seed=1, home=(46.5, 7.0)):
    """A day of snapshots that satisfies a random subset of squares (and nothing else)."""
    r = rng(seed)
    sq = card(seed, home=True)
    keys = [k for k in sq if k != "FREE"]
    want = set(sq[10:15]) - {"FREE"}  # the middle row: guaranteed BINGO
    want |= {str(k) for k in r.choice(keys, 6, replace=False)}
    snaps = []
    t = 1_765_670_400
    for i, key in enumerate(sorted(want)):
        ac = [dict(BASE, hex=f"a{i:05x}", alt_baro=25300 + 10 * i)]
        if key in MAKE:
            ac.append({**BASE, "hex": f"a1{i:04x}", "alt_baro": 25350 + 10 * i, **MAKE[key]})
        elif key == "crowd":
            ac += [dict(BASE, hex=f"a2{j:04x}", alt_baro=20100 + 37 * j) for j in range(30)]
        elif key == "samelevel":
            ac += [dict(BASE, hex=f"a3{j:04x}", alt_baro=33000) for j in range(2)]
        snaps.append({"now": t + 60 * i, "aircraft": ac})
    return snaps, sq, want, home


def demo(seed: int = 1) -> dict:
    snaps, sq, want, home = simulate(seed)
    res = mark(snaps, sq, home)
    seen = {c["key"] for row in res["card"] for c in row if c.get("seen")}
    res["truth"] = sorted(want)
    res["ok"] = bool(seen == want and res["bingo"])
    return res


def run(path: str, opts: dict) -> dict:
    home = None
    if opts.get("home"):
        a, _, b = str(opts["home"]).replace(",", ":").partition(":")
        home = (float(a), float(b))
    seed = int(opts.get("card", 0)) or int(datetime.now(UTC).strftime("%Y%m%d"))
    snaps = load(path)
    if not snaps:
        raise ValueError(f"no aircraft.json snapshots in {path}")
    res = mark(snaps, card(seed, home is not None), home)
    res["card_seed"] = seed
    return res
