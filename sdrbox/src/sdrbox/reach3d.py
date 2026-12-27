"""The geometry and the sums behind the 3D reception map (reception.py).

A reception is seen from the antenna at an azimuth, an elevation and a
distance. Here it is classified against the terrain (direct, over an edge,
beyond), counted in a cell, and the cells are turned into what the dashboard
draws: reach per direction against what the terrain allows and against an
antenna that hears evenly, the level over the sky, and what to do about the
weak directions.

Pure Python without numpy, and no I/O: sdrbox's own interpreter runs it.
"""

from __future__ import annotations

import bisect
import math
import statistics
import zlib
from collections.abc import Callable, Iterable
from typing import Any

from . import coverage
from .positions import FT_TO_M, heard_direct, position_of

STORED = ("adsb", "ais", "aprs", "ism", "acars", "other")  # kinds of the message store
KINDS = ("adsb", "ground", *STORED[1:])  # aircraft on the ground say little about the sky
LABELS = {
    "adsb": "Aircraft (ADS-B 1090 MHz)",
    "ground": "On the ground at airports (1090 MHz)",
    "ais": "Ships (AIS 162 MHz)",
    "aprs": "APRS (2 m)",
    "ism": "Sensors with a position (ISM)",
    "acars": "ACARS position reports",
    "other": "Radiosondes and other",
}
# Used for the Fresnel zone when neither the decode nor its station says.
FREQS = {
    "adsb": 1090e6,
    "ground": 1090e6,
    "ais": 162e6,
    "aprs": 144.8e6,
    "ism": 433.92e6,
    "acars": 131.7e6,
    "other": 403e6,
}
GROUND_KINDS = ("ground", "ais", "aprs", "ism")  # on the ground unless they say they fly
LEVEL_KINDS = {"adsb": "rssi", "ais": "signalpower"}  # a real level in dB
PATHS = ("direct", "edge", "beyond", "unknown")

KR_KM = coverage.KR_M / 1000
C = 299_792_458.0
AZ_STEP = 5
N_AZ = 360 // AZ_STEP
RANGE_MIN_KM = 0.5
RANGE_RATIO = 1.15  # each distance ring is 15 % further out
EL_EDGES = (-1.0, -0.5, -0.25, 0.0, 0.25, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 10.0, 15.0,
            20.0, 30.0, 45.0, 60.0)  # fmt: skip
DOME_EDGES = (-90.0, 0.5, 1.0, 2.0, 4.0, 8.0, 15.0, 30.0, 60.0, 90.0)
FRESNEL_CLEAR_V = -0.6 * math.sqrt(2)  # v of an edge 60 % of a Fresnel radius below the ray
EDGE_DB = 20.0  # more loss than this over one edge: bending alone hardly does it
LOW_DEG = 6.0  # what stands next to an antenna hides this much above the skyline first
STRONG_DB = 10.0  # this much stronger than bending allows: it came another way
AIRBORNE_M = 100.0  # above ground: not standing on it
GROUND_AGL = 2.0
SHIP_AGL = coverage.SHIP_M
WHO_BITS = 63

MAX_POINTS = 6000
MAX_SKY = 1200


# ---------------------------------------------------------------- geometry


def elevation(km: float, rise_m: float) -> float:
    """Elevation angle (degrees) of something rise_m above the antenna at
    `km`, over the 4/3 earth."""
    return math.degrees(math.atan2(rise_m / 1000 - km * km / (2 * KR_KM), max(km, 1e-3)))


def slant_km(km: float, rise_m: float) -> float:
    return math.hypot(km, rise_m / 1000)


def range_bin(km: float) -> int:
    if km < RANGE_MIN_KM:
        return 0
    return 1 + int(math.log(km / RANGE_MIN_KM) / math.log(RANGE_RATIO))


def el_bin(deg: float) -> int:
    return bisect.bisect_right(EL_EDGES, deg)


def knife_edge_db(v: float) -> float:
    """ITU-R P.526 eq. 31, the loss over one edge."""
    if v <= -0.78:
        return 0.0
    return 6.9 + 20 * math.log10(math.sqrt((v - 0.1) ** 2 + 1) + v - 0.1)


class Sight:
    """Highest terrain angle by azimuth and distance (sdrdsp reception-site),
    or a smooth earth around the antenna when there is no terrain."""

    def __init__(self, lines: list | None, agl: float):
        self.terrain, self.agl = bool(lines), agl
        if not lines:
            far = math.sqrt(2 * KR_KM * max(agl, 0.5) / 1000)
            steps = [far * k / 12 for k in range(1, 13)]
            lines = [[[d, elevation(d, -max(agl, 0.5))] for d in steps]]
        self._km = [[row[0] for row in line] for line in lines]
        self._deg = [[row[1] for row in line] for line in lines]

    def limit(self, azimuth: float, km: float = 1e9) -> tuple[float, float]:
        """(skyline angle, distance of that edge in km) for a target at `km`."""
        i = round(azimuth * len(self._km) / 360) % len(self._km)
        k = bisect.bisect_left(self._km[i], km * 0.999) - 1
        if k < 0:
            return -90.0, 0.0
        return self._deg[i][k], self._km[i][k]

    def reach(self, azimuth: float, rise_m: float) -> float:
        """How far (km) something that keeps rise_m above the antenna is in
        direct sight that way."""
        i = round(azimuth * len(self._km) / 360) % len(self._km)
        upto = math.inf
        for km, deg in zip(reversed(self._km[i]), reversed(self._deg[i]), strict=True):
            far = coverage.reach_km(deg, rise_m)
            if far > km:  # it rises over this edge, and is hidden from `far` on
                return min(far, upto)
            upto = km  # in front of the edge it cannot be hidden by it
        return upto

    def skyline(self) -> list[list[float]]:
        """[angle, distance of the edge] for each of 360 azimuths."""
        return [[round(v, 3) for v in self.limit(a)] for a in range(360)]


def classify(sight: Sight, azimuth: float, km: float, deg: float, freq: float) -> tuple[str, float]:
    """(path, loss in dB over the one edge that matters most).

    The loss is what a single knife edge there would cost. More edges, or the
    round earth instead of a knife, cost more: it is a lower bound."""
    limit, edge_km = sight.limit(azimuth, km)
    if edge_km <= 0:
        return "direct", 0.0
    d1 = edge_km * 1000
    d2 = max((km - edge_km) * 1000, 50.0)
    above = d1 * (math.tan(math.radians(limit)) - math.tan(math.radians(deg)))
    v = above * math.sqrt(2 * freq / C * (1 / d1 + 1 / d2))
    if v <= FRESNEL_CLEAR_V:
        return "direct", 0.0
    lost = knife_edge_db(v)
    return ("edge" if lost <= EDGE_DB else "beyond"), lost


# ---------------------------------------------------------------- receptions


def received(kind: str, data: dict) -> dict | None:
    """What the map needs of one decode, or None when it says nothing about
    this antenna (no position, a relayed one, an aircraft without height).
    `kind` in the answer: one of KINDS, aircraft on the ground on their own."""
    pos = position_of(kind, data)
    if pos is None or not heard_direct(kind, data):
        return None
    alt = pos.get("alt_m")
    taxiing = kind == "adsb" and bool(pos.get("ground"))
    if kind == "adsb" and alt is None and not taxiing:
        return None
    level = coverage._num(data.get(LEVEL_KINDS[kind])) if kind in LEVEL_KINDS else None
    from .tracks import freq_of

    out = {
        "kind": "ground" if taxiing else kind,
        "lat": pos["lat"],
        "lon": pos["lon"],
        "alt_m": None if alt is None or taxiing else float(alt),
        "level": level,
        "freq": freq_of(data),
    }
    if kind == "adsb" and not taxiing:  # both heights as sent, for airheight.AirHeights
        for name, key in (("baro_m", "alt_baro"), ("geom_m", "alt_geom")):
            feet = coverage._num(data.get(key))
            out[name] = None if feet is None else feet * FT_TO_M
    return out


def ground_key(kind: str, lat: float, lon: float) -> tuple[float, float]:
    """Where to ask for the ground height: about 10 m apart, 1 km on water."""
    return (round(lat, 2), round(lon, 2)) if kind == "ais" else (round(lat, 4), round(lon, 4))


def who_bit(ident: str) -> int:
    return 1 << (zlib.crc32(ident.encode("utf-8", "replace")) % WHO_BITS)


def who_count(mask: int) -> int:
    """How many different senders left their bit (linear counting)."""
    empty = WHO_BITS - mask.bit_count()
    if empty == 0:
        return 250
    return round(-WHO_BITS * math.log(empty / WHO_BITS))


# A cell: key (kind, device, az, el, range, path) and these values.
N, WHO, LEVEL, LEVELS, LOSS, KM, LAT, LON, ALT, DEG, TS = range(11)


def merge(into: dict, key: tuple, v: Iterable) -> None:
    old = into.get(key)
    if old is None:
        into[key] = list(v)
        return
    v = list(v)
    for i in (N, LEVEL, LEVELS, LOSS):
        old[i] += v[i]
    old[WHO] |= v[WHO]
    if v[KM] > old[KM]:  # the cell shows its furthest reception
        old[KM : TS + 1] = v[KM : TS + 1]


class Place:
    """The antenna the receptions are seen from: position, heights, terrain."""

    def __init__(
        self,
        home: tuple[float, float],
        ground_m: float,
        sights: dict[float, Sight],
        height_of: Callable[[str], float],
    ):
        self.home = home
        self.ground_m = ground_m
        self.sights = sights
        self.height_of = height_of

    def sight(self, device: str) -> tuple[Sight, float]:
        agl = self.height_of(device)
        got = self.sights.get(agl)
        if got is None:
            # An antenna height the terrain table was not made for (yet): the
            # nearest one that has terrain.
            known = [h for h, s in self.sights.items() if s.terrain]
            if known:
                got = self.sights[min(known, key=lambda h: abs(h - agl))]
            else:
                got = self.sights[agl] = Sight(None, agl)
        return got, agl

    def height(self, kind: str, alt: float | None, ground: float | None,
               terrain: bool) -> tuple[float, bool]:  # fmt: skip
        """(metres above the sea, True when that is known) of a sender."""
        if kind not in GROUND_KINDS and alt is not None:
            return alt, True
        own = SHIP_AGL if kind == "ais" else GROUND_AGL
        if ground is not None:
            # A GPS height below or just above the ground: it stands on it.
            if alt is None or alt < ground + AIRBORNE_M:
                return ground + own, True
            return alt, True
        if alt is not None:
            return alt, True
        if kind == "ais" and terrain:
            return own, True  # no terrain tile there: the open sea
        return self.ground_m + own, False

    def cell(self, r: dict, kind: str, device: str, ident: str, ts: float, ground: float | None):
        """(key, values) of one reception, or None when it is out of range."""
        km = coverage.distance_km(*self.home, r["lat"], r["lon"])
        if not coverage.MIN_KM <= km <= coverage.MAX_KM:
            return None
        az = coverage.bearing_deg(*self.home, r["lat"], r["lon"])
        sight, agl = self.sight(device)
        base = self.ground_m + agl
        alt, known = self.height(kind, r["alt_m"], ground, sight.terrain)
        deg = elevation(km, alt - base)
        if known:
            path, lost = classify(sight, az, km, deg, r.get("freq") or FREQS[kind])
        else:
            path, lost = "unknown", 0.0
        level = r.get("level")
        if level is not None:  # as if it were 1 km away in free space
            level += 20 * math.log10(max(slant_km(km, alt - base), 0.05))
        key = (kind, device, int(az // AZ_STEP) % N_AZ, el_bin(deg), range_bin(km), path)
        return key, [
            1, who_bit(ident), level or 0.0, int(level is not None), lost,
            round(km, 3), r["lat"], r["lon"], round(alt, 1), round(deg, 3), ts,
        ]  # fmt: skip


# ---------------------------------------------------------------- analysis


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _weighted_quantile(pairs: list[tuple[float, float]], q: float) -> float | None:
    if not pairs:
        return None
    pairs = sorted(pairs)
    total, run = sum(w for _, w in pairs), 0.0
    for v, w in pairs:
        run += w
        if run >= q * total:
            return v
    return pairs[-1][0]


def level_at_1km(cells: dict[tuple, list], reach: float | None) -> float | None:
    """The antenna's usual level on direct paths, brought to 1 km.

    Only the middle of the range counts: close by the receiver may overload,
    and far out only the strong ones are decoded at all."""
    lo, hi = 0.08 * (reach or 0), 0.6 * (reach or 0)
    return _median(
        [
            v[LEVEL] / v[LEVELS]
            for k, v in cells.items()
            if k[5] == "direct" and v[LEVELS] and lo <= v[KM] <= hi
        ]
    )


def reach_of(cells: list[list], who: int = 2) -> float | None:
    """The furthest distance at which at least `who` different senders were
    heard: one wrong position does not stretch the map."""
    mask = 0
    for v in sorted(cells, key=lambda v: -v[KM]):
        mask |= v[WHO]
        if mask.bit_count() >= who:
            return v[KM]
    return None


def ceiling_of(cells: dict[tuple, list], kind: str, sight: Sight, ground_m: float) -> float | None:
    """How high the traffic of this kind is, metres above the sea."""
    if kind in ("adsb", "other", "acars"):
        return _weighted_quantile([(v[ALT], v[N]) for v in cells.values() if v[ALT] > 0], 0.9)
    return (0.0 if sight.terrain else ground_m) + SHIP_AGL if kind == "ais" else None


def share_of(sectors: list[dict]) -> float | None:
    """The part of the possible range a good direction of this antenna reaches."""
    for s in sectors:
        if s["ideal_km"] and s["possible_km"]:
            return s["ideal_km"] / s["possible_km"]
    return None


def sectors_of(cells: dict[tuple, list], kind: str, sight: Sight, agl: float,
               ground_m: float) -> list[dict]:  # fmt: skip
    """36 directions of one radio and band: reach, what the terrain allows,
    what an even antenna would reach, the level, and what limits it."""
    step = coverage.STEP_DEG
    n = 360 // step
    groups: list[list[tuple[str, list]]] = [[] for _ in range(n)]
    for (_, _, az, _, _, path), v in cells.items():
        groups[az * AZ_STEP // step].append((path, v))
    ceiling = ceiling_of(cells, kind, sight, ground_m)
    rise = None if ceiling is None else ceiling - ground_m - agl
    out = []
    for i, group in enumerate(groups):
        lines = [sight.limit(a)[0] for a in range(i * step, (i + 1) * step)]
        possible = None
        if rise is not None:
            possible = sum(sight.reach(a, rise) for a in range(i * step, (i + 1) * step)) / step
        paths = {p: 0 for p in PATHS}
        mask = 0
        for path, v in group:
            paths[path] += v[N]
            mask |= v[WHO]
        out.append(
            {
                "from_deg": i * step,
                "to_deg": (i + 1) * step,
                "n": sum(paths.values()),
                "targets": who_count(mask),
                "reach_km": reach_of([v for _, v in group]),
                "direct_km": reach_of([v for p, v in group if p in ("direct", "edge")]),
                "possible_km": possible,
                "skyline_deg": round(statistics.fmean(lines), 2),
                "paths": paths,
                "ideal_km": None,
                "level_db": None,
                "limit": "none",
            }
        )
    solid = [s for s in out if s["targets"] >= coverage.FEW and s["reach_km"]]
    usual = None  # share of the possible range a good direction reaches
    if solid:
        shares = sorted(
            s["reach_km"] / s["possible_km"] if s["possible_km"] else s["reach_km"] for s in solid
        )
        usual = shares[int(0.75 * (len(shares) - 1) + 0.5)]
    for s in out:
        if usual and s["possible_km"]:
            s["ideal_km"] = min(1.0, usual) * s["possible_km"]
        elif usual and rise is None:
            s["ideal_km"] = usual
    base = level_at_1km(cells, max((s["reach_km"] for s in solid), default=None))
    if base is not None:
        hi = 0.6 * max(s["reach_km"] for s in solid)
        for s, group in zip(out, groups, strict=True):
            got = [
                (v[LEVEL] / v[LEVELS], min(v[LEVELS], 20))
                for p, v in group
                if p == "direct"
                and v[LEVELS]
                and v[KM] <= hi
                and v[DEG] <= s["skyline_deg"] + LOW_DEG
            ]
            if sum(w for _, w in got) >= 5:
                s["level_db"] = round(_weighted_quantile(got, 0.5) - base, 1)
    _limits(out, kind)
    for s in out:
        for k in ("reach_km", "direct_km", "possible_km", "ideal_km"):
            s[k] = None if s[k] is None else round(s[k], 1)
    return out


def _limits(sectors: list[dict], kind: str) -> None:
    """What limits each direction: nothing ("even"), the terrain, something
    near the antenna ("blocked"), or too little traffic to say."""
    n = len(sectors)
    open_km = _median([s["possible_km"] for s in sectors if s["possible_km"]])
    heard = [s["targets"] >= coverage.FEW for s in sectors]
    for i, s in enumerate(sectors):
        low = (
            s["possible_km"] is not None
            and open_km is not None
            and s["possible_km"] < 0.7 * open_km
        )
        ideal = s["ideal_km"]
        near = sum(heard[(i + k) % n] for k in (-2, -1, 1, 2))
        if not heard[i]:
            if low:
                s["limit"] = "terrain"
            elif kind == "adsb" and near >= 3:
                s["limit"] = "blocked"
            else:
                s["limit"] = "quiet"
        elif (ideal and s["reach_km"] and s["reach_km"] < 0.65 * ideal) or (
            s["level_db"] is not None and s["level_db"] <= -6
        ):
            s["limit"] = "blocked"
        elif low:
            s["limit"] = "terrain"
        else:
            s["limit"] = "even"


def dome_of(cells: dict[tuple, list], sectors: list[dict]) -> list[list[float | None]]:
    """dB against the antenna's own usual level, per 10 degrees of azimuth and
    band of elevation (DOME_EDGES); None where nothing tells.

    From the received levels where the decoder gives them. Without levels only
    the band at the skyline is known: how far it reaches against an even antenna."""
    bands = len(DOME_EDGES) - 1
    n = len(sectors)
    got: list[list[list]] = [[[] for _ in range(bands)] for _ in range(n)]
    reach = max((s["reach_km"] or 0 for s in sectors), default=0)
    base = level_at_1km(cells, reach)
    if base is not None:
        for (_, _, az, _, _, path), v in cells.items():
            if path != "direct" or not v[LEVELS] or v[KM] > 0.6 * reach:
                continue
            band = min(bands - 1, bisect.bisect_right(DOME_EDGES, v[DEG]) - 1)
            got[az * AZ_STEP // coverage.STEP_DEG][band].append(
                (v[LEVEL] / v[LEVELS] - base, min(v[LEVELS], 20))
            )
    out: list[list[float | None]] = []
    for s, row in zip(sectors, got, strict=True):
        line: list[float | None] = [
            round(_weighted_quantile(c, 0.5), 1) if sum(w for _, w in c) >= 3 else None for c in row
        ]
        low = min(bands - 1, bisect.bisect_right(DOME_EDGES, s["skyline_deg"] + 0.05) - 1)
        if line[low] is None and s["reach_km"] and s["ideal_km"]:
            line[low] = round(max(-30.0, 20 * math.log10(s["reach_km"] / s["ideal_km"])), 1)
        out.append(line)
    return out


def _area(sectors: list[dict], key: str) -> float:
    return sum(
        0.5 * (s[key] or 0) ** 2 * math.radians(s["to_deg"] - s["from_deg"]) for s in sectors
    )


def evenness(sectors: list[dict]) -> int | None:
    """Share (%) of the area an even antenna of this quality would cover."""
    ideal = _area([s for s in sectors if s["limit"] != "quiet"], "ideal_km")
    if not ideal:
        return None
    got = sum(
        0.5 * min(s["reach_km"] or 0, s["ideal_km"] or 0) ** 2 * math.radians(10)
        for s in sectors
        if s["limit"] != "quiet"
    )
    return round(100 * got / ideal)


def best_aim(sectors: list[dict], beam: float) -> dict | None:
    """Where a directional antenna would open the most area this antenna misses
    and the terrain allows."""
    miss = [
        max(0.0, (s["ideal_km"] or 0) ** 2 - (s["reach_km"] or 0) ** 2) * 0.5 * math.radians(10)
        if s["limit"] == "blocked"
        else 0.0
        for s in sectors
    ]
    best, aim = 0.0, 0
    for deg in range(0, 360, 5):
        off = [abs(coverage.angle_diff(s["from_deg"] + 5, deg)) for s in sectors]
        # More gain in the middle of the beam: that settles equal headings.
        gain = sum(
            m * math.cos(math.radians(o)) ** 2
            for m, o in zip(miss, off, strict=True)
            if o <= beam / 2
        )
        if gain > best * 1.001:
            best, aim = gain, deg
    km2 = sum(
        m
        for m, s in zip(miss, sectors, strict=True)
        if abs(coverage.angle_diff(s["from_deg"] + 5, aim)) <= beam / 2
    )
    if km2 < 0.02 * _area(sectors, "ideal_km"):
        return None
    return {"heading": aim, "beam": round(beam), "km2": round(km2, 1 - len(str(int(km2))) + 1)}


def shadow_top(sectors: list[dict], dome: list[list[float | None]], run: dict) -> float | None:
    """Up to which elevation (degrees) a blocked run of directions is weaker
    than the open ones: how high the thing in the way stands."""
    first, size = run["from_deg"] // coverage.STEP_DEG, run["width"] // coverage.STEP_DEG
    mine = [(first + k) % len(sectors) for k in range(size)]
    top = None
    for band in range(len(DOME_EDGES) - 1):
        here = _median([dome[i][band] for i in mine if dome[i][band] is not None])
        rest = _median(
            [
                row[band]
                for i, row in enumerate(dome)
                if row[band] is not None and sectors[i]["limit"] in ("even", "terrain")
            ]
        )
        if here is None or rest is None:
            continue
        if here - rest > -4:
            break
        top = DOME_EDGES[band + 1]
    return top


def _runs(sectors: list[dict], limit: str) -> list[dict]:
    flags = [s["limit"] == limit for s in sectors]
    if not any(flags):
        return []
    out = []
    step = coverage.STEP_DEG
    for a, b in coverage._merge_runs(flags):
        size = (b - a) % len(sectors) + 1
        part = [sectors[(a + k) % len(sectors)] for k in range(size)]
        middle = (a + size / 2) * step % 360
        out.append(
            {
                "from_deg": a * step,
                "to_deg": (b + 1) * step,
                "width": size * step,
                "middle": round(middle),
                "toward": coverage.compass(middle),
                "skyline_deg": round(statistics.fmean(s["skyline_deg"] for s in part), 1),
                "sectors": part,
            }
        )
    return sorted(out, key=lambda r: -r["width"])


def helper(sectors: list[dict], dome: list[list[float | None]], ant: dict, terrain: bool) -> dict:
    """Where the antenna is weaker than an even one, why, and what to do."""
    tips: list[str] = []
    known = [s for s in sectors if s["targets"] >= coverage.FEW]
    even = evenness(sectors)
    blocked = _runs(sectors, "blocked")
    hills = _runs(sectors, "terrain")
    aim = None
    heading = None
    if len(known) < 6:
        return {
            "even_pct": None, "blocked": [], "terrain": [], "aim": None, "heading": None,
            "tips": [
                "Too few directions with traffic to judge the antenna yet. It keeps "
                "collecting while a station with positions runs."
            ],
        }  # fmt: skip
    if ant["pattern"] == "directional":
        x = sum((s["reach_km"] or 0) * math.sin(math.radians(s["from_deg"] + 5)) for s in sectors)
        y = sum((s["reach_km"] or 0) * math.cos(math.radians(s["from_deg"] + 5)) for s in sectors)
        heading = round(math.degrees(math.atan2(x, y)) % 360)
        off = round(coverage.angle_diff(heading, ant["heading"]))
        tips.append(
            f"This directional antenna hears furthest toward {heading}° "
            f"({coverage.compass(heading)}); it was set to {ant['heading']:g}°"
            + (
                f". That is {abs(off)}° off: turn it {'left' if off > 0 else 'right'} or "
                "correct the heading in Antenna survey."
                if abs(off) > max(15, (ant["beamwidth"] or 60) / 3)
                else ", which matches."
            )
        )
        blocked = [
            r
            for r in blocked
            if abs(coverage.angle_diff(r["middle"], ant["heading"])) <= (ant["beamwidth"] or 60)
        ]
    elif even is not None:
        tips.append(
            f"It covers {even} % of what an equally good antenna that hears evenly all round "
            f"would cover here{' over this terrain' if terrain else ''}."
        )
    for r in blocked:
        r["up_to_deg"] = shadow_top(sectors, dome, r)
    for r in blocked[:3]:
        name = f"{r['from_deg']}-{r['to_deg'] % 360 or 360}° ({r['toward']})"
        got = _median([s["reach_km"] or 0 for s in r["sectors"]]) or 0
        want = _median([s["ideal_km"] or 0 for s in r["sectors"]]) or 0
        lost = [s["level_db"] for s in r["sectors"] if s["level_db"] is not None]
        weak = f"{abs(min(lost)):.0f} dB weaker than usual" if lost and min(lost) <= -3 else ""
        if weak and got >= want:
            found = f"reaches {got:.0f} km, as far as it should, but signals are {weak}"
        else:
            found = f"reaches {got:.0f} km where {want:.0f} km is possible{weak and ', ' + weak}"
        tail = (
            f"the skyline there is only {r['skyline_deg']:.1f}°, so the terrain is not the reason"
            if terrain
            else "without terrain tiles a hill cannot be ruled out"
        )
        tips.append(
            f"{name}: {found}; {tail}. "
            + (
                "Look for a wall, mast, chimney or metal roof on that side of the antenna."
                if terrain
                else "Otherwise a wall, mast or roof next to the antenna is the usual cause."
            )
        )
    if blocked and ant["pattern"] == "omni":
        r = blocked[0]
        top = r["up_to_deg"]
        if top is not None and top < 60:
            tips.append(
                f"That shadow reaches up to about {top:g}°: something 5 m away that stands "
                f"{5 * math.tan(math.radians(top)):.1f} m above the antenna does this, or 20 m "
                f"away {20 * math.tan(math.radians(top)):.1f} m. Raise the antenna by that much, "
                f"or move it to the {r['toward']} side of the obstacle."
            )
        else:
            tips.append(
                f"To open it, raise the antenna above the obstacle, or move it to the "
                f"{r['toward']} side of it so that {r['middle']}° is free."
            )
        aim = best_aim(sectors, 60.0)
        if aim:
            tips.append(
                f"A second, directional antenna (60° beam) pointed to {aim['heading']}° would "
                f"add up to {aim['km2']:,.0f} km²."
            )
    for r in hills[:2]:
        tips.append(
            f"{r['from_deg']}-{r['to_deg'] % 360 or 360}° ({r['toward']}): the terrain rises to "
            f"{r['skyline_deg']:.1f}° and limits the range. No position on this roof changes that."
        )
    if not blocked and even is not None and ant["pattern"] == "omni" and even >= 80:
        tips.append("No direction stands out as blocked close to the antenna.")
    if not ant.get("answered", True):
        tips.append(
            "The antenna's type and height are not known: 5 m above the ground, all-round, is "
            "assumed. Answer them once in Antenna survey."
        )
    slim = ("from_deg", "to_deg", "width", "middle", "toward", "skyline_deg", "up_to_deg")
    return {
        "even_pct": even,
        "blocked": [{k: r.get(k) for k in slim} for r in blocked],
        "terrain": [{k: r.get(k) for k in slim} for r in hills],
        "aim": aim,
        "heading": heading,
        "tips": tips,
    }


def points_of(cells: dict[tuple, list], base: dict[tuple[str, str], float | None],
              home: tuple[float, float], most: int = MAX_POINTS) -> dict:  # fmt: skip
    """Cells as drawable points (each at its furthest reception). When there
    are too many, everything not in direct sight stays and direct ones are thinned."""
    kinds = sorted({k[0] for k in cells}, key=KINDS.index)
    devices = sorted({k[1] for k in cells})
    rest = [(k, v) for k, v in cells.items() if k[5] != "direct"]
    direct = [(k, v) for k, v in cells.items() if k[5] == "direct"]
    rest.sort(key=lambda kv: -kv[1][N])
    rest = rest[:most]
    room = most - len(rest)
    if len(direct) > room:
        direct.sort(key=lambda kv: (kv[0][2], kv[0][4], kv[0][3]))
        step = len(direct) / max(1, room)
        direct = [direct[int(i * step)] for i in range(room)]

    def measured(kind: str, device: str, v: list) -> float | None:
        """Loss against the antenna's usual direct path at that distance, dB."""
        usual = base.get((kind, device))
        return None if usual is None or not v[LEVELS] else usual - v[LEVEL] / v[LEVELS]

    rows = []
    for k, v in (*direct, *rest):
        kind, device, _, _, _, path = k
        level = measured(kind, device, v)
        lost = None if path == "direct" else level
        rows.append(
            [round(v[LAT], 5), round(v[LON], 5), round(v[ALT]), round(v[KM], 2),
             round(coverage.bearing_deg(*home, v[LAT], v[LON]), 1), round(v[DEG], 2), v[N],
             kinds.index(kind), devices.index(device), PATHS.index(path),
             None if lost is None else round(lost, 1),
             # How much stronger than bending over the one worst edge allows.
             None if lost is None else round(v[LOSS] / v[N] - lost, 1), round(v[TS]),
             None if level is None else round(-level, 1)]
        )  # fmt: skip
    strong = 0
    for (kind, device, _, _, _, path), v in cells.items():
        if path == "beyond":
            lost = measured(kind, device, v)
            if lost is not None and v[LOSS] / v[N] - lost >= STRONG_DB:
                strong += v[N]
    return {
        "fields": ["lat", "lon", "alt_m", "km", "azimuth", "elevation", "n", "kind", "device",
                   "path", "lost_db", "stronger_db", "ts", "against_db"],
        "kinds": kinds,
        "devices": devices,
        "paths": list(PATHS),
        "rows": rows,
        "cells": len(cells),
        "strong": strong,
    }  # fmt: skip


def analyse(cells: dict[tuple, list], place: Place, antenna_of: Callable[[str], dict]) -> dict:
    """Everything the panel draws from one set of cells."""
    sources: dict[tuple[str, str], dict[tuple, list]] = {}
    for k, v in cells.items():
        sources.setdefault((k[0], k[1]), {})[k] = v
    summary, base = [], {}
    for (kind, device), part in sources.items():
        paths = {p: 0 for p in PATHS}
        mask = 0
        for k, v in part.items():
            paths[k[5]] += v[N]
            mask |= v[WHO]
        base[(kind, device)] = level_at_1km(part, reach_of(list(part.values())))
        summary.append(
            {
                "kind": kind,
                "device": device,
                "label": LABELS[kind],
                "receptions": sum(paths.values()),
                "furthest_km": round(max(v[KM] for v in part.values()), 1),
                "paths": paths,
                "levels": base[(kind, device)] is not None,
                "usual_db": base[(kind, device)],  # brought to 1 km
                "directions": len({k[2] for k in part}),
            }
        )
    # The antenna is judged by the one radio and band that shows it best:
    # traffic in the most directions, then the most receptions.
    summary.sort(key=lambda s: (-(s["directions"] // 12), -s["receptions"]))
    out: dict[str, Any] = {
        "home": {"lat": place.home[0], "lon": place.home[1]},
        "ground_m": round(place.ground_m, 1),
        "az_step": coverage.STEP_DEG,
        "dome_edges": DOME_EDGES,
        "sources": summary,
        "points": points_of(cells, base, place.home),
        "judged": None,
        "sectors": [],
        "dome": [],
        "helper": None,
    }
    if summary:
        kind, device = summary[0]["kind"], summary[0]["device"]
        sight, agl = place.sight(device)
        ant = antenna_of(device)
        part = sources[(kind, device)]
        out["judged"] = {"kind": kind, "device": device, "label": LABELS[kind], "antenna": ant,
                         "terrain": sight.terrain}  # fmt: skip
        out["sectors"] = sectors_of(part, kind, sight, agl, place.ground_m)
        ceiling = ceiling_of(part, kind, sight, place.ground_m)
        out["judged"]["ceiling_m"] = None if ceiling is None else round(ceiling)
        out["dome"] = dome_of(part, out["sectors"])
        out["helper"] = helper(out["sectors"], out["dome"], ant, sight.terrain)
    return out


def change(now: dict, before: dict, label: str) -> dict | None:
    """The same radio and band under the previous antenna setup."""
    a, b = now.get("judged"), before.get("judged")
    if not a or not b or (a["kind"], a["device"]) != (b["kind"], b["device"]):
        return None
    # A blocked direction hears few targets, so a small count alone is no
    # reason to skip it: compare with what the other setup would have heard
    # there in the same time.
    total = [sum(s["targets"] for s in side["sectors"]) for side in (now, before)]
    if not all(total):
        return None

    def traffic(s: dict, t: dict) -> float:
        """Targets both setups had the chance to hear there."""
        n, m = s["targets"], t["targets"]
        return min(max(n, m * total[0] / total[1]), max(m, n * total[1] / total[0]))

    rows = []
    for s, t in zip(now["sectors"], before["sectors"], strict=True):
        if traffic(s, t) < coverage.FEW:
            rows.append(None)
        else:
            rows.append(round((s["direct_km"] or 0) - (t["direct_km"] or 0), 1))
    if sum(r is not None for r in rows) < 6:
        return None

    def moved(s: dict, t: dict, way: int) -> bool:
        """Clearly further (1) or less far (-1), with enough traffic to say."""
        a, b = s["direct_km"] or 0.0, t["direct_km"] or 0.0
        return traffic(s, t) >= 20 and way * (a - b) > 0.2 * max(a, b)

    pairs = list(zip(now["sectors"], before["sectors"], strict=True))
    return {
        "label": label,
        "even_before": before["helper"]["even_pct"],
        "even_now": now["helper"]["even_pct"],
        "reach_before": [s["direct_km"] for s in before["sectors"]],
        "by_sector_km": rows,
        "better": sum(moved(s, t, 1) for s, t in pairs),
        "worse": sum(moved(s, t, -1) for s, t in pairs),
    }


# ---------------------------------------------------------------- GPS sky


def sky_dots(entries: Iterable[dict]) -> dict | None:
    """GPS satellites that were above the horizon, and how often they were
    heard: [azimuth, elevation, heard, asked] per 5 degree patch of sky.

    Every satellite is a transmitter at a precisely known place that sends
    from all directions: the best test of the sky above the antenna."""
    patches: dict[tuple[int, int], list[float]] = {}
    snaps, devices = 0, set()
    for e in entries:
        sky = e.get("sky")
        if not isinstance(sky, list) or not sky:
            continue
        snaps += 1
        devices.add(str(e.get("device") or "?"))
        for s in sky:
            if not isinstance(s, dict):
                continue
            az, el = coverage._num(s.get("azimuth")), coverage._num(s.get("elevation"))
            if az is None or el is None or not 0 <= el <= 90:
                continue
            p = patches.setdefault((int(az % 360 // 5), int(el // 5)), [0.0, 0.0, 0, 0])
            p[2] += bool(s.get("heard"))
            p[3] += 1
            p[0] += az % 360
            p[1] += el
    if not patches:
        return None
    dots = [[round(a / n, 1), round(e / n, 1), h, n] for a, e, h, n in patches.values()]
    dots.sort(key=lambda d: -d[3])
    return {"snapshots": snaps, "devices": sorted(devices), "dots": dots[:MAX_SKY]}
