"""Fox hunt: find a hidden transmitter from the dashboard (docs/tracks.md).

The live meter runs in the page: it opens the live spectrum of a free radio
(/api/spectrum/stream) and measures the power in a channel around the fox's
frequency, with a peak marker, the noise floor of the last minute and an
optional beep whose pitch rises with the level (the same scale as
`sdrdsp gadget fox`, which does it on a radio from the command line).

This module keeps the *readings* of a hunt: each time the hunter presses
"Mark", the level, the floor, the bearing the antenna pointed to and the
place it was taken (typed, the phone's position, or the box's own) go into
<data dir>/fox/<hunt>.jsonl. From the readings it works out:

    estimate   where the bearing lines cross (least squares over the angles,
               two or more bearings from different places; one taken nearby or
               known better counts for more), with the area it lies in 95 % of
               the time, the spread of the lines around it, a warning when
               the crossing lies behind the antennas, the bearings that do not
               fit the others (left out) and where the next one would help most
    strongest  the reading with the highest level over its floor

and it puts next to them what the rest of the box saw near that frequency:
signal-hunter catches, decoded senders (tracks.py) and TDOA fixes.

    GET  /api/fox?hunt=NAME                       readings, estimate, related
    GET  /api/fox/layer?hunt=NAME                 bearings and estimate for the map (204: none)
    POST /api/fox/reading {hunt, freq, radio, bandwidth_hz, level, floor, peak, bearing, accuracy,
                           lat, lon, note, id, time}   a known id is not saved twice
    POST /api/fox/forget  {hunt, index}           drop one reading (index) or the hunt
    POST /api/fox/bearing {hunt, freq}            a reading from the direction finder
    POST /api/fox/auto    {hunt, freq, on}        ... one every few seconds (dirfinder.py)
    GET  /api/fox/export?hunt=NAME&format=geojson|csv

Receive-only: nothing here transmits.
"""

from __future__ import annotations

import csv
import io
import itertools
import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Any

from . import boxconf, dirfinder, positions

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,39}$")
MAX_READINGS = 2000
NEAR_HZ = 100e3  # "near the fox's frequency" for catches, decodes, fixes
# Degrees either side (one sigma) a bearing is taken to be off when it says nothing:
# a Yagi turned by hand to the loudest direction.
HAND_DEG = 8.0
NEAR_M = 30.0  # closer than this a bearing's line counts as if taken from here
CONFIDENCE_95 = 5.991  # chi-square, two dimensions
ODD = 3.0  # a bearing off by more than so many times its accuracy does not fit
MIN_BASELINE_M = 1.0  # ignore repeated locations, including rounding jitter
MAX_PAIRS = 400  # crossings of two lines tried as a start
READING_ID = re.compile(r"^[A-Za-z0-9-]{8,40}$")
KEPT_S = 30 * 86400  # a phone may bring a reading this much later
EARTH_M = 6371008.8


class FoxError(ValueError):
    pass


class EmptyReading(FoxError):
    """A reading with nothing to keep: no level, bearing, place or note."""


def _num(v: Any, lo: float | None = None, hi: float | None = None) -> float | None:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise FoxError(f"not a number: {v!r}") from None
    if not math.isfinite(x) or (lo is not None and x < lo) or (hi is not None and x > hi):
        raise FoxError(f"out of range: {v!r}")
    return x


def clean(r: dict, now: float | None = None) -> dict:
    """A reading as stored: known keys only, numbers checked."""
    now = time.time() if now is None else now
    out: dict[str, Any] = {"time": _num(r.get("time")) or now}
    if r.get("id"):  # from a phone, which may send it again when an answer was lost
        if not READING_ID.match(str(r["id"])):
            raise FoxError("id: 8 to 40 letters, digits or -")
        out["id"] = str(r["id"])
        if not now - KEPT_S < out["time"] <= now + 60:
            out["time"] = now
    freq = _num(r.get("freq"), 1e3, 7e9)
    if freq is None:
        raise FoxError("a reading needs the fox's frequency (Hz)")
    out["freq"] = round(freq)
    bandwidth = _num(r.get("bandwidth_hz"), 1, 1e6)
    if bandwidth is not None:
        out["bandwidth_hz"] = round(bandwidth)
    for k in ("level", "floor", "peak"):
        x = _num(r.get(k), -250, 100)
        if x is not None:
            out[k] = round(x, 1)
    b = _num(r.get("bearing"), -360, 720)
    if b is not None:
        out["bearing"] = round(b % 360, 1) % 360
        accuracy = _num(r.get("accuracy"), 0.5, 90)
        if accuracy is not None:
            out["accuracy"] = round(accuracy, 1)
    lat, lon = _num(r.get("lat"), -90, 90), _num(r.get("lon"), -180, 180)
    if (lat is None) != (lon is None):
        raise FoxError("give both lat and lon, or neither")
    if lat is not None:
        out["lat"], out["lon"] = round(lat, 6), round(lon, 6)
        if r.get("where") in ("typed", "phone", "box", "map", "finder"):
            out["where"] = r["where"]
    for k in ("note", "radio"):
        v = r.get(k)
        if v:
            out[k] = str(v)[:200]
    if not any(k in out for k in ("level", "floor", "peak", "bearing", "lat", "note")):
        raise EmptyReading(
            "nothing to mark: start the meter for a level, or type a bearing, a position or a note"
        )
    return out


# -- geometry ----------------------------------------------------------------


def _enu(lat0: float, lon0: float, lat: float, lon: float) -> tuple[float, float]:
    x = math.radians(lon - lon0) * EARTH_M * math.cos(math.radians(lat0))
    y = math.radians(lat - lat0) * EARTH_M
    return x, y


def _ll(lat0: float, lon0: float, x: float, y: float) -> tuple[float, float]:
    lat = lat0 + math.degrees(y / EARTH_M)
    lon = lon0 + math.degrees(x / (EARTH_M * math.cos(math.radians(lat0))))
    return lat, lon


def _crossing(pts: list[tuple], weights: list[float]) -> tuple[float, float, tuple] | None:
    """The point with the least weighted squared distance to all lines, and the
    normal matrix it comes from. None when the lines give no point."""
    a11 = a12 = a22 = b1 = b2 = 0.0  # sum of w (I - d d^T)
    for (x, y, dx, dy, _), w in zip(pts, weights, strict=True):
        m11, m12, m22 = w * (1 - dx * dx), -w * dx * dy, w * (1 - dy * dy)
        a11 += m11
        a12 += m12
        a22 += m22
        b1 += m11 * x + m12 * y
        b2 += m12 * x + m22 * y
    det = a11 * a22 - a12 * a12
    if det <= 1e-9 * (a11 + a22) ** 2:
        return None
    return (a22 * b1 - a12 * b2) / det, (a11 * b2 - a12 * b1) / det, (a11, a12, a22, det)


def _ellipse(normal: tuple, scale: float) -> dict:
    """The area the crossing lies in 95 % of the time: half axes and the
    direction of the long one."""
    a11, a12, a22, det = normal
    xx, xy, yy = scale * a22 / det, -scale * a12 / det, scale * a11 / det
    mean, half = (xx + yy) / 2, math.hypot((xx - yy) / 2, xy)
    # East is x and north is y: a bearing counts from north, clockwise.
    along = math.degrees(math.atan2(2 * xy, yy - xx)) / 2
    return {
        "a_m": round(math.sqrt(CONFIDENCE_95 * (mean + half))),
        "b_m": round(math.sqrt(CONFIDENCE_95 * max(0.0, mean - half))),
        "bearing": round(along % 180, 1),
    }


def _off(pt: tuple, x: float, y: float) -> float:
    """How far a bearing is from pointing at (x, y), in units of its accuracy."""
    px, py, dx, dy, off = pt
    rx, ry = x - px, y - py
    if math.hypot(rx, ry) < NEAR_M:
        return 0.0
    return abs(math.atan2(rx * dy - ry * dx, rx * dx + ry * dy)) / off


def _solve(pts: list[tuple]) -> tuple[float, float, tuple | None, list[float]] | None:
    """The crossing with the least squared angles to all lines: x, y, the normal
    matrix and the weights."""
    found = _crossing(pts, [1.0] * len(pts))
    if found is None:
        return None
    normal, weights = None, [1.0] * len(pts)
    for _ in range(20):  # the weights need the distances, which need the crossing
        ex, ey, _m = found
        weights = [
            (off * max(NEAR_M, math.hypot(ex - x, ey - y))) ** -2 for x, y, _dx, _dy, off in pts
        ]
        better = _crossing(pts, weights)
        if better is None:
            break
        found, normal = better, better[2]
        if math.hypot(found[0] - ex, found[1] - ey) < 0.1:
            break
    return found[0], found[1], normal, weights


def _fitting(pts: list[tuple]) -> list[int]:
    """The lines that agree with each other, by position in pts.

    One bearing taken from a reflection would pull the least squares away from all
    the others. So every crossing of two lines is tried, and the one kept to which
    most lines point: a line that is far off costs no more than one that is just
    out (the truncated squares of robust statistics). All lines, when no clear
    majority fits: then nobody can say which one is wrong."""
    everyone = list(range(len(pts)))
    if len(pts) < 4:
        return everyone
    pairs = list(itertools.combinations(everyone, 2))
    pairs = pairs[:: math.ceil(len(pairs) / MAX_PAIRS)]
    best, fit = math.inf, everyone
    for i, j in pairs:
        (xi, yi, ui, vi, _), (xj, yj, uj, vj, _) = pts[i], pts[j]
        if math.hypot(xj - xi, yj - yi) < MIN_BASELINE_M:
            continue
        cross = ui * vj - vi * uj
        if abs(cross) < math.sin(math.radians(5)):
            continue
        along = ((xj - xi) * vj - (yj - yi) * uj) / cross
        x, y = xi + along * ui, yi + along * vi
        off = [_off(p, x, y) for p in pts]
        cost = sum(min(o, ODD) ** 2 for o in off)
        if cost < best:
            best, fit = cost, [k for k, o in enumerate(off) if o < ODD]
    for _ in range(5):  # with all that fit the place is better known, and may fit more
        got = _solve([pts[k] for k in fit])
        if got is None:
            return everyone
        now = [k for k in everyone if _off(pts[k], got[0], got[1]) < ODD]
        if now == fit:
            break
        fit = now
    return fit if len(fit) >= 3 and len(fit) > len(pts) / 2 else everyone


def _next_place(
    pts: list[tuple], x: float, y: float, normal: tuple, scale: float
) -> tuple[float, float, dict] | None:
    """Where one more bearing makes the area smallest: beside its long side, on the
    side of the last place and half as far from the crossing. None when little is
    to be won."""
    px, py, *_rest = pts[-1]
    now = _ellipse(normal, scale)
    far = max(4 * NEAR_M, math.hypot(px - x, py - y) / 2)
    across = math.radians(now["bearing"] + 90)
    dx, dy = math.sin(across), math.cos(across)
    if (px - x) * dx + (py - y) * dy < 0:
        dx, dy = -dx, -dy
    w = (math.radians(HAND_DEG) * far) ** -2
    a11, a12, a22, _det = normal
    a11, a12, a22 = a11 + w * (1 - dx * dx), a12 - w * dx * dy, a22 + w * (1 - dy * dy)
    then = _ellipse((a11, a12, a22, a11 * a22 - a12 * a12), scale)
    if now["a_m"] < 2 * NEAR_M or then["a_m"] > 0.7 * now["a_m"]:
        return None
    return x + far * dx, y + far * dy, then


def estimate(readings: list[dict]) -> dict | None:
    """Where the bearing lines cross, or None with fewer than two usable lines.

    Each reading with a place and a bearing is a line. A bearing is off by an
    angle, so its line is off by more the further it goes: the estimate has the
    least squared angles to all lines, each against the reading's `accuracy`.
    Lines that do not fit the majority are left out and listed as `doubtful`.
    Nearly parallel lines give no crossing.
    """
    lines = [
        (r.get("index", i), r) for i, r in enumerate(readings) if "bearing" in r and "lat" in r
    ]
    lines = lines[-200:]
    if len(lines) < 2:
        return None
    if len({r["freq"] for _, r in lines if "freq" in r}) > 1:
        return {"ok": False, "why": "different frequencies: use a separate hunt for each channel"}
    lat0 = sum(r["lat"] for _, r in lines) / len(lines)
    lon0 = sum(r["lon"] for _, r in lines) / len(lines)
    pts = []
    for _, r in lines:
        x, y = _enu(lat0, lon0, r["lat"], r["lon"])
        b = math.radians(r["bearing"])
        off = math.radians(r.get("accuracy", HAND_DEG))
        pts.append((x, y, math.sin(b), math.cos(b), off))
    fit = _fitting(pts)
    doubtful = [lines[k][0] for k in range(len(pts)) if k not in set(fit)]
    pts = [pts[k] for k in fit]
    spread_dirs = max(
        (
            abs(dx1 * dy2 - dy1 * dx2)
            for (x1, y1, dx1, dy1, _), (x2, y2, dx2, dy2, _) in itertools.combinations(pts, 2)
            if math.hypot(x1 - x2, y1 - y2) >= MIN_BASELINE_M
        ),
        default=None,
    )
    if spread_dirs is None:
        return {"ok": False, "why": "one site: take another bearing from a different place"}
    solved = _solve(pts)
    if solved is None or spread_dirs < math.sin(math.radians(5)):
        return {
            "ok": False,
            "why": "the bearings are (nearly) parallel: take one from another side",
        }
    ex, ey, normal, weights = solved
    resid, behind = [], 0
    for x, y, dx, dy, _ in pts:
        rx, ry = ex - x, ey - y
        along = rx * dx + ry * dy
        resid.append(abs(rx * dy - ry * dx))
        if along < 0:
            behind += 1
    lat, lon = _ll(lat0, lon0, ex, ey)
    spread = math.sqrt(sum(r * r for r in resid) / len(resid))
    out = {
        "ok": True,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "lines": len(pts),
        "spread_m": round(spread),
        "behind": behind,
        "doubtful": doubtful,
    }
    if normal is not None:
        # Lines that disagree by more than they claim make the area larger.
        misfit = sum(w * r * r for w, r in zip(weights, resid, strict=True))
        scale = max(1.0, misfit / max(1, len(pts) - 2))
        out["ellipse"] = _ellipse(normal, scale)
        if not behind and (place := _next_place(pts, ex, ey, normal, scale)):
            to = _ll(lat0, lon0, place[0], place[1])
            out["next"] = {
                "lat": round(to[0], 6),
                "lon": round(to[1], 6),
                "a_m": place[2]["a_m"],
                "b_m": place[2]["b_m"],
            }
    if behind:
        out["why"] = (
            f"{behind} of the bearings point away from the crossing: check them"
            " (a reflection, or the back lobe of the antenna)"
        )
    elif doubtful:
        n = len(doubtful)
        out["why"] = (
            f"{n} of the bearings {'does' if n == 1 else 'do'} not fit the others and"
            f" {'was' if n == 1 else 'were'} left out: a reflection, or a side of the antenna"
        )
    elif len(pts) > 2 and any(_off(p, ex, ey) > ODD for p in pts):
        out["why"] = (
            "the bearings disagree by more than they claim, and nothing says which is wrong:"
            " take one more"
        )
    return out


def strongest(readings: list[dict]) -> dict | None:
    best = None
    for i, r in enumerate(readings):
        if "level" not in r:
            continue
        rise = r["level"] - r.get("floor", r["level"])
        if best is None or (rise, r["level"]) > best[0]:
            best = ((rise, r["level"]), i, r)
    if best is None:
        return None
    return {"index": best[1], "rise_db": round(best[0][0], 1), **best[2]}


def summary(readings: list[dict], home: dict | None = None) -> dict:
    est = estimate(readings)
    out = {"estimate": est, "strongest": strongest(readings)}
    if est and est.get("ok"):
        for r in readings:
            if "lat" in r:
                r["to_estimate_m"] = round(
                    1000 * positions.distance_km((r["lat"], r["lon"]), (est["lat"], est["lon"]))
                )
        if home:
            out["from_box"] = {
                "km": round(
                    positions.distance_km((home["lat"], home["lon"]), (est["lat"], est["lon"])), 2
                ),
                "bearing": round(
                    positions.bearing_deg((home["lat"], home["lon"]), (est["lat"], est["lon"]))
                ),
            }
    return out


# -- storage -----------------------------------------------------------------


class Hunts:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self._lock = threading.Lock()

    def _path(self, hunt: str) -> Path:
        if not NAME.match(hunt or ""):
            raise FoxError("hunt names: letters, digits, . _ - (up to 40)")
        return self.folder / f"{hunt}.jsonl"

    def check(self, hunt: str) -> None:
        self._path(hunt)

    def names(self) -> list[dict]:
        out = []
        for p in sorted(self.folder.glob("*.jsonl")):
            try:
                n = sum(1 for ln in p.read_text().splitlines() if ln.strip())
                out.append({"name": p.stem, "readings": n, "changed": p.stat().st_mtime})
            except OSError:
                continue
        out.sort(key=lambda h: -h["changed"])
        return out

    def read(self, hunt: str) -> list[dict]:
        p = self._path(hunt)
        out = []
        try:
            for ln in p.read_text().splitlines():
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    out.append(r)
        except OSError:
            return []
        return out[-MAX_READINGS:]

    def add(self, hunt: str, reading: dict) -> dict:
        p = self._path(hunt)
        r = clean(reading)
        with self._lock:
            if "id" in r:
                again = next((x for x in self.read(hunt)[-200:] if x.get("id") == r["id"]), None)
                if again is not None:
                    return again
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a") as fh:
                fh.write(json.dumps(r, sort_keys=True) + "\n")
        return r

    def forget(self, hunt: str, index: int | None) -> int:
        p = self._path(hunt)
        with self._lock:
            if index is None:
                try:
                    p.unlink()
                except FileNotFoundError:
                    return 0
                return 1
            rows = self.read(hunt)
            if not 0 <= index < len(rows):
                raise FoxError("no such reading")
            del rows[index]
            p.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
            return 1


def geojson(hunt: str, readings: list[dict], est: dict | None) -> dict:
    feats = []
    for i, r in enumerate(readings):
        if "lat" not in r:
            continue
        feats.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                "properties": {
                    "hunt": hunt,
                    "reading": i,
                    **{k: v for k, v in r.items() if k not in ("lat", "lon")},
                },
            }
        )
    if est and est.get("ok"):
        feats.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [est["lon"], est["lat"]]},
                "properties": {
                    "hunt": hunt,
                    "estimate": True,
                    **{k: est[k] for k in ("spread_m", "ellipse") if k in est},
                },
            }
        )
    return {"type": "FeatureCollection", "features": feats}


def to_csv(readings: list[dict]) -> str:
    cols = [
        "time",
        "freq",
        "level",
        "floor",
        "peak",
        "bearing",
        "lat",
        "lon",
        "where",
        "radio",
        "note",
        "bandwidth_hz",
        "accuracy",
    ]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in readings:
        row = []
        for c in cols:
            v = r.get(c, "")
            if isinstance(v, str) and v[:1] in ("=", "+", "-", "@"):
                v = "'" + v  # notes come from the page: no formulas in a spreadsheet
            row.append(v)
        w.writerow(row)
    return buf.getvalue()


def _epoch(value: Any) -> float:
    """The time of a TDOA fix, which its log keeps as text; 0 when it has none."""
    from .store import parse_time

    try:
        return parse_time(value) or 0.0
    except ValueError:
        return 0.0


def related(
    freq: float, since: float, catches: list[dict], tracks: list[dict], fixes: list[dict]
) -> dict:
    """What else the box saw near the fox's frequency since the hunt began."""
    near_c = [
        c
        for c in catches
        if c.get("time", 0) >= since and c.get("freq") and abs(c["freq"] - freq) <= NEAR_HZ
    ][:20]
    near_t = [t for t in tracks if t.get("freq") and abs(t["freq"] - freq) <= NEAR_HZ][:20]
    near_f = [
        f
        for f in ({**f, "time": _epoch(f.get("time"))} for f in fixes)
        if f["time"] >= since and (not f.get("frequency") or abs(f["frequency"] - freq) <= NEAR_HZ)
    ][-20:]
    return {"catches": near_c, "decodes": near_t, "tdoa": near_f}


def _home(config) -> dict | None:
    from . import location

    loc = location.merged(getattr(config, "sections", {}) or {}).get("location")
    if isinstance(loc, dict):
        try:
            return {"lat": float(loc["lat"]), "lon": float(loc["lon"])}
        except (KeyError, TypeError, ValueError):
            return None
    return None


def _decodes_with_freq(store, since: float) -> list[dict]:
    """Senders whose decodes carry a frequency (rtl_433, acarsdec), latest first."""
    from .tracks import freq_of

    out: dict[tuple, dict] = {}
    for kind in ("ism", "acars", "pager", "other"):
        for ts, station, ident, label, raw in store.rows(kind, since, 50_000):
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            f = freq_of(data)
            if f is None:
                continue
            out[(kind, ident)] = {
                "kind": kind,
                "ident": ident,
                "label": label,
                "freq": f,
                "last": ts,
                "station": station,
            }
    return sorted(out.values(), key=lambda t: -t["last"])


def make_extension(args, config, manager):
    from .extensions import Extension

    settings = getattr(manager, "settings", None)
    folder = Path(settings.data_dir) / "fox" if settings else boxconf.data_dir() / "fox"
    hunts = Hunts(folder)

    class FoxHunt(Extension):
        name = "foxhunt"
        script = "fox.js"
        page = "track"

        def __init__(self):
            self.manager = manager
            self.hunts = hunts
            self._finder_lock = threading.Lock()  # one reader of the unit at a time
            self._auto: dirfinder.Auto | None = None
            self._auto_hunt = ""

        def attach(self, m):
            self.manager = m

        def _hunt_dir(self) -> Path:
            if getattr(args, "hunt_dir", None):
                return Path(args.hunt_dir)
            s = getattr(self.manager, "settings", None)
            return Path(s.data_dir) / "hunt" if s else boxconf.data_dir() / "hunt"

        def stop(self):
            if self._auto:
                self._auto.stop()

        def finder(self) -> dirfinder.Finder | None:
            conf = getattr(self.manager, "config", None) or config
            sections = getattr(conf, "sections", None) or {}
            try:
                return dirfinder.parse(sections.get(dirfinder.SECTION))
            except ValueError:
                return None  # `sdrbox check` names it

        def bearing(self, freq: float, stop: threading.Event | None = None) -> dict:
            finder = self.finder()
            if finder is None:
                raise dirfinder.FinderError("No direction_finder: in the stations file.")
            if not self._finder_lock.acquire(blocking=False):
                raise dirfinder.FinderError("The direction finder is being read.")
            try:
                return dirfinder.take(finder, freq, _home(config), stop=stop)
            finally:
                self._finder_lock.release()

        def auto(self, hunt: str, freq: float, on: bool) -> None:
            if self._auto:
                self._auto.stop()
            if not on:
                return
            if self.finder() is None:
                raise dirfinder.FinderError("No direction_finder: in the stations file.")
            hunts.check(hunt)
            clean({"freq": freq, "bearing": 0})
            self._auto_hunt = hunt
            self._auto = dirfinder.Auto(
                lambda stop: self.bearing(freq, stop), lambda r: hunts.add(hunt, r)
            )

        def finder_state(self) -> dict | None:
            finder = self.finder()
            if finder is None:
                return None
            auto = {**self._auto.state(), "hunt": self._auto_hunt} if self._auto else {"on": False}
            return {"name": finder.name, "auto": auto}

        def view(self, hunt: str | None) -> dict:
            names = hunts.names()
            if not hunt:
                hunt = names[0]["name"] if names else "fox"
            readings = hunts.read(hunt)
            home = _home(config)
            out = {
                "hunt": hunt,
                "hunts": names,
                "readings": readings,
                "home": home,
                "finder": self.finder_state(),
                **summary(readings, home),
            }
            if readings:
                freq = readings[-1]["freq"]
                since = readings[0]["time"] - 600
                from . import tdoa
                from .tracks import read_catches

                store = getattr(self.manager, "message_store", None)
                decodes = _decodes_with_freq(store, since) if store is not None else []
                fixes_path = Path(getattr(args, "tdoa_fixes", None) or tdoa.DEFAULT_FIXES)
                out["related"] = related(
                    freq,
                    since,
                    read_catches(self._hunt_dir()),
                    decodes,
                    tdoa.read_fixes(fixes_path, 200),
                )
            return out

        def layer(self, hunt: str | None) -> dict | None:
            """What the map draws: the readings with a bearing and a place."""
            names = hunts.names()
            hunt = hunt or (names[0]["name"] if names else None)
            if not hunt:
                return None
            lines = [
                {"index": i, **r}
                for i, r in enumerate(hunts.read(hunt))
                if "bearing" in r and "lat" in r
            ][-200:]
            if not lines:
                return None
            return {
                "hunt": hunt,
                "hunts": [n["name"] for n in names[:50]],
                "bearings": lines,
                "estimate": estimate(lines),
                "hand_deg": HAND_DEG,
            }

        def routes(self, app):
            from fastapi import Body, HTTPException
            from fastapi.responses import JSONResponse, Response

            def guard(fn, *a):
                try:
                    return fn(*a)
                except EmptyReading as exc:
                    raise HTTPException(422, str(exc)) from None
                except FoxError as exc:
                    raise HTTPException(400, str(exc)) from None
                except dirfinder.FinderError as exc:
                    raise HTTPException(409, str(exc)) from None

            def fox_freq(body):
                freq = guard(_num, body.get("freq"), 1e3, 7e9)
                if freq is None:
                    raise HTTPException(400, "give the fox's frequency (Hz)")
                return freq

            @app.get("/api/fox")
            def fox(hunt: str | None = None):
                return guard(self.view, hunt)

            @app.get("/api/fox/layer")
            def fox_layer(hunt: str | None = None):
                found = guard(self.layer, hunt)
                return found if found else Response(status_code=204)

            @app.post("/api/fox/reading")
            def fox_reading(body: dict = Body(...)):  # noqa: B008
                hunt = str(body.get("hunt") or "fox")
                r = guard(hunts.add, hunt, body)
                return {"saved": r, **guard(self.view, hunt)}

            @app.post("/api/fox/bearing")
            def fox_bearing(body: dict = Body(...)):  # noqa: B008
                hunt = str(body.get("hunt") or "fox")
                guard(hunts.check, hunt)
                r = guard(hunts.add, hunt, guard(self.bearing, fox_freq(body)))
                return {"saved": r, **guard(self.view, hunt)}

            @app.post("/api/fox/auto")
            def fox_auto(body: dict = Body(...)):  # noqa: B008
                hunt, on = str(body.get("hunt") or "fox"), body.get("on")
                if not isinstance(on, bool):
                    raise HTTPException(400, "on: true or false")
                guard(self.auto, hunt, fox_freq(body) if on else 0.0, on)
                return guard(self.view, hunt)

            @app.post("/api/fox/forget")
            def fox_forget(body: dict = Body(...)):  # noqa: B008
                idx = body.get("index")
                if idx is not None and type(idx) is not int:
                    raise HTTPException(400, "index: the number of a reading")
                hunt = str(body.get("hunt") or "")
                n = guard(hunts.forget, hunt, idx)
                return {"forgotten": n, **guard(self.view, None if idx is None else hunt)}

            @app.get("/api/fox/export")
            def fox_export(hunt: str, format: str = "geojson"):
                readings = guard(hunts.read, hunt)
                if format == "csv":
                    return Response(
                        to_csv(readings),
                        media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="fox-{hunt}.csv"'},
                    )
                if format != "geojson":
                    raise HTTPException(400, "format: geojson or csv")
                return JSONResponse(
                    geojson(hunt, readings, estimate(readings)),
                    headers={"Content-Disposition": f'attachment; filename="fox-{hunt}.geojson"'},
                )

    return FoxHunt()
