"""TX-window planner: which amateur band is likely open, when, and by which mode.

It only advises. Nothing here keys a transmitter or changes what sdrdsp
may transmit on (that stays config/tx-bands.toml and the licence).

For each hour and band it combines:

    HF      MUF and LUF from hf.py for a few typical distances
    6 m     F2 (when the MUF is very high), sporadic E season, aurora, meteors
    4 m     the same without F2, where the country opens the band
    2 m up  tropospheric bending and ducts from the weather (tropo.py),
            meteor showers, aurora when Kp is high

into a score from 0 (closed) to 1 (wide open) and the reasons behind it.

Which bands it looks at depends on the country and the licence class:
country_bands("FR") takes the edges from the country file, "CH-HB3" those of one
class, and "CH,FR" what both countries allow.
"""

from __future__ import annotations

import bisect
import math
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from ..units import parse_hz
from . import countrybands, hf

BANDS_FILE = Path(__file__).with_name("bands.toml")

# Major meteor showers: (name, month, day of peak, ZHR). Peaks move by a day
# from year to year; activity is counted within +-2 days.
SHOWERS = (
    ("Quadrantids", 1, 3, 110),
    ("Lyrids", 4, 22, 18),
    ("Eta Aquariids", 5, 6, 50),
    ("Daytime Arietids", 6, 7, 54),
    ("Perseids", 8, 12, 100),
    ("Orionids", 10, 21, 20),
    ("Leonids", 11, 17, 15),
    ("Geminids", 12, 14, 150),
    ("Ursids", 12, 22, 10),
)

DISTANCES_KM = (500, 1500, 3000, 8000)


@dataclass
class Band:
    name: str
    low: float
    high: float
    kind: str
    # The parts that are open, when a country opens a band in pieces (60 m).
    segments: tuple[tuple[float, float], ...] = ()

    @property
    def centre_mhz(self) -> float:
        return (self.low + self.high) / 2e6

    @property
    def edges_mhz(self) -> list[list[float]]:
        return [[lo / 1e6, hi / 1e6] for lo, hi in self.segments or ((self.low, self.high),)]


def load_bands(path=None, elsewhere: bool = False) -> list[Band]:
    """The planner's own list; `elsewhere` adds bands that not every region has."""
    with Path(path or BANDS_FILE).open("rb") as fh:
        data = tomllib.load(fh)
    return [
        Band(b["name"], parse_hz(b["low"]), parse_hz(b["high"]), b.get("kind", "hf"))
        for b in data["band"]
        if elsewhere or not b.get("elsewhere")
    ]


@dataclass
class CountryBands:
    """The bands to advise on. `country` is None when nobody said where."""

    bands: list[Band]
    country: str | None = None  # as given: "FR", or "CH-HB3,FR" for what both allow
    names: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    classes: str = ""  # whose rights these are, in words

    def as_dict(self) -> dict:
        if self.country is None:
            return {}
        return {
            "country": self.country,
            "rules": " and ".join(self.names),
            "classes": self.classes,
            "notes": self.notes,
        }


NEAR = 0.08  # a segment belongs to the band whose middle is within 8 %


def country_bands(country: str | None) -> CountryBands:
    """The planner's bands with the edges of one country, or of what several allow.

    `country` may name the licence class: "CH-HB3". Without it all classes of the
    country count, and `classes` says so. In "CH-HB3,FR" the second country is
    visited, and gives the class it gives to visitors with that licence, if any.
    ValueError when `country` is no ISO code.
    """
    codes = [c.strip().upper() for c in (country or "").split(",") if c.strip()]
    if not codes:
        return CountryBands(load_bands())
    out = CountryBands([], ",".join(codes))
    allowed = None
    found = []
    for code in codes:
        r = countrybands.rules(code, codes[0] if found else None)
        found.append(r)
        allowed = r.segments if allowed is None else countrybands.common(allowed, r.segments)
        out.names.append(r.name)
        if not r.known:
            out.notes.append(
                f"No band data for {code.partition('-')[0]}: these are the bands of {r.name}. "
                "The country may allow less, ask its regulator."
            )
        if r.note:
            out.notes.append(r.note)
    out.classes = _classes(found)
    bands = load_bands(elsewhere=True)
    parts: dict[str, list[tuple[float, float]]] = {}
    for low, high in allowed or ():
        mid = (low + high) / 2e6
        band = min(bands, key=lambda b: abs(b.centre_mhz / mid - 1))
        if abs(band.centre_mhz / mid - 1) <= NEAR:
            parts.setdefault(band.name, []).append((low, high))
    for b in bands:
        if segs := parts.get(b.name):
            out.bands.append(Band(b.name, segs[0][0], segs[-1][1], b.kind, tuple(segs)))
    return out


def _classes(found: list[countrybands.Rules]) -> str:
    """Whose rights the bands are: "licence class HB3, in Germany as class E"."""
    home, *visited = found
    if home.cls:
        return ", ".join(
            [f"licence class {home.cls}"]
            + [f"in {r.name} as class {r.cls}" for r in visited if r.cls]
        )
    if not home.classes:
        return "licence classes not known"
    return "all licence classes" + ("" if visited else f" ({', '.join(home.classes)})")


def _series_at(series: list[tuple[datetime, float]], when: datetime, default: float) -> float:
    """Latest value at or before `when` (or the first one)."""
    if not series:
        return default
    times = [t for t, _ in series]
    i = bisect.bisect_right(times, when) - 1
    return series[max(i, 0)][1]


@dataclass
class Conditions:
    """What the planner knows about space weather and the troposphere."""

    f107: float = 120.0
    kp: list[tuple[datetime, float]] = field(default_factory=list)  # 3-hourly
    xray: list[tuple[datetime, float]] = field(default_factory=list)  # W/m^2, 0.1-0.8 nm
    tropo: list[dict] = field(default_factory=list)  # tropo.from_open_meteo rows
    fof2: float | None = None  # measured, if an ionosonde is near

    def kp_at(self, when: datetime) -> float:
        return _series_at(self.kp, when, 2.0)

    def xray_at(self, when: datetime) -> float:
        return _series_at(self.xray, when, 1e-7)

    def tropo_at(self, when: datetime) -> dict | None:
        if not self.tropo:
            return None
        best = min(self.tropo, key=lambda r: abs((_parse_time(r["time"]) - when).total_seconds()))
        return best if abs((_parse_time(best["time"]) - when).total_seconds()) <= 3 * 3600 else None


def _parse_time(v) -> datetime:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def shower_activity(day: date) -> tuple[str | None, float]:
    """Strongest shower within +-2 days and its ZHR scaled by distance from the peak."""
    best, zhr = None, 0.0
    for name, m, d, peak in SHOWERS:
        for year in (day.year - 1, day.year, day.year + 1):
            try:
                delta = abs((day - date(year, m, d)).days)
            except ValueError:
                continue
            if delta <= 2:
                z = peak * (1 - delta / 3)
                if z > zhr:
                    best, zhr = name, z
    return best, zhr


def es_prior(when: datetime, lat: float, lon: float) -> float:
    """Chance-like weight (0..1) of sporadic E at mid-northern latitudes."""
    month = when.month
    season = {5: 0.6, 6: 1.0, 7: 0.9, 8: 0.5, 12: 0.15, 1: 0.1}.get(month, 0.05)
    if lat < 0:
        season = {11: 0.6, 12: 1.0, 1: 0.9, 2: 0.5, 6: 0.15}.get(month, 0.05)
    local = (when.hour + when.minute / 60 + lon / 15) % 24
    daily = 1.0 if 9 <= local <= 13 or 17 <= local <= 21 else (0.4 if 7 <= local <= 23 else 0.1)
    return season * daily


@dataclass
class Window:
    time: datetime
    band: str
    score: float
    modes: list[str]
    reasons: list[str]


def _hf(band: Band, when: datetime, lat, lon, cond: Conditions) -> Window:
    f = band.centre_mhz
    kp, xr = cond.kp_at(when), cond.xray_at(when)
    reasons, modes, score = [], [], 0.0
    reach, margins = [], []
    for d in DISTANCES_KM:
        io = hf.path_ionosphere(lat, lon, d, when, cond.f107, kp, xr, cond.fof2)
        fot = 0.85 * io.muf_mhz  # optimum working frequency
        if io.luf_mhz < f < fot:
            reach.append(d)
            margins.append(min((fot - f) / fot, (f - io.luf_mhz) / f))
    if reach:
        # More distances open and more room to the MUF and LUF: higher score.
        score = 0.3 + 0.7 * len(reach) / len(DISTANCES_KM) * min(1.0, 3 * max(margins))
    if reach:
        modes.append("F2")
        reasons.append(f"open to about {'/'.join(str(d) for d in reach)} km")
    else:
        io = hf.path_ionosphere(lat, lon, 1500, when, cond.f107, kp, xr, cond.fof2)
        reasons.append(f"closed: MUF(1500 km) {io.muf_mhz:.1f} MHz, LUF {io.luf_mhz:.1f} MHz")
    if f >= 21 and es_prior(when, lat, lon) >= 0.5:
        modes.append("sporadic E")
        score = max(score, 0.5 * es_prior(when, lat, lon) + 0.2)
        reasons.append("sporadic-E season and time of day (short skip 500-2000 km)")
    if xr >= 1e-5 and hf.solar_cos_zenith(lat, lon, when) > 0:
        score *= 0.3
        reasons.append(f"X-ray flare {_flare_class(xr)} on the sunlit side: HF fade-out likely")
    if kp >= 6:
        score *= 0.6
        reasons.append(f"geomagnetic storm (Kp {kp:.0f}): noisy, fluttery HF")
    return Window(when, band.name, round(score, 2), modes, reasons)


def _flare_class(w: float) -> str:
    for letter, base in (("X", 1e-4), ("M", 1e-5), ("C", 1e-6), ("B", 1e-7)):
        if w >= base:
            return f"{letter}{w / base:.1f}"
    return "A"


def _vhf(band: Band, when: datetime, lat, lon, cond: Conditions) -> Window:
    f = band.centre_mhz
    kp = cond.kp_at(when)
    reasons, modes, score = [], [], 0.0
    if f < 60:
        io = hf.path_ionosphere(lat, lon, 4000, when, cond.f107, kp, cond.xray_at(when), cond.fof2)
        if io.muf_mhz * 0.95 > f:
            modes.append("F2")
            score = max(score, 0.8)
            reasons.append(f"MUF(4000 km) {io.muf_mhz:.0f} MHz: F2 DX on 6 m")
        es = es_prior(when, lat, lon)
        if es >= 0.3:
            modes.append("sporadic E")
            score = max(score, 0.7 * es)
            reasons.append("sporadic-E season and time of day")
    elif f < 100:
        # Sporadic E reaches 70 MHz less often than 50 MHz: a rule of thumb.
        es = es_prior(when, lat, lon)
        if es >= 0.5:
            modes.append("sporadic E")
            score = max(score, 0.4 * es)
            reasons.append("sporadic-E season and time of day (4 m opens less often than 6 m)")
    elif f < 160:
        es = es_prior(when, lat, lon)
        if es >= 0.9:
            modes.append("sporadic E")
            score = max(score, 0.15)
            reasons.append("peak Es season: rare 2 m openings beyond 1400 km")
    aurora_kp = 6 if f < 100 else 7
    if kp >= aurora_kp and f < 450:
        modes.append("aurora")
        score = max(score, 0.5 if f < 160 else 0.25)
        pole = "north" if lat >= 0 else "south"
        reasons.append(f"Kp {kp:.0f}: auroral scatter to the {pole} (CW/SSB, raspy)")
    name, zhr = shower_activity(when.date())
    if name and zhr >= 15 and f < 160:
        local = (when.hour + lon / 15) % 24
        boost = 1.0 if 0 <= local <= 10 else 0.6  # rates peak in the morning
        modes.append("meteor scatter")
        score = max(score, min(0.7, zhr / 200 * boost + 0.1))
        reasons.append(f"{name} (ZHR about {zhr:.0f}): meteor scatter, best before noon")
    tr = cond.tropo_at(when)
    if tr:
        trapped = [d for d in tr.get("ducts", []) if d.get("min_freq_hz", math.inf) <= f * 1e6]
        if trapped and tr["state"] in ("ducting", "super-refractive"):
            modes.append("tropo duct")
            score = max(score, 0.85)
            d = trapped[0]
            reasons.append(
                f"duct {d['bottom_m']:.0f}-{d['top_m']:.0f} m traps above {d['min_freq_hz'] / 1e6:.0f} MHz"
            )
        elif tr["state"] == "ducting":
            modes.append("tropo")
            score = max(score, 0.6)
            reasons.append(
                f"dN/dh {tr.get('steepest_per_km', tr['gradient_per_km']):.0f}/km: strong bending"
            )
        elif tr["state"] == "super-refractive":
            modes.append("tropo")
            score = max(score, 0.4)
            reasons.append(
                f"dN/dh {tr.get('steepest_per_km', tr['gradient_per_km']):.0f}/km: extended range"
            )
        elif tr.get("pressure_hpa", 0) >= 1025:
            modes.append("tropo")
            score = max(score, 0.25)
            reasons.append("high pressure: watch for inversions")
    if not modes:
        reasons.append("line of sight and diffraction only")
    return Window(when, band.name, round(score, 2), modes, reasons)


def plan(lat: float, lon: float, start: datetime, hours: int = 48, cond: Conditions | None = None,
         bands: list[Band] | None = None, step_h: int = 1) -> list[Window]:  # fmt: skip
    cond = cond or Conditions()
    bands = load_bands() if bands is None else bands
    start = _parse_time(start).replace(minute=0, second=0, microsecond=0)
    out = []
    for h in range(0, hours, step_h):
        when = start + timedelta(hours=h)
        for b in bands:
            out.append(
                _hf(b, when, lat, lon, cond) if b.kind == "hf" else _vhf(b, when, lat, lon, cond)
            )
    return out


def best(windows: list[Window], min_score: float = 0.5) -> list[dict]:
    """Contiguous hours per band with score >= min_score, best first."""
    by_band: dict[str, list[Window]] = {}
    for w in windows:
        by_band.setdefault(w.band, []).append(w)
    spans = []
    for band, ws in by_band.items():
        ws.sort(key=lambda w: w.time)
        cur: list[Window] = []
        for w in [*ws, None]:
            if (
                w is not None
                and w.score >= min_score
                and (not cur or w.time - cur[-1].time <= timedelta(hours=1))
            ):
                cur.append(w)
                continue
            if cur:
                modes = sorted({m for x in cur for m in x.modes})
                spans.append(
                    {
                        "band": band,
                        "from": cur[0].time.isoformat(),
                        "to": (cur[-1].time + timedelta(hours=1)).isoformat(),
                        "peak": max(x.score for x in cur),
                        "modes": modes,
                        "why": cur[int(max(range(len(cur)), key=lambda i: cur[i].score))].reasons,
                    }
                )
            cur = [w] if w is not None and w.score >= min_score else []
    spans.sort(key=lambda s: (-s["peak"], s["from"]))
    return spans
