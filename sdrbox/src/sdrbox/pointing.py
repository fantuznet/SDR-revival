"""Pointing: a directional antenna turned by hand, a Yagi for example (docs/pointing.md).

The dashboard's Point page (/point, made for a phone outdoors) shows a large
level meter with a tone, and a compass rose for the direction the antenna
points to: typed, tapped on the rose or taken from the phone's compass. The
meter reads the live spectrum of a free radio, as the Fox hunt panel's does.

This module has the parts that need the box:

    a sweep     the level against the bearing while the antenna turns once
                around. `analyse` makes the polar pattern of it, and from that
                the bearing of the signal (the middle between the points 3 dB
                down on either side), how sure it is, the width of the beam and
                the ratio of front to back. Sweeps are kept, the newest KEEP.
    a pass      azimuth, elevation, distance and speed of a satellite, for the
                pass that runs or comes next. The orbits are the traffic map's.
    aims        directions worth pointing to: known stations and the weak side
                of the 3D reception map, the sun, and the terrain's skyline

    GET  /point                            the page
    GET  /api/point?lat=&lon=              place, magnetic declination, sun, sweeps
    GET  /api/point/aims                   known stations, the weak side, the skyline
    GET  /api/point/passes?lat=&lon=       the next pass of each known satellite
    GET  /api/point/pass?sat=&lat=&lon=    where to point through that pass
    POST /api/point/sweep {samples: [[bearing, level, noise, seconds], ...], freq,
                           name, radio, gain, bandwidth_hz, lat, lon, by}
    GET, DELETE /api/point/sweep/ID        one sweep; ID.csv: its samples as a table

Bearings are degrees from true north, clockwise; a phone's compass counts from
magnetic north, and the page adds the declination. Receive-only: nothing here
transmits, and nothing turns the antenna.
"""

from __future__ import annotations

import contextlib
import csv
import io
import itertools
import json
import math
import os
import re
import statistics
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import boxconf, regions
from .coverage import angle_diff, compass

GRID = 5  # degrees between the points of a pattern
BINS = 360 // GRID
MAX_SAMPLES = 6000  # ten minutes at ten levels a second
KEEP = 50  # sweeps on the disk
# Between two measured directions this far apart the pattern is drawn on; a
# wider gap stays open.
MAX_GAP = 60
MIN_CONTRAST = 3.0  # dB between the best and the worst direction, for a bearing
MIN_SNR = 3.0  # dB over the noise
HAND_DEG = 5.0  # how well a hand, a compass and an eye line up an antenna
VISIT_S = 10.0  # back at a direction after this long: the same signal, measured again
FAST_DEG_S = 15.0  # turned faster than this, the level lags behind the antenna
ID_RE = re.compile(r"^\d{8}-\d{6}(-\d{1,3})?$")
PASS_HOURS = 24
PASS_POINTS = 400
MAX_SATELLITES = 40
PASSES_MEMO_S = 60.0
ORBITS_MEMO_S = 600.0
C_KM_S = 299792.458
NO_PLACE = "Where are you? Use this phone's position, or add location: to the stations file."


class PointError(ValueError):
    pass


def _num(v: Any, lo: float, hi: float, what: str) -> float | None:
    if v is None or v == "":
        return None
    try:
        x = float(v) if not isinstance(v, bool) else math.nan
    except (TypeError, ValueError):
        x = math.nan
    if not lo <= x <= hi:
        raise PointError(f"{what}: {str(v)[:40]!r} is not a number from {lo:g} to {hi:g}")
    return x


# -- a sweep ------------------------------------------------------------------


def _loudest_half(levels: list[float]) -> float:
    """The mean power (dB) of the stronger half: a signal that pauses, as speech
    and packets do, counts with what it sent."""
    best = sorted(levels, reverse=True)[: (len(levels) + 1) // 2]
    return 10 * math.log10(sum(10 ** (v / 10) for v in best) / len(best))


def _bin(bearing: float) -> int:
    return round(bearing / GRID) % BINS


def _curve(measured: dict[int, float]) -> tuple[list[float | None], float]:
    """Levels on the whole grid, None where nothing was measured, and the usual
    number of degrees between two measured directions."""
    at = sorted(measured)
    gaps = [((b - a) % BINS or BINS) * GRID for a, b in zip(at, at[1:] + at[:1], strict=True)]
    step = statistics.median(gaps)
    curve: list[float | None] = [None] * BINS
    for i, gap in zip(at, gaps, strict=True):
        curve[i] = measured[i]
        if gap <= MAX_GAP:
            n = gap // GRID
            end = measured[(i + n) % BINS]
            for k in range(1, n):
                curve[(i + k) % BINS] = measured[i] + (end - measured[i]) * k / n
    if step <= 2 * GRID:  # turned without stopping: single levels jump about
        raw = list(curve)
        for i, here in enumerate(raw):
            sides = raw[i - 1], raw[(i + 1) % BINS]
            if here is not None and None not in sides:
                curve[i] = (sides[0] + 2 * here + sides[1]) / 4
    return curve, step


def _edge(curve: list[float | None], peak: int, way: int) -> float | None:
    """Degrees from the peak to where the level is 3 dB down, going `way`.
    None when the measured part ends before that."""
    top = before = curve[peak]
    for k in range(1, BINS // 2 + 1):
        here = curve[(peak + way * k) % BINS]
        if here is None:
            return None
        if here <= top - 3:
            return (k - 1 + (before - (top - 3)) / (before - here)) * GRID
        before = here
    return None


def _lobes(curve: list[float | None], peak: int, away: float, noise: float | None) -> list[dict]:
    """Other directions the signal comes from: maxima at least 3 dB above the
    dips on both sides of them."""
    found = []
    for i, here in enumerate(curve):
        if here is None or abs(angle_diff(i * GRID, peak * GRID)) < away:
            continue
        if noise is not None and here < noise + 6:
            continue
        dips = []
        for way in (1, -1):
            low = here
            for k in range(1, BINS):
                j = (i + way * k) % BINS
                v = curve[j]
                if v is None:
                    low = -math.inf
                    break
                # On a flat top only the first point counts.
                if v > here or (v == here and way < 0) or j == peak:
                    break
                low = min(low, v)
            dips.append(low)
        if here - max(dips) >= 3 and here >= curve[peak] - 20:
            found.append({"bearing": i * GRID, "db": round(here - curve[peak], 1)})
    return sorted(found, key=lambda x: -x["db"])[:3]


def _drift(visits: dict[int, list[tuple[float, float]]]) -> float | None:
    """How the signal changed (dB) between the first and the last time the
    antenna pointed the same way. None when it never came back."""
    deltas = []
    for rows in visits.values():
        rows = sorted(rows)
        groups = [[rows[0]]]
        for before, row in itertools.pairwise(rows):
            if row[0] - before[0] > VISIT_S:
                groups.append([])
            groups[-1].append(row)
        if len(groups) > 1:
            first, last = ([v for _, v in g] for g in (groups[0], groups[-1]))
            deltas.append(_loudest_half(last) - _loudest_half(first))
    return statistics.median(deltas) if deltas else None


def _turn_rate(samples: list[tuple]) -> float:
    """Degrees a second while the antenna turned (the median, without the stops)."""
    rates = []
    for a, b in itertools.pairwise(samples):
        dt = b[3] - a[3]
        if 0 < dt < 2 and a[0] != b[0]:
            rates.append(abs(angle_diff(b[0], a[0])) / dt)
    return statistics.median(rates) if len(rates) > 20 else 0.0


def analyse(samples: list[tuple], gain: Any = None) -> dict:
    """The pattern of a sweep and what it says. Samples: (bearing, level dB,
    noise dB or None, seconds since the start)."""
    levels: dict[int, list[float]] = {}
    visits: dict[int, list[tuple[float, float]]] = {}
    for bearing, level, _noise, t in samples:
        levels.setdefault(_bin(bearing), []).append(level)
        visits.setdefault(_bin(bearing), []).append((t, level))
    if len(levels) < 3:
        return {
            "ok": False,
            "why": "Point in at least three directions.",
            "directions": len(levels),
        }
    measured = {i: _loudest_half(v) for i, v in levels.items()}
    noises = [n for _, _, n, _ in samples if n is not None]
    noise = statistics.median(noises) if noises else None
    curve, step = _curve(measured)
    known = [v for v in curve if v is not None]
    top = max(known)
    peak = curve.index(top)
    out: dict[str, Any] = {
        "ok": False,
        "directions": len(measured),
        "step": round(step),
        "covered_deg": len(known) * GRID,
        "peak_db": round(top, 1),
        "noise_db": round(noise, 1) if noise is not None else None,
        "snr_db": round(top - noise, 1) if noise is not None else None,
        "contrast_db": round(top - min(known), 1),
        "curve": [None if v is None else round(v - top, 1) for v in curve],
    }
    notes = out["notes"] = []
    drift = _drift(visits)
    if drift is not None:
        out["drift_db"] = round(drift, 1)
        if abs(drift) > 3:
            notes.append(
                f"The signal itself changed by {abs(drift):.0f} dB while you turned: "
                "sweep again to be sure."
            )
    if noise is not None:
        quiet = sum(v < measured[_bin(b)] - 10 and v < noise + 4 for b, v, _, _ in samples)
        if quiet > len(samples) / 10:
            notes.append("The signal pauses. Turn slowly, and stop until it is back.")
    if (rate := _turn_rate(samples)) > FAST_DEG_S:
        notes.append(f"You turned at {rate:.0f} degrees a second: the level lags. Turn slower.")
    if gain == "auto":
        notes.append(
            "The gain was automatic, so the radio may have evened out the levels: "
            "set a fixed gain and sweep again."
        )
    if out["snr_db"] is not None and top - noise < MIN_SNR:
        return out | {"why": "No signal above the noise in any direction."}
    if top - min(known) < MIN_CONTRAST:
        return out | {"why": "About as strong in every direction: this antenna shows no bearing."}

    left, right = _edge(curve, peak, -1), _edge(curve, peak, 1)
    off = [HAND_DEG, step / 6]
    bearing = float(peak * GRID)
    if left is not None and right is not None:
        bearing += (right - left) / 2
        out["beam"] = round(left + right)
        off += [(left + right) / 10, (right - left) / 2]
    else:
        off.append(15.0)
        notes.append("The turn ended inside the beam: go on until the signal gets weaker.")
    out |= {
        "ok": True,
        "bearing": round(bearing % 360, 1) % 360,
        "accuracy": round(math.hypot(*off), 1),
    }
    behind = [
        v
        for i, v in enumerate(curve)
        if v is not None and abs(angle_diff(i * GRID, bearing + 180)) <= 15
    ]
    if behind:
        back = max(behind)
        out["front_back_db"] = round(top - back, 1)
        # The back is lost in the noise: the antenna may be better than this.
        out["front_back_least"] = noise is not None and back < noise + 3
    out["lobes"] = _lobes(curve, peak, max(20.0, 0.75 * out.get("beam", 40)), noise)
    if out["lobes"] and out["lobes"][0]["db"] > -3:
        notes.append(
            f"Almost as strong at {out['lobes'][0]['bearing']}°: a reflection, the back of the "
            "antenna or a second transmitter. Take a bearing from another place too."
        )
    return out


def clean_samples(raw: Any) -> list[tuple]:
    if not isinstance(raw, list) or not raw:
        raise PointError("samples: a list of [bearing, level, noise, seconds]")
    if len(raw) > MAX_SAMPLES:
        raise PointError(f"more than {MAX_SAMPLES} samples: sweep in fewer minutes")
    out = []
    for row in raw:
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            raise PointError("a sample is [bearing, level, noise, seconds]")
        bearing = _num(row[0], -360, 720, "bearing")
        level, noise = _num(row[1], -250, 100, "level"), _num(row[2], -250, 100, "noise")
        t = _num(row[3], 0, 86400, "seconds")
        if bearing is None or level is None or t is None:
            raise PointError("a sample needs its bearing, level and seconds")
        out.append((round(bearing % 360, 1) % 360, round(level, 1),
                    None if noise is None else round(noise, 1), round(t, 2)))  # fmt: skip
    return out


def clean_sweep(body: dict, now: float) -> dict:
    """A sweep as kept: known keys only, with its result."""
    samples = clean_samples(body.get("samples"))
    freq = _num(body.get("freq"), 1e3, 7e9, "freq")
    if freq is None:
        raise PointError("freq: the frequency that was measured (Hz)")
    out: dict[str, Any] = {"time": now, "freq": round(freq)}
    width = _num(body.get("bandwidth_hz"), 1, 1e7, "bandwidth_hz")
    if width is not None:
        out["bandwidth_hz"] = round(width)
    gain = body.get("gain")
    if gain == "auto":
        out["gain"] = "auto"
    elif (gain := _num(gain, -20, 120, "gain")) is not None:
        out["gain"] = gain
    lat, lon = _num(body.get("lat"), -90, 90, "lat"), _num(body.get("lon"), -180, 180, "lon")
    if (lat is None) != (lon is None):
        raise PointError("give both lat and lon, or neither")
    if lat is not None:
        out["lat"], out["lon"] = round(lat, 6), round(lon, 6)
    for key, limit in (("name", 80), ("radio", 80)):
        if body.get(key):
            out[key] = str(body[key]).strip()[:limit]
    if body.get("by") in ("compass", "hand"):
        out["by"] = body["by"]
    out["result"] = analyse(samples, out.get("gain"))
    out["samples"] = samples
    return out


def sweep_csv(sweep: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(("bearing", "level_db", "noise_db", "seconds"))
    w.writerows(["" if v is None else v for v in row] for row in sweep["samples"])
    return buf.getvalue()


class Sweeps:
    """Sweeps as <id>.json, the newest KEEP."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _file(self, sid: str) -> Path:
        if not ID_RE.match(sid or ""):
            raise PointError("no such sweep")
        return self.path / f"{sid}.json"

    def _ids(self) -> list[str]:
        found = (p.stem for p in self.path.glob("*.json"))
        return sorted((s for s in found if ID_RE.match(s)), reverse=True)

    def save(self, sweep: dict) -> dict:
        with self._lock:
            self.path.mkdir(parents=True, exist_ok=True)
            base = time.strftime("%Y%m%d-%H%M%S", time.localtime(sweep["time"]))
            sid, k = base, 1
            while self._file(sid).exists():
                sid, k = f"{base}-{k}", k + 1
            sweep = {"id": sid, **sweep}
            tmp = self._file(sid).with_suffix(".tmp")
            tmp.write_text(json.dumps(sweep))
            os.replace(tmp, self._file(sid))
            for old in self._ids()[KEEP:]:
                self._file(old).unlink(missing_ok=True)
        return sweep

    def load(self, sid: str) -> dict:
        try:
            return json.loads(self._file(sid).read_text())
        except (OSError, ValueError):
            raise PointError("no such sweep") from None

    def delete(self, sid: str) -> bool:
        try:
            self._file(sid).unlink()
        except FileNotFoundError:
            return False
        return True

    def all(self) -> list[dict]:
        """The sweeps without their samples, newest first."""
        out = []
        for sid in self._ids()[:KEEP]:
            with contextlib.suppress(PointError):
                out.append({k: v for k, v in self.load(sid).items() if k != "samples"})
        return out


# -- the sun ------------------------------------------------------------------


def sun(lat: float, lon: float, when: datetime) -> dict:
    """Azimuth and elevation of the sun (Astronomical Almanac, low precision:
    about 0.01 degree), without refraction."""
    from .satpass import gmst

    n = (when - datetime(2000, 1, 1, 12, tzinfo=UTC)).total_seconds() / 86400
    g = math.radians(357.528 + 0.9856003 * n)
    along = math.radians(280.460 + 0.9856474 * n + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    tilt = math.radians(23.439 - 4e-7 * n)
    ra = math.atan2(math.cos(tilt) * math.sin(along), math.cos(along))
    dec = math.asin(math.sin(tilt) * math.sin(along))
    ha = gmst(when) + math.radians(lon) - ra
    la = math.radians(lat)
    el = math.asin(math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha))
    az = math.atan2(
        -math.sin(ha) * math.cos(dec),
        math.cos(la) * math.sin(dec) - math.sin(la) * math.cos(dec) * math.cos(ha),
    )
    return {"az": round(math.degrees(az) % 360, 1) % 360, "el": round(math.degrees(el), 1)}


def declination(lat: float, lon: float, alt_m: float, when: datetime) -> float | None:
    """Degrees from true north to where a compass points, east positive."""
    try:
        from sdrdsp import geomag
    except ImportError:
        return None
    return round(geomag.field(lat, lon, alt_m, when)["declination"], 1)


# -- a satellite pass ---------------------------------------------------------


def _range_km(orbit: Any, loc: Any, when: datetime) -> float:
    from .satpass import gmst, observer_ecef

    x, y, z = orbit.teme(when)
    g = gmst(when)
    here = (math.cos(g) * x + math.sin(g) * y, -math.sin(g) * x + math.cos(g) * y, z)
    return math.dist(here, observer_ecef(loc))


def look(orbit: Any, loc: Any, when: datetime) -> tuple[float, float, float, float]:
    """(azimuth, elevation, distance km, speed away km/s) from loc."""
    from .satpass import look_angles

    el, az = look_angles(orbit.teme(when), loc, when)
    half = timedelta(seconds=0.5)
    away = _range_km(orbit, loc, when + half) - _range_km(orbit, loc, when - half)
    return az, el, _range_km(orbit, loc, when), away


def next_pass(orbit: Any, loc: Any, now: datetime) -> Any | None:
    """The pass that runs, or else the next one within PASS_HOURS."""
    from . import satpass

    # It may have risen before: no low orbit stays up for 40 minutes.
    start = now - timedelta(minutes=40)
    end = now + timedelta(hours=PASS_HOURS)
    return next((p for p in satpass.passes(orbit, loc, start, end, 1.0) if p.los > now), None)


def pass_row(name: str, orbit: Any, loc: Any, p: Any) -> dict:
    def az(when: datetime) -> int:
        return round(look(orbit, loc, when)[0]) % 360

    return {
        "name": name,
        "norad": orbit.catnr,
        "aos": p.aos.timestamp(),
        "los": p.los.timestamp(),
        "max_at": p.max_at.timestamp(),
        "max_elevation": p.max_elevation,
        "aos_az": az(p.aos),
        "max_az": az(p.max_at),
        "los_az": az(p.los),
        # Geostationary, or an orbit so high that it is up for hours.
        "slow": p.duration > timedelta(hours=2),
    }


def pass_view(name: str, orbit: Any, loc: Any, now: datetime) -> dict:
    """The pass with a point every few seconds:
    [unix time, azimuth, elevation, distance km, speed away km/s]."""
    p = next_pass(orbit, loc, now)
    if p is None:
        return {"name": name, "norad": orbit.catnr, "track": [],
                "why": f"{name} does not rise here in the next {PASS_HOURS} hours."}  # fmt: skip
    row = pass_row(name, orbit, loc, p)
    start, end = p.aos, p.los
    if row["slow"]:
        start = max(start, now - timedelta(minutes=5))
        end = min(end, start + timedelta(hours=2))
    seconds = (end - start).total_seconds()
    n = min(PASS_POINTS, max(2, math.ceil(seconds / 5) + 1))
    track = []
    for i in range(n):
        when = start + timedelta(seconds=seconds * i / (n - 1))
        az, el, km, away = look(orbit, loc, when)
        track.append([round(when.timestamp(), 1), round(az, 2), round(el, 2),
                      round(km, 1), round(away, 4)])  # fmt: skip
    return {**row, "track": track}


# -- demo ---------------------------------------------------------------------

DEMO_BEARING = 125.0


def demo_yagi(off: float) -> float:
    """dB below the front, `off` degrees beside it: a made-up five-element Yagi."""
    off = abs(angle_diff(off, 0))
    power = 10 ** (-0.3 * (off / 27) ** 2) + 0.004
    power += 10**-1.3 * math.exp(-(((off - 82) / 16) ** 2))
    power += 10**-1.5 * math.exp(-(((off - 180) / 22) ** 2))
    return 10 * math.log10(power / 1.004)


# -- the feature --------------------------------------------------------------


def make_extension(args, config, manager):
    from .extensions import Extension
    from .foxhunt import _home

    settings = getattr(manager, "settings", None)
    folder = Path(settings.data_dir) if settings else boxconf.data_dir()
    sweeps = Sweeps(folder / "pointing")

    class Pointing(Extension):
        name = "pointing"

        def __init__(self):
            self.manager = manager
            self.sweeps = sweeps
            self._lock = threading.Lock()  # one reader of the element sets at a time
            self._ham: tuple[float, dict] = (-math.inf, {})
            self._passes: dict[tuple, tuple[float, dict]] = {}

        def attach(self, m):
            self.manager = m
            m.pointing = self

        def demo(self) -> bool:
            return bool(getattr(getattr(self.manager, "settings", None), "demo", False))

        def home(self) -> dict | None:
            from .trafficmap import DEMO_HOME

            here = _home(getattr(self.manager, "config", None) or config)
            if here is None and self.demo():
                here = {"lat": DEMO_HOME[0], "lon": DEMO_HOME[1]}
            return here

        def place(self, lat: float | None, lon: float | None) -> Any:
            """Where the antenna stands: as given, else the box. None: unknown."""
            from .satpass import Location

            if lat is not None and lon is not None:
                return Location(_num(lat, -90, 90, "lat"), _num(lon, -180, 180, "lon"))
            here = self.home()
            if here is None:
                return None
            conf = getattr(self.manager, "config", None) or config
            raw = (getattr(conf, "sections", None) or {}).get("location")
            alt = 0.0
            with contextlib.suppress(TypeError, ValueError, AttributeError):
                alt = float(raw.get("alt") or 0)
            return Location(here["lat"], here["lon"], alt)

        def known_place(self, lat: float | None, lon: float | None) -> Any:
            here = self.place(lat, lon)
            if here is None:
                raise PointError(NO_PLACE)
            return here

        def orbits(self) -> dict[str, Any]:
            """Satellites the box knows: those on the traffic map, those of the Ham
            info panel, and what another feature offers as manager.satellite_orbits."""
            found = dict(getattr(getattr(self.manager, "traffic_map", None), "orbits", None) or {})
            more = getattr(self.manager, "satellite_orbits", None)
            if callable(more):
                with contextlib.suppress(Exception):
                    found = {**more(), **found}
            if not self.demo():
                found = {**self._ham_orbits(set(found)), **found}
            return dict(sorted(found.items())[:MAX_SATELLITES])

        def _ham_orbits(self, have: set[str]) -> dict[str, Any]:
            from .scheduler import element_source

            ham = (getattr(config, "sections", None) or {}).get("ham")
            names = ham.get("satellites") if isinstance(ham, dict) else None
            names = [str(n) for n in names or [] if str(n) not in have][:MAX_SATELLITES]
            if not names:
                return {}
            with self._lock:
                read, orbits = self._ham
                if time.monotonic() - read > ORBITS_MEMO_S:
                    with contextlib.suppress(Exception):  # sgp4 missing, a bad file
                        orbits = element_source(config).orbits(names)
                    self._ham = time.monotonic(), orbits
                return orbits

        def view(self, lat: float | None, lon: float | None) -> dict:
            now = datetime.now(UTC)
            out: dict[str, Any] = {
                "time": now.timestamp(),
                "home": self.home(),
                "sweeps": self.sweeps.all(),
                "demo": {"bearing": DEMO_BEARING, "pattern": [
                    round(demo_yagi(i * GRID), 1) for i in range(BINS)
                ]} if self.demo() else None,
                "satellites": list(self.orbits()),
                "units": regions.units(getattr(self.manager, "config", None) or config),
            }  # fmt: skip
            here = self.place(lat, lon)
            if here is None:
                return out | {"place": None, "why": NO_PLACE, "declination": None, "sun": None}
            return out | {
                "place": {"lat": here.lat, "lon": here.lon},
                "declination": declination(here.lat, here.lon, here.alt, now),
                "sun": sun(here.lat, here.lon, now),
            }

        def passes(self, lat: float | None, lon: float | None) -> dict:
            here = self.known_place(lat, lon)
            key = round(here.lat, 2), round(here.lon, 2)
            at, seen = self._passes.get(key, (-math.inf, {}))
            if time.monotonic() - at < PASSES_MEMO_S:
                return seen
            now = datetime.now(UTC)
            rows, errors = [], []
            for name, orbit in self.orbits().items():
                try:
                    p = next_pass(orbit, here, now)
                    if p is not None:
                        rows.append(pass_row(name, orbit, here, p))
                except Exception as exc:  # a decayed satellite, bad elements
                    errors.append(f"{name}: {exc}")
            rows.sort(key=lambda r: r["aos"])
            out = {"time": now.timestamp(), "passes": rows, "errors": errors[:5]}
            self._passes = {key: (time.monotonic(), out)}
            return out

        def one_pass(self, sat: str, lat: float | None, lon: float | None) -> dict:
            from .satpass import SatError, find

            here = self.known_place(lat, lon)
            orbits = self.orbits()
            name = sat if sat in orbits else None
            if name is None:
                orbit = find(list(orbits.values()), sat)
                name = next((n for n, o in orbits.items() if o is orbit), None)
            if name is None:
                known = ", ".join(orbits) or "none yet"
                raise PointError(
                    f"The box has no orbit for {sat[:40]!r} (known: {known}). "
                    "Add it to map: satellites: in the stations file."
                )
            now = datetime.now(UTC)
            try:
                return {"time": now.timestamp(), **pass_view(name, orbits[name], here, now)}
            except SatError as exc:
                raise PointError(str(exc)) from None

        def aims(self) -> dict:
            """Directions from the box itself; each part only when it is there."""
            from . import hamlocal, reach3d

            out: dict[str, Any] = {"stations": [], "weak": None, "skyline": None}
            with contextlib.suppress(Exception):  # no directory, an unreadable file
                near = hamlocal.nearby(args, self.manager, time.time())
                out["stations"] = [
                    {k: r[k] for k in ("name", "freq", "mode", "km", "bearing")}
                    for r in [*near.get("beacons", []), *near["sites"]]
                ]
            reception = getattr(self.manager, "reception", None)
            if reception is not None:
                with contextlib.suppress(Exception):  # nothing collected yet
                    got = reception.answer(30)
                    out["skyline"] = got["skyline"]
                    out["weak"] = reach3d.best_aim(got["sectors"], 60.0)
            return out

        def routes(self, app):
            from fastapi import Body, HTTPException
            from fastapi.responses import FileResponse, Response

            from .web import STATIC

            def guard(fn, *a, missing: int = 400):
                try:
                    return fn(*a)
                except PointError as exc:
                    raise HTTPException(missing, str(exc)) from None

            @app.get("/point", include_in_schema=False)
            def point_page():
                return FileResponse(STATIC / "point.html")

            @app.get("/api/point")
            def point(lat: float | None = None, lon: float | None = None):
                return guard(self.view, lat, lon)

            @app.get("/api/point/aims")
            def point_aims():
                return self.aims()

            @app.get("/api/point/passes")
            def point_passes(lat: float | None = None, lon: float | None = None):
                return guard(self.passes, lat, lon)

            @app.get("/api/point/pass")
            def point_pass(sat: str, lat: float | None = None, lon: float | None = None):
                return guard(self.one_pass, sat, lat, lon)

            @app.post("/api/point/sweep")
            def point_sweep(body: dict = Body(...)):  # noqa: B008
                return self.sweeps.save(guard(clean_sweep, body, time.time()))

            @app.get("/api/point/sweep/{sid}.csv")
            def point_sweep_csv(sid: str):
                return Response(
                    sweep_csv(guard(self.sweeps.load, sid, missing=404)),
                    media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="sweep-{sid}.csv"'},
                )

            @app.get("/api/point/sweep/{sid}")
            def point_sweep_get(sid: str):
                return guard(self.sweeps.load, sid, missing=404)

            @app.delete("/api/point/sweep/{sid}")
            def point_sweep_delete(sid: str):
                if not guard(self.sweeps.delete, sid, missing=404):
                    raise HTTPException(404, "no such sweep")
                return {"deleted": sid}

    return Pointing()


# -- the command --------------------------------------------------------------


def describe(sweep: dict) -> list[str]:
    """A sweep in sentences, for the terminal."""
    r = sweep["result"]
    out = [f"{sweep['freq'] / 1e6:.4f} MHz, {r['directions']} directions"]
    if not r["ok"]:
        return [*out, r["why"], *r.get("notes", [])]
    out.append(f"Signal at {r['bearing']:.0f}° ({compass(r['bearing'])}), ±{r['accuracy']:.0f}°")
    if "beam" in r:
        out.append(f"Beam {r['beam']}° wide (3 dB down)")
    if "front_back_db" in r:
        least = "at least " if r["front_back_least"] else ""
        out.append(f"Front to back {least}{r['front_back_db']:g} dB")
    out += [f"Also at {x['bearing']}°, {x['db']:g} dB" for x in r["lobes"]]
    return out + r["notes"]


def _print_pass(got: dict, out) -> None:
    if not got["track"]:
        out.write(got["why"] + "\n")
        return
    out.write(f"{got['name']}: highest {got['max_elevation']:g}°\n")
    out.write(f"{'time':<10}{'azimuth':>8}{'elevation':>11}{'km':>8}{'at 145 MHz':>13}\n")
    step = max(1, math.ceil(len(got["track"]) / 30))
    for t, az, el, km, away in got["track"][::step]:
        shift = -away / C_KM_S * 145e6
        out.write(
            f"{datetime.fromtimestamp(t).astimezone():%H:%M:%S}  {az:7.0f}°{el:10.0f}°"
            f"{km:8.0f}{shift:+10.0f} Hz\n"
        )


def cmd_pointing(args, out) -> int:
    from . import config as cfg
    from .commands import location_of
    from .satpass import Location, SatError

    sweeps = Sweeps(Path(args.dir) if args.dir else boxconf.data_dir() / "pointing")
    if args.action == "list":
        rows = sweeps.all()
        if args.json:
            out.write(json.dumps(rows) + "\n")
            return 0
        if not rows:
            out.write("No sweeps yet (dashboard: Point).\n")
            return 1
        for s in rows:
            r = s["result"]
            found = f"{r['bearing']:5.0f}° ±{r['accuracy']:.0f}°" if r["ok"] else "no bearing"
            out.write(f"{s['id']}  {s['freq'] / 1e6:11.4f} MHz  {found:<12} {s.get('name', '')}\n")
        return 0
    if not args.what:
        out.write(f"error: {args.action} needs {'an ID' if args.action == 'show' else 'a name'}\n")
        return 2
    if args.action == "show":
        try:
            sweep = sweeps.load(args.what)
        except PointError as exc:
            out.write(f"error: {exc} (sdrbox pointing list)\n")
            return 1
        out.write((json.dumps(sweep) if args.json else "\n".join(describe(sweep))) + "\n")
        return 0
    from .scheduler import element_source

    conf = cfg.load(args.config)
    home = location_of(conf.sections)
    if home is None:
        out.write("error: no location: in the stations file\n")
        return 2
    source = element_source(conf)
    try:
        orbit = source.orbits([args.what]).get(args.what)
        if orbit is None:
            why = source.errors[-1] if source.errors else "not in the element file"
            out.write(f"error: no orbit for {args.what} ({why})\n")
            return 1
        got = pass_view(args.what, orbit, Location(home[0], home[1]), datetime.now(UTC))
    except (SatError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    if args.json:
        out.write(json.dumps(got) + "\n")
    else:
        _print_pass(got, out)
    return 0 if got["track"] else 1


def add_commands(sub) -> None:
    p = sub.add_parser(
        "pointing", help="a hand-held directional antenna: saved sweeps, where a satellite passes"
    )
    p.add_argument(
        "action",
        choices=("list", "show", "pass"),
        help="list sweeps, show ID, or pass SATELLITE: azimuth and elevation of the next pass",
    )
    p.add_argument("what", nargs="?", help="with show: the sweep; with pass: the satellite")
    p.add_argument("--json", action="store_true")
    p.add_argument("--dir", help="sweeps folder (default: pointing in the data folder)")
    p.set_defaults(func=cmd_pointing)
