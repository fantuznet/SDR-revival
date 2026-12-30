"""Pointing: a directional antenna turned by hand, a Yagi for example (docs/pointing.md).

The dashboard's Point page (/point, made for a phone outdoors) shows a large
level meter with a tone, and a compass rose for the direction the antenna
points to: typed, tapped on the rose or taken from the phone's compass. The
meter reads the live spectrum of a free radio, as the Fox hunt panel's does.

This module has the parts that need the box:

    a sweep     the level against the bearing while the antenna turns once
                around. `analyse` makes the polar pattern of it, and from that
                the bearing of the signal (the direction around which the
                pattern mirrors best: a Yagi is the same on both sides), how
                sure it is, the width of the beam and the ratio of front to
                back. A phone's gyroscope, sent along, takes out what the metal
                around it does to its compass. Sweeps are kept, the newest KEEP.
    checks      the antenna pointed at something whose direction is known, and
                what was read: how far this setup is off, and how sure it is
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
                           name, radio, gain, bandwidth_hz, lat, lon, by, signal, hot, key, time}
                                           a sample may go on with the angle of the
                                           phone's gyroscope and its compass's bearing
    GET, DELETE /api/point/sweep/ID        one sweep; ID.csv: its samples as a table
    POST /api/point/check {true, measured, correction, by, label, freq, key, time}
    DELETE /api/point/check/ID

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
import re
import statistics
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import boxconf, fileio, regions, weathersats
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
MIRROR_DEG = 90  # the two sides of the main lobe are compared this far out
MIRROR_DB = 12.0  # ... and this far down: below it reflections decide
MIRROR_SHIFT = 30  # the strongest direction may be this far from the middle
FADING_DEG = 12.0  # reflections change the level over about so many degrees
SPREAD = 2.5  # the best mirror is partly luck: simulated sweeps are off by this much more
HAND_DEG = 5.0  # how well a hand, a compass and an eye line up an antenna
VISIT_S = 10.0  # back at a direction after this long: the same signal, measured again
STEADY_DEG = 3.0  # ... when a gyroscope and a whole turn have straightened the compass
WHOLE_TURN = 330  # degrees that count as once around
PULSE_S = 1.5  # a signal that comes and goes is back within twice this
FAST_DEG_S = 15.0  # turned faster than this, the level lags behind the antenna
ID_RE = re.compile(r"^\d{8}-\d{6}(-\d{1,3})?$")
PASS_HOURS = 24
PASS_POINTS = 400
MAX_SATELLITES = 80
PASSES_MEMO_S = 60.0
ORBITS_MEMO_S = 600.0
C_KM_S = 299792.458
KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,40}$")  # a phone's own name for what it sends
KEPT_S = 30 * 86400  # a phone may bring a sweep this much later
KEEP_CHECKS = 200
CHECKS_USED = 20  # the newest ones say how well it points now
WAYS = ("compass-top", "compass-camera", "hand")  # how a direction was read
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


def _without_noise(curve: list[float | None], noise: float | None) -> list[float | None]:
    """The signal alone: the noise adds to weak directions and flattens them."""
    if noise is None:
        return curve
    least = 10 ** ((noise - 3) / 10)
    n = 10 ** (noise / 10)
    return [None if v is None else 10 * math.log10(max(least, 10 ** (v / 10) - n)) for v in curve]


def _centre(curve: list[float | None], peak: int) -> tuple[float, float] | None:
    """(direction of the main lobe, how far it may be off: one sigma).

    A Yagi is the same to its left and to its right, so the direction is the one
    around which the curve mirrors best. That uses both flanks, where a degree
    changes the level most, and not the flat top, where fading decides which
    direction happens to be the loudest. None without both flanks."""
    top = curve[peak]
    low = [None if v is None else max(v - top, -MIRROR_DB) for v in curve]

    def at(b: float) -> float | None:
        i = math.floor(b / GRID)
        a, c = low[i % BINS], low[(i + 1) % BINS]
        return None if a is None or c is None else a + (c - a) * (b / GRID - i)

    def sides(middle: float) -> list[tuple[float, float]]:
        out = []
        for k in range(1, MIRROR_DEG // GRID + 1):
            left, right = at(middle - k * GRID), at(middle + k * GRID)
            if left is None or right is None:
                break
            out.append((left, right))
        return out

    cost: dict[int, float] = {}
    for shift in range(-MIRROR_SHIFT, MIRROR_SHIFT + 1):
        pairs = sides(peak * GRID + shift)
        # Down on both sides, or the flanks were not measured.
        if len(pairs) < 3 or min(a for a, _ in pairs) > -3 or min(b for _, b in pairs) > -3:
            continue
        cost[shift] = sum((a - b) ** 2 for a, b in pairs) / len(pairs)
    if not cost:
        return None
    best = min(cost, key=lambda k: (cost[k], abs(k)))
    middle = float(best)
    if best - 1 in cost and best + 1 in cost:
        before, here, after = cost[best - 1], cost[best], cost[best + 1]
        if (bend := before - 2 * here + after) > 0:
            middle += (before - after) / (2 * bend)
    pairs = sides(peak * GRID + middle) or sides(peak * GRID + best)
    # How far it may be off: what differs between the sides against how much a
    # degree changes the level there. Where both are far down says nothing.
    told = [(a, b) for a, b in pairs if max(a, b) > -MIRROR_DB] or pairs
    mean = [0.0, *((a + b) / 2 for a, b in told)]
    slope = math.sqrt(statistics.fmean(((b - a) / GRID) ** 2 for a, b in itertools.pairwise(mean)))
    # Fading is alike over some degrees, so the pairs are not all news, and the
    # best middle has already taken a part of the difference.
    news = max(1.0, len(told) * GRID / FADING_DEG)
    apart = math.sqrt(sum((a - b) ** 2 for a, b in told) / len(told) / 2)
    apart *= math.sqrt((news + 1) / news)
    return (peak * GRID + middle) % 360, apart / (math.sqrt(2 * news) * max(slope, 0.02))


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


def straighten(samples: list[tuple]) -> tuple[list[tuple], dict]:
    """The directions of a whole turn, straightened with the phone's gyroscope.

    The metal of the antenna turns with the phone, so it pulls the compass one way
    on one side and the other way on the opposite side: over a whole turn the pulls
    cancel. The gyroscope knows nothing of metal but starts anywhere and drifts. So
    the gyroscope gives the shape of the turn, and the compass, averaged over all
    sides, its north. The drift shows when the antenna comes back to a direction."""
    both = [r for r in samples if len(r) > 5 and r[4] is not None and r[5] is not None]
    if len(both) < 0.9 * len(samples) or len({_bin(r[4]) for r in both}) * GRID < WHOLE_TURN:
        return samples, {}
    middle = (both[0][3] + both[-1][3]) / 2
    first = angle_diff(both[0][5], both[0][4])
    sides: dict[int, list[tuple[float, float]]] = {}
    for r in both:
        off = first + angle_diff(r[5] - r[4], first)
        sides.setdefault(_bin(r[4]), []).append((r[3], off))
    rates = []
    for rows in sides.values():
        early = [v for v in rows if v[0] < rows[0][0] + 2]
        late = [v for v in rows if v[0] > rows[-1][0] - 2]
        (t0, o0), (t1, o1) = (
            [statistics.fmean(x) for x in zip(*part, strict=True)] for part in (early, late)
        )
        if t1 - t0 > VISIT_S:
            rates.append((o1 - o0) / (t1 - t0))
    drift = statistics.median(rates) if len(rates) >= 2 else 0.0
    by_side = [statistics.fmean(o - drift * (t - middle) for t, o in v) for v in sides.values()]
    north = statistics.fmean(by_side)
    out = [(round((r[4] + drift * (r[3] - middle) + north) % 360, 1) % 360, *r[1:]) for r in both]
    return out, {
        "pulled_deg": round(max(abs(v - north) for v in by_side)),
        "gyro_drift": round(-drift * 60, 1),  # degrees a minute
    }


def _pulses(samples: list[tuple]) -> list[tuple]:
    """Without the pauses of a signal that comes and goes (a beacon that sends short
    pulses, Morse): what is as strong as anything within a moment before and after.
    Where nothing was heard for that long, the pause is the answer and stays."""
    out, times = [], [r[3] for r in samples]
    lo = hi = 0
    for r in samples:
        while times[lo] < r[3] - PULSE_S:
            lo += 1
        while hi < len(samples) and times[hi] <= r[3] + PULSE_S:
            hi += 1
        if r[1] >= max(x[1] for x in samples[lo:hi]) - 6:
            out.append(r)
    return out


def _passes(samples: list[tuple]) -> list[tuple[int, list[tuple]]]:
    """The turns of a sweep, each once around: (1 to the right or -1, samples)."""
    out: list[tuple[int, list[tuple]]] = []
    turned, start, far, begin = 0.0, 0.0, 0.0, 0
    way = 0

    def close(end: int) -> None:
        rows = samples[begin:end]
        if len({_bin(r[0]) for r in rows}) * GRID >= WHOLE_TURN:
            out.append((way, rows))

    for i, (a, b) in enumerate(itertools.pairwise(samples), 1):
        turned += angle_diff(b[0], a[0])
        if way == 0 and abs(turned - start) > 30:
            way = 1 if turned > start else -1
            far = turned
        if way:
            far = max(far, turned) if way > 0 else min(far, turned)
            back = abs(far - turned) > 30
            if back or abs(turned - start) >= 360:
                close(i)
                begin, start, far, way = i, turned, turned, (-way if back else way)
    if way:
        close(len(samples))
    return out


def _levels(samples: list[tuple]) -> dict[int, float]:
    found: dict[int, list[float]] = {}
    for r in samples:
        found.setdefault(_bin(r[0]), []).append(r[1])
    return {i: _loudest_half(v) for i, v in found.items()}


def _direction(samples: list[tuple], noise: float | None) -> tuple[float, float] | None:
    curve = _without_noise(_curve(_levels(samples))[0], noise)
    known = [v for v in curve if v is not None]
    return _centre(curve, curve.index(max(known)))


def analyse(
    samples: list[tuple], gain: Any = None, *, pulsed: bool = False, hot: float = 0.0
) -> dict:
    """The pattern of a sweep and what it says. Samples: (bearing, level dB,
    noise dB or None, seconds since the start), and with a phone's compass two
    more: the gyroscope's angle and the compass's bearing. pulsed: the signal
    comes and goes. hot: the share of readings that overdrove the radio."""
    raw = samples
    samples, turned = straighten(samples)
    if pulsed:
        samples = _pulses(samples)
    measured = _levels(samples)
    if len(measured) < 3:
        return {
            "ok": False,
            "why": "Point in at least three directions.",
            "directions": len(measured),
        }
    visits: dict[int, list[tuple[float, float]]] = {}
    for r in samples:
        visits.setdefault(_bin(r[0]), []).append((r[3], r[1]))
    noises = [r[2] for r in samples if r[2] is not None]
    noise = statistics.median(noises) if noises else None
    heard, step = _curve(measured)
    curve = _without_noise(heard, noise)
    known = [v for v in curve if v is not None]
    top = max(known)
    peak = curve.index(top)
    loudest = max(v for v in heard if v is not None)
    out: dict[str, Any] = {
        "ok": False,
        "directions": len(measured),
        "step": round(step),
        "covered_deg": len(known) * GRID,
        "peak_db": round(loudest, 1),
        "noise_db": round(noise, 1) if noise is not None else None,
        "snr_db": round(loudest - noise, 1) if noise is not None else None,
        "contrast_db": round(top - min(known), 1),
        "curve": [None if v is None else round(v - top, 1) for v in curve],
        **turned,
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
    if noise is not None and not pulsed:
        quiet = sum(r[1] < measured[_bin(r[0])] - 10 and r[1] < noise + 4 for r in samples)
        if quiet > len(samples) / 10:
            notes.append(
                "The signal comes and goes. Say so under the radio's settings and sweep again."
            )
    if (rate := _turn_rate(raw)) > FAST_DEG_S:
        notes.append(f"You turned at {rate:.0f} degrees a second: the level lags. Turn slower.")
    if hot > 0.02:
        notes.append(
            f"The radio was overdriven in {max(1, round(100 * hot))} % of the readings, which "
            "flattens the strongest direction: less gain, or an attenuator."
        )
    if turned.get("pulled_deg", 0) > 5:
        notes.append(
            f"Something pulled the compass by up to {turned['pulled_deg']}° on some sides. "
            "The whole turn and the phone's gyroscope took that out."
        )
    if gain == "auto":
        notes.append(
            "The gain was automatic, so the radio may have evened out the levels: "
            "set a fixed gain and sweep again."
        )
    if out["snr_db"] is not None and out["snr_db"] < MIN_SNR:
        return out | {"why": "No signal above the noise in any direction."}
    if loudest - min(v for v in heard if v is not None) < MIN_CONTRAST:
        return out | {"why": "About as strong in every direction: this antenna shows no bearing."}

    found = _centre(curve, peak)
    off = [STEADY_DEG if turned else HAND_DEG, step / 6]
    if found is None:
        bearing = float(peak * GRID)
        off.append(15.0)
        notes.append("The turn ended inside the beam: go on until the signal gets weaker.")
    else:
        bearing, spread = found
        off.append(SPREAD * spread)
        # Each turn on its own: a level that comes late moves a turn to the right one
        # way and a turn to the left the other, and the middle of the two has neither.
        turns = [(way, d[0]) for way, rows in _passes(samples) if (d := _direction(rows, noise))]
        if len(turns) > 1:
            out["turns"] = [round(b, 1) for _, b in turns]
            sides = [
                statistics.fmean(angle_diff(b, bearing) for w, b in turns if w == way)
                for way in {w for w, _ in turns}
            ]
            bearing += statistics.fmean(sides)
            off.append(max(abs(angle_diff(b, bearing)) for _, b in turns) / 2)
        left, right = _edge(curve, peak, -1), _edge(curve, peak, 1)
        if left is not None and right is not None:
            out["beam"] = round(left + right)
            off.append((left + right) / 15)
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
        out["front_back_least"] = noise is not None and back < noise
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
        if not isinstance(row, (list, tuple)) or len(row) not in (4, 6):
            raise PointError(
                "a sample is [bearing, level, noise, seconds] or that and [gyroscope, compass]"
            )
        bearing = _num(row[0], -360, 720, "bearing")
        level, noise = _num(row[1], -250, 100, "level"), _num(row[2], -250, 100, "noise")
        t = _num(row[3], 0, 86400, "seconds")
        if bearing is None or level is None or t is None:
            raise PointError("a sample needs its bearing, level and seconds")
        sample = [round(bearing % 360, 1) % 360, round(level, 2),
                  None if noise is None else round(noise, 1), round(t, 2)]  # fmt: skip
        if len(row) == 6:
            turn, mag = _num(row[4], -1e5, 1e5, "gyroscope"), _num(row[5], -360, 720, "compass")
            sample += [None if turn is None else round(turn, 1),
                       None if mag is None else round(mag % 360, 1)]  # fmt: skip
        out.append(tuple(sample))
    return out


def _from_phone(body: dict, now: float) -> dict:
    """The key a phone gave it, and its time: sent again or later, when the box
    could not be reached."""
    key = body.get("key")
    if not key:
        return {}
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise PointError("key: 8 to 40 letters, digits or -")
    t = _num(body.get("time"), 0, 1e11, "time") or now
    return {"key": key, "time": t if now - KEPT_S < t <= now + 60 else now}


def clean_sweep(body: dict, now: float) -> dict:
    """A sweep as kept: known keys only, with its result."""
    samples = clean_samples(body.get("samples"))
    freq = _num(body.get("freq"), 1e3, 7e9, "freq")
    if freq is None:
        raise PointError("freq: the frequency that was measured (Hz)")
    out: dict[str, Any] = {"time": now, "freq": round(freq), **_from_phone(body, now)}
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
    if body.get("signal") == "pulsed":
        out["signal"] = "pulsed"
    hot = _num(body.get("hot"), 0, 1, "hot") or 0.0
    out["result"] = analyse(samples, out.get("gain"), pulsed=out.get("signal") == "pulsed", hot=hot)
    out["samples"] = samples
    return out


def sweep_csv(sweep: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    names = ("bearing", "level_db", "noise_db", "seconds", "gyroscope", "compass")
    w.writerow(names[: len(sweep["samples"][0])] if sweep["samples"] else names[:4])
    w.writerows(["" if v is None else v for v in row] for row in sweep["samples"])
    return buf.getvalue()


class Sweeps:
    """Sweeps as <id>.json, the newest KEEP."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._seen: dict[str, tuple[int, dict]] = {}  # read once: the page asks every minute

    def _file(self, sid: str) -> Path:
        if not ID_RE.match(sid or ""):
            raise PointError("no such sweep")
        return self.path / f"{sid}.json"

    def _ids(self) -> list[str]:
        found = (p.stem for p in self.path.glob("*.json"))
        return sorted((s for s in found if ID_RE.match(s)), reverse=True)

    def save(self, sweep: dict) -> dict:
        with self._lock:
            if "key" in sweep:
                again = next((s for s in self.all() if s.get("key") == sweep["key"]), None)
                if again is not None:
                    return self.load(again["id"])
            self.path.mkdir(parents=True, exist_ok=True)
            base = time.strftime("%Y%m%d-%H%M%S", time.localtime(sweep["time"]))
            sid, k = base, 1
            while self._file(sid).exists():
                sid, k = f"{base}-{k}", k + 1
            sweep = {"id": sid, **sweep}
            tmp = self._file(sid).with_suffix(".tmp")
            tmp.write_text(json.dumps(sweep))
            fileio.replace(tmp, self._file(sid))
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
        out, seen = [], {}
        for sid in self._ids()[:KEEP]:
            with contextlib.suppress(PointError, OSError):
                changed = self._file(sid).stat().st_mtime_ns
                was = self._seen.get(sid)
                row = (
                    was[1]
                    if was and was[0] == changed
                    else {k: v for k, v in self.load(sid).items() if k != "samples"}
                )
                seen[sid] = changed, row
                out.append(dict(row))
        self._seen = seen
        return out


# -- checks against known directions ------------------------------------------


def clean_check(body: dict, now: float) -> dict:
    """One comparison: something whose direction is known, and what was read."""
    out: dict[str, Any] = {"time": now, **_from_phone(body, now)}
    for key in ("true", "measured"):
        v = _num(body.get(key), -360, 720, key)
        if v is None:
            raise PointError("a check needs the true direction and the measured one (degrees)")
        out[key] = round(v % 360, 1) % 360
    out["correction"] = round(_num(body.get("correction"), -360, 360, "correction") or 0.0, 1)
    out["by"] = body.get("by") if body.get("by") in WAYS else "hand"
    freq = _num(body.get("freq"), 1e3, 7e9, "freq")
    if freq is not None:
        out["freq"] = round(freq)
    if body.get("label"):
        out["label"] = str(body["label"]).strip()[:80]
    # What was read without the correction: that is what a new one is made from.
    out["error"] = round(angle_diff(out["measured"] - out["correction"], out["true"]), 1)
    return out


def judge(checks: list[dict]) -> dict:
    """For each way to read a direction: how far it is off on average (`mean`,
    positive: it reads too far to the right), and how much it varies."""
    out = {}
    for way in WAYS:
        errors = [c["error"] for c in checks if c["by"] == way][-CHECKS_USED:]
        if not errors:
            continue
        x = statistics.fmean(math.cos(math.radians(e)) for e in errors)
        y = statistics.fmean(math.sin(math.radians(e)) for e in errors)
        mean = math.degrees(math.atan2(y, x))
        out[way] = {"checks": len(errors), "mean": round(mean, 1)}
        if len(errors) > 2:
            squares = sum(angle_diff(e, mean) ** 2 for e in errors)
            spread = math.sqrt(squares / (len(errors) - 1))
            out[way]["spread"] = round(spread, 1)
            # The mean of a few is not exact either.
            out[way]["accuracy"] = round(max(2.0, spread * math.sqrt(1 + 1 / len(errors))), 1)
    return out


class Checks:
    """The comparisons, oldest first, in one file beside the sweeps."""

    def __init__(self, folder: Path):
        self.file = Path(folder) / "checks.json"
        self._lock = threading.Lock()

    def all(self) -> list[dict]:
        try:
            return self._good(fileio.read_json(self.file))
        except (OSError, ValueError):
            return []

    @staticmethod
    def _good(rows: Any) -> list[dict]:
        rows = rows if isinstance(rows, list) else []
        return [r for r in rows if isinstance(r, dict) and "error" in r and "by" in r]

    def _write(self, rows: list[dict]) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows))
        fileio.replace(tmp, self.file)

    def add(self, check: dict) -> None:
        with self._lock:
            rows = self._good(fileio.json_to_change(self.file))
            if "key" in check and any(r.get("key") == check["key"] for r in rows):
                return
            check = {"id": max([0, *(r.get("id", 0) for r in rows)]) + 1, **check}
            self._write([*rows, check][-KEEP_CHECKS:])

    def drop(self, cid: int) -> bool:
        with self._lock:
            rows = self._good(fileio.json_to_change(self.file))
            left = [r for r in rows if r.get("id") != cid]
            if len(left) == len(rows):
                return False
            self._write(left)
        return True

    def view(self) -> dict:
        rows = self.all()
        return {"rows": rows[-CHECKS_USED * 2 :][::-1], "ways": judge(rows)}


# -- the sun ------------------------------------------------------------------


def sun(lat: float, lon: float, when: datetime) -> dict:
    """Azimuth and elevation of the sun (Astronomical Almanac, low precision:
    about 0.01 degree), without refraction."""
    from .satpass import gmst, sun_direction

    x, y, z = sun_direction(when)
    ra, dec = math.atan2(y, x), math.asin(z)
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
    row = pass_row(name, orbit, loc, p) | {"age_days": round(orbit.age_days(now), 1)}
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
    sweeps, checks = Sweeps(folder / "pointing"), Checks(folder / "pointing")

    class Pointing(Extension):
        name = "pointing"

        def __init__(self):
            self.manager = manager
            self.sweeps, self.checks = sweeps, checks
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
            info panel, those of the schedules, and the weather satellites."""
            found = dict(getattr(getattr(self.manager, "traffic_map", None), "orbits", None) or {})
            for more in ("satellite_orbits", "weather_orbits"):
                more = getattr(self.manager, more, None)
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
                "checks": self.checks.view(),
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
            weather = weathersats.find(sat)
            name = sat if sat in orbits else None
            if name is None and weather and weather.name in orbits:
                name = weather.name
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
                view = pass_view(name, orbits[name], here, now)
                return {"time": now.timestamp(), **view, "signals": weathersats.signals(name)}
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

            @app.post("/api/point/check")
            def point_check(body: dict = Body(...)):  # noqa: B008
                self.checks.add(guard(clean_check, body, time.time()))
                return self.checks.view()

            @app.delete("/api/point/check/{cid}")
            def point_check_drop(cid: int):
                if not self.checks.drop(cid):
                    raise HTTPException(404, "no such check")
                return self.checks.view()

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
    out.write(
        f"{got['name']}: highest {got['max_elevation']:g}°, "
        f"orbital elements {got['age_days']:.0f} days old\n"
    )
    out.write(f"{'time':<10}{'azimuth':>8}{'elevation':>11}{'km':>8}{'at 145 MHz':>13}\n")
    step = max(1, math.ceil(len(got["track"]) / 30))
    for t, az, el, km, away in got["track"][::step]:
        shift = -away / C_KM_S * 145e6
        out.write(
            f"{datetime.fromtimestamp(t).astimezone():%H:%M:%S}  {az:7.0f}°{el:10.0f}°"
            f"{km:8.0f}{shift:+10.0f} Hz\n"
        )


def _print_checks(got: dict, as_json: bool, out) -> int:
    if as_json:
        out.write(json.dumps(got) + "\n")
        return 0
    if not got["rows"]:
        out.write("No checks yet (dashboard: Point, Check).\n")
        return 1
    for c in reversed(got["rows"]):
        when = datetime.fromtimestamp(c["time"]).astimezone()
        out.write(
            f"{when:%Y-%m-%d %H:%M}  {c['by']:<15}true {c['true']:5.1f}°  read "
            f"{c['measured'] - c['correction']:6.1f}°  off {c['error']:+5.1f}°  {c.get('label', '')}\n"
        )
    for way, w in got["ways"].items():
        side = "right" if w["mean"] > 0 else "left"
        varies = f", varies by ±{w['spread']:g}°" if "spread" in w else ""
        out.write(f"{way}: {abs(w['mean']):g}° too far {side} on average{varies}\n")
    return 0


def cmd_pointing(args, out) -> int:
    from . import config as cfg
    from .commands import location_of
    from .satpass import Location, SatError

    folder = Path(args.dir) if args.dir else boxconf.data_dir() / "pointing"
    if args.action == "checks":
        return _print_checks(Checks(folder).view(), args.json, out)
    sweeps = Sweeps(folder)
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
        choices=("list", "show", "pass", "checks"),
        help="list sweeps, show ID, pass SATELLITE: azimuth and elevation of the next pass, "
        "or checks: how well it pointed at known directions",
    )
    p.add_argument("what", nargs="?", help="with show: the sweep; with pass: the satellite")
    p.add_argument("--json", action="store_true")
    p.add_argument("--dir", help="sweeps folder (default: pointing in the data folder)")
    p.set_defaults(func=cmd_pointing)
