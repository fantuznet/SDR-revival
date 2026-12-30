"""Satellite pass prediction for scheduled recordings.

Orbits come from GP element sets (TLE text or CelesTrak OMM JSON) and are
propagated with the `sgp4` package, an optional extra: pip install
'sdrbox[sat]'. The rest is a little spherical geometry: TEME to Earth-fixed
through Greenwich sidereal time, then elevation above the observer.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import online
from .fileio import FileBoundaryError, read_regular_bytes

# Common names -> NORAD catalog number, so "METEOR-M2-3" and "ISS" just work.
# NOAA 15/18/19 were switched off in 2025; they stay here so old configs
# still resolve, but they no longer transmit.
ALIASES: dict[str, int] = {
    "ISS": 25544,
    "METEORM23": 57166,
    "METEORM24": 59051,
    "NOAA15": 25338,
    "NOAA18": 28654,
    "NOAA19": 33591,
}

CELESTRAK_GP = "https://celestrak.org/NORAD/elements/gp.php"
# CelesTrak refreshes GP data every 2 hours and blocks clients that fetch
# more often; 12 hours is plenty for pass prediction.
DEFAULT_MAX_AGE = 12 * 3600
MIN_MAX_AGE = 2 * 3600
ELEMENT_MAX_BYTES = 1024 * 1024
GROUP_MAX_BYTES = 6 * ELEMENT_MAX_BYTES  # a list of some thousand satellites
# One query for all amateur satellites, when several are wanted.
AMATEUR_GROUP = "amateur"
GROUP_FROM = 6
MAX_FAILURES = 2  # downloads that fail in a row; then CelesTrak is left alone this time
LIGHT_KM_S = 299_792.458


class SatError(RuntimeError):
    """`page` is what a page of the dashboard shows: the text, unless that names a file."""

    def __init__(self, text: str, page: str = ""):
        super().__init__(text)
        self.page = page or text


NEARBY_KM = 1.0  # as far as the antenna may stand from where a pass was heard
NEEDS_SGP4 = "satellite schedules need the sgp4 package: pip install 'sdrbox[sat]'"


class NoSgp4(SatError):
    """The program that works out orbits is not installed."""


def _norm(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", name.upper())


@dataclass(frozen=True)
class Location:
    lat: float
    lon: float
    alt: float = 0.0  # metres above the WGS84 ellipsoid

    @classmethod
    def parse(cls, raw: Any) -> Location:
        if not isinstance(raw, dict) or "lat" not in raw or "lon" not in raw:
            raise SatError("location needs 'lat' and 'lon' (degrees) and optional 'alt' (metres)")
        try:
            loc = cls(float(raw["lat"]), float(raw["lon"]), float(raw.get("alt", 0)))
        except (TypeError, ValueError):
            raise SatError(f"location: bad number in {raw!r}") from None
        if not (-90 <= loc.lat <= 90 and -180 <= loc.lon <= 360):
            raise SatError(f"location out of range: {raw!r}")
        return loc


@dataclass(frozen=True)
class Pass:
    satellite: str
    aos: datetime
    los: datetime
    max_elevation: float
    max_at: datetime
    northbound: bool

    @property
    def duration(self) -> timedelta:
        return self.los - self.aos


class Orbit:
    """One satellite's elements, ready to propagate."""

    def __init__(self, name: str, satrec: Any):
        self.name = name.strip()
        self.satrec = satrec
        self.catnr = int(satrec.satnum)

    @classmethod
    def from_tle(cls, name: str, line1: str, line2: str) -> Orbit:
        api = _sgp4_api()
        return cls(name, api.Satrec.twoline2rv(line1, line2))

    @classmethod
    def from_omm(cls, fields: dict) -> Orbit:
        api = _sgp4_api()
        from sgp4 import omm

        sat = api.Satrec()
        omm.initialize(sat, {k: str(v) for k, v in fields.items()})
        return cls(str(fields.get("OBJECT_NAME", fields.get("NORAD_CAT_ID"))), sat)

    def teme(self, when: datetime) -> tuple[float, float, float]:
        jd, fr = _julian(when)
        err, pos, _vel = self.satrec.sgp4(jd, fr)
        if err:
            raise SatError(f"{self.name}: propagation error {err} at {when.isoformat()}")
        return pos

    def age_days(self, when: datetime) -> float:
        """How old the elements are. From one day to the next a low satellite
        gets some kilometres ahead of them or behind."""
        jd, fr = _julian(when)
        return jd - self.satrec.jdsatepoch + fr - self.satrec.jdsatepochF

    def elevation(self, loc: Location, when: datetime) -> float:
        return look_angles(self.teme(when), loc, when)[0]

    def distance(self, loc: Location, when: datetime) -> float:
        """Kilometres from the observer."""
        ox, oy, oz = observer_ecef(loc)
        x, y, z = _ecef(self.teme(when), when)
        return math.hypot(x - ox, y - oy, z - oz)

    def height(self, when: datetime) -> float:
        """Kilometres above the ground below it (the Earth's flattening counts)."""
        x, y, z = self.teme(when)
        r = math.sqrt(x * x + y * y + z * z)
        ground = _A * (1 - _F * (z / r) ** 2)
        return r - ground

    def sunlit(self, when: datetime) -> bool:
        """Is it in the sun, or in the Earth's shadow?"""
        x, y, z = self.teme(when)
        sx, sy, sz = sun_direction(when)
        along = x * sx + y * sy + z * sz
        return along > 0 or x * x + y * y + z * z - along * along > _A * _A

    @property
    def period_min(self) -> float:
        return 2 * math.pi / self.satrec.no_kozai

    @property
    def inclination(self) -> float:
        return math.degrees(self.satrec.inclo)

    def doppler(self, loc: Location, when: datetime) -> float:
        """The shift as a part of the frequency: positive while it comes nearer."""
        half = timedelta(seconds=0.5)
        return (self.distance(loc, when - half) - self.distance(loc, when + half)) / LIGHT_KM_S


def _sgp4_api():
    try:
        from sgp4 import api
    except ImportError:
        raise NoSgp4(NEEDS_SGP4) from None
    return api


def _julian(when: datetime) -> tuple[float, float]:
    when = when.astimezone(UTC)
    # Julian date split into whole day (at midnight) + fraction, as sgp4 wants.
    days = (when.date() - datetime(2000, 1, 1).date()).days
    jd = 2451544.5 + days
    fr = (when.hour * 3600 + when.minute * 60 + when.second + when.microsecond / 1e6) / 86400.0
    return jd, fr


def gmst(when: datetime) -> float:
    """Greenwich mean sidereal time in radians (IAU 1982, UT1 ~ UTC)."""
    jd, fr = _julian(when)
    t = (jd + fr - 2451545.0) / 36525.0
    sec = 67310.54841 + (876600.0 * 3600 + 8640184.812866) * t + 0.093104 * t * t - 6.2e-6 * t**3
    return math.radians((sec % 86400.0) / 240.0)


def sun_direction(when: datetime) -> tuple[float, float, float]:
    """Towards the sun, in the frame of the orbits (Astronomical Almanac, low
    precision: 0.01 degree)."""
    n = (when - datetime(2000, 1, 1, 12, tzinfo=UTC)).total_seconds() / 86400
    g = math.radians(357.528 + 0.9856003 * n)
    along = math.radians(280.460 + 0.9856474 * n + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    tilt = math.radians(23.439 - 4e-7 * n)
    return (
        math.cos(along),
        math.cos(tilt) * math.sin(along),
        math.sin(tilt) * math.sin(along),
    )


_A = 6378.137  # WGS84 equatorial radius, km
_F = 1 / 298.257223563
_E2 = _F * (2 - _F)


def observer_ecef(loc: Location) -> tuple[float, float, float]:
    lat, lon, h = math.radians(loc.lat), math.radians(loc.lon), loc.alt / 1000.0
    n = _A / math.sqrt(1 - _E2 * math.sin(lat) ** 2)
    return (
        (n + h) * math.cos(lat) * math.cos(lon),
        (n + h) * math.cos(lat) * math.sin(lon),
        (n * (1 - _E2) + h) * math.sin(lat),
    )


def _ecef(teme: Iterable[float], when: datetime) -> tuple[float, float, float]:
    """A TEME position in the frame that turns with the Earth."""
    xt, yt, zt = teme
    g = gmst(when)
    return math.cos(g) * xt + math.sin(g) * yt, -math.sin(g) * xt + math.cos(g) * yt, zt


def look_angles(teme: Iterable[float], loc: Location, when: datetime) -> tuple[float, float]:
    """(elevation, azimuth) in degrees of a TEME position seen from loc."""
    x, y, z = _ecef(teme, when)
    ox, oy, oz = observer_ecef(loc)
    dx, dy, dz = x - ox, y - oy, z - oz
    lat, lon = math.radians(loc.lat), math.radians(loc.lon)
    e = -math.sin(lon) * dx + math.cos(lon) * dy
    n = (
        -math.sin(lat) * math.cos(lon) * dx
        - math.sin(lat) * math.sin(lon) * dy
        + math.cos(lat) * dz
    )
    u = math.cos(lat) * math.cos(lon) * dx + math.cos(lat) * math.sin(lon) * dy + math.sin(lat) * dz
    el = math.degrees(math.atan2(u, math.hypot(e, n)))
    az = math.degrees(math.atan2(e, n)) % 360.0
    return el, az


def _bisect(f: Callable[[datetime], float], a: datetime, b: datetime, tol: float = 1.0) -> datetime:
    """Time in [a, b] where f changes sign (f(a) and f(b) differ in sign)."""
    fa = f(a)
    while (b - a).total_seconds() > tol:
        m = a + (b - a) / 2
        fm = f(m)
        if (fm > 0) == (fa > 0):
            a, fa = m, fm
        else:
            b = m
    return a + (b - a) / 2


def _peak(f: Callable[[datetime], float], a: datetime, b: datetime) -> tuple[datetime, float]:
    """Golden-section search for the maximum of f on [a, b], to a tenth of a second:
    a satellite overhead changes its direction by several degrees in one."""
    r = (math.sqrt(5) - 1) / 2
    c, d = b - (b - a) * r, a + (b - a) * r
    fc, fd = f(c), f(d)
    while (b - a).total_seconds() > 0.1:
        if fc > fd:
            b, d, fd = d, c, fc
            c = b - (b - a) * r
            fc = f(c)
        else:
            a, c, fc = c, d, fd
            d = a + (b - a) * r
            fd = f(d)
    m = a + (b - a) / 2
    return m, f(m)


def _rest(orbit: Orbit, loc: Location, horizon: float) -> Callable[[datetime], float]:
    """How many seconds a satellite surely stays below `horizon`, from any moment on.

    It is up only within some angle of the observer, seen from the Earth's centre,
    and it cannot come nearer than its speed at the lowest point allows. Most of the
    time it is far away, so a search for passes needs a tenth of the positions."""
    sat = getattr(orbit, "satrec", None)
    if sat is None:  # not from orbital elements: nothing is known about its speed
        return lambda _when: 0.0
    low, high = _A * (1 + sat.altp), _A * (1 + sat.alta)
    speed = math.degrees(math.sqrt(398600.44 * (1 + sat.ecco) / low**3)) + 360 / 86164
    # The nearest the ground comes to the centre, and room for a mountain or two.
    seen = math.degrees(math.acos(min(1.0, 6350.0 * math.cos(math.radians(horizon)) / high)))
    seen += 1.0 - horizon
    ox, oy, oz = observer_ecef(loc)
    ro = math.hypot(ox, oy, oz)

    def seconds(when: datetime) -> float:
        x, y, z = _ecef(orbit.teme(when), when)
        cosine = (x * ox + y * oy + z * oz) / (ro * math.hypot(x, y, z))
        return (math.degrees(math.acos(max(-1.0, min(1.0, cosine)))) - seen) / speed

    return seconds


def passes(
    orbit: Orbit,
    loc: Location,
    start: datetime,
    end: datetime,
    min_elevation: float = 0.0,
    horizon: float = 0.0,
    step: float = 30.0,
) -> list[Pass]:
    """Passes rising above `horizon` between start and end whose highest
    point reaches min_elevation. AOS/LOS are the horizon crossings."""

    def f(t: datetime) -> float:
        return orbit.elevation(loc, t) - horizon

    out: list[Pass] = []
    dt = timedelta(seconds=step)
    rest = _rest(orbit, loc, horizon)
    t, prev = start, f(start)
    aos = start if prev > 0 else None
    while t < end:
        # Whole steps, so that the times found do not depend on what was left out.
        far = 0 if prev > 0 else int(rest(t) // step)
        nxt = min(t + max(1, far) * dt, end)
        cur = f(nxt)
        if prev <= 0 < cur:
            aos = _bisect(f, t, nxt)
        elif prev > 0 >= cur and aos is not None:
            los = _bisect(f, t, nxt)
            out.append(_make(orbit, loc, aos, los, f, horizon))
            aos = None
        t, prev = nxt, cur
    if aos is not None:  # still up at the end of the window
        los = _find_los(f, end, dt)
        out.append(_make(orbit, loc, aos, los, f, horizon))
    return [p for p in out if p.max_elevation >= min_elevation]


def _find_los(f: Callable[[datetime], float], t: datetime, dt: timedelta) -> datetime:
    for _ in range(240):  # no LEO pass lasts two hours
        nxt = t + dt
        if f(nxt) <= 0:
            return _bisect(f, t, nxt)
        t = nxt
    return t


def _make(orbit, loc, aos, los, f, horizon) -> Pass:
    at, el = _peak(f, aos, los)
    northbound = orbit.teme(los)[2] > orbit.teme(aos)[2]  # the axis points north
    return Pass(orbit.name, aos, los, round(el + horizon, 1), at, northbound)


# -- element sets ---------------------------------------------------------


def parse_elements(text: str) -> list[Orbit]:
    """Orbits from TLE/3LE text or CelesTrak OMM JSON."""
    stripped = text.lstrip()
    if stripped.startswith("[") or stripped.startswith("{"):
        data = json.loads(stripped)
        rows = data if isinstance(data, list) else [data]
        return [Orbit.from_omm(r) for r in rows]
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    out, name = [], None
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("1 ") and i + 1 < len(lines) and lines[i + 1].startswith("2 "):
            out.append(Orbit.from_tle(name or ln[2:7].strip(), ln, lines[i + 1]))
            name = None
            i += 2
            continue
        name = ln[2:] if ln.startswith("0 ") else ln
        i += 1
    return out


def catalogue_number(name: str) -> int | None:
    """The NORAD number behind a name the box knows, or in the name itself."""
    key = _norm(str(name))
    return ALIASES.get(key) or (int(key) if key.isdigit() else None)


def find(orbits: list[Orbit], wanted: str, catnr: int | None = None) -> Orbit | None:
    key = _norm(str(wanted))
    catnr = catnr or catalogue_number(wanted)
    for o in orbits:
        if catnr is not None and o.catnr == catnr:
            return o
    for o in orbits:
        if _norm(o.name) == key:
            return o
    return None


class ElementSource:
    """Element sets from a local file, or fetched from CelesTrak and cached.

    One GP query per satellite (by catalog number when the name is known,
    else by name), in OMM JSON: TLE cannot carry the six-digit catalog
    numbers CelesTrak hands out since 2026. From GROUP_FROM satellites on, the
    list of all amateur satellites comes first and saves most of the others.
    Each answer is cached for max_age seconds (at least 2 h, CelesTrak's update
    interval); a failed download falls back to the stale cache.

    numbers: names -> catalogue number, for names that are not in ALIASES.
    """

    def __init__(
        self,
        file: str | Path | None = None,
        cache_dir: str | Path | None = None,
        max_age: float = DEFAULT_MAX_AGE,
        fetch: Callable[[str], str] | None = None,
        now: Callable[[], float] = time.time,
        numbers: dict[str, int] | None = None,
    ):
        self.file = Path(file) if file else None
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.max_age = max(float(max_age), MIN_MAX_AGE)
        self._fetch = fetch or _http_get
        self._now = now
        self.errors: list[str] = []
        self.numbers = {_norm(k): v for k, v in (numbers or {}).items()}
        self._failed = 0  # downloads in a row

    def number(self, name: str) -> int | None:
        return self.numbers.get(_norm(name)) or catalogue_number(name)

    def orbits(self, names: Iterable[str]) -> dict[str, Orbit]:
        names = list(names)
        self._failed = 0
        if self.file:
            try:
                pool = parse_elements(_read_text(self.file))
            except (FileBoundaryError, UnicodeDecodeError) as exc:
                raise SatError(
                    f"cannot safely read element file {self.file}: {exc}",
                    "the file with the orbits cannot be read: the log of the dashboard says why",
                ) from exc
            return {n: o for n in names if (o := find(pool, n, self.number(n))) is not None}
        out = self._from_group(names)
        for n in names:
            if n in out:
                continue
            text = self._cached(n)
            if text is None:
                continue
            try:
                o = find(parse_elements(text), n, self.number(n))
            except (ValueError, SatError, KeyError) as exc:
                self.errors.append(f"{n}: bad element data: {exc}")
                continue
            if o is not None:
                out[n] = o
        return out

    def _from_group(self, names: list[str]) -> dict[str, Orbit]:
        """Those of `names` that are in CelesTrak's list of amateur satellites."""
        numbers = {n: number for n in names if (number := self.number(n))}
        if len(numbers) < GROUP_FROM:
            return {}
        query = urllib.parse.urlencode({"GROUP": AMATEUR_GROUP, "FORMAT": "JSON"})
        text = self._cached(f"group-{AMATEUR_GROUP}", f"{CELESTRAK_GP}?{query}")
        if text is None:
            return {}
        try:
            rows = {int(r["NORAD_CAT_ID"]): r for r in json.loads(text)}
            return {n: Orbit.from_omm(rows[k]) for n, k in numbers.items() if k in rows}
        except SatError:
            raise
        except (ValueError, KeyError, TypeError) as exc:
            self.errors.append(f"list of amateur satellites: bad element data: {exc}")
            return {}

    def group(self, name: str) -> list[Orbit]:
        """All satellites of a list at CelesTrak, or those of the local file."""
        self._failed = 0
        try:
            if self.file:
                return parse_elements(_read_text(self.file))
            query = urllib.parse.urlencode({"GROUP": name, "FORMAT": "JSON"})
            text = self._cached(f"group-{name}", f"{CELESTRAK_GP}?{query}", GROUP_MAX_BYTES)
            rows = json.loads(text) if text else []
        except (ValueError, KeyError, FileBoundaryError) as exc:
            self.errors.append(f"list {name}: bad element data: {exc}")
            return []
        out = []
        for row in rows if isinstance(rows, list) else []:
            with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):
                out.append(Orbit.from_omm(row))
        return out

    def url(self, name: str) -> str:
        catnr = self.number(name)
        query = {"CATNR": str(catnr)} if catnr else {"NAME": name}
        return CELESTRAK_GP + "?" + urllib.parse.urlencode({**query, "FORMAT": "JSON"})

    def _cached(
        self, name: str, url: str | None = None, limit: int = ELEMENT_MAX_BYTES
    ) -> str | None:
        path = self.cache_dir / f"{_norm(name) or 'sat'}.json" if self.cache_dir else None
        cached = None
        if path:
            try:
                cached = _read_text(path, limit)
                fresh = self._now() - path.stat().st_mtime < self.max_age
            except (FileBoundaryError, OSError, UnicodeDecodeError):
                cached, fresh = None, False
            if cached is not None and fresh:
                return cached
        if self._failed >= MAX_FAILURES:
            return cached  # said already; every further try could take 30 s
        try:
            text = self._fetch(url or self.url(name))
            self._failed = 0
            if len(text.encode("utf-8")) > limit:
                raise SatError(f"element response exceeds {limit} bytes")
            json.loads(text)  # CelesTrak answers "No GP data found" in plain text
        except Exception as exc:
            # An answer that this satellite is unknown says nothing about the next one.
            code = getattr(exc, "code", None)
            if isinstance(exc, OSError) and code != 404:
                self._failed = MAX_FAILURES if code in (403, 429) else self._failed + 1
            self.errors.append(f"{name}: download failed: {exc}")
            return cached
        if path:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            except OSError as exc:
                self.errors.append(f"cannot cache elements in {path}: {exc}")
        return text


def _http_get(url: str) -> str:  # pragma: no cover - network
    online.need()
    req = urllib.request.Request(url, headers={"User-Agent": "sdrbox"})
    limit = GROUP_MAX_BYTES if "GROUP=" in url else ELEMENT_MAX_BYTES
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise SatError(f"element response exceeds {limit} bytes")
    return data.decode()


def _read_text(path: Path, limit: int = ELEMENT_MAX_BYTES) -> str:
    return read_regular_bytes(path, limit).data.decode("utf-8")
