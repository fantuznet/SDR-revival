"""What the Doppler shift of a recorded pass tells about the satellite.

`sdrdsp doppler` measures where every signal of a recording was, moment by moment.
Here these looks are compared with the orbits of all satellites that were up:

  - along which orbit's curve does a signal lie? That names the satellite, also one
    that nobody expected: two orbits do not have the same curve;
  - how far is the curve shifted in frequency? The transmitter's error and the
    radio's, added up. Over several satellites the radio's is what they share;
  - how far is it shifted in time? The satellite is early or late on its orbit, or
    the recording's clock is wrong. What several satellites share is the clock;
  - how fast does it fall? That gives the distance at the closest approach;
  - how often does it send?

A moving signal that no orbit explains is compared with circles 550 km up, which is
enough for the moment and the rough distance of its closest approach.

What one pass cannot tell: the satellite's height and the plane of its orbit. Its speed
hardly depends on either, so the curves are nearly the same.

The curves of the satellites are kept in orbits.json beside the pass, the result in
signals/doppler.json. Everything stays on the box: the numbers follow from its place.
"""

from __future__ import annotations

import contextlib
import json
import math
import random
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import pairwise
from statistics import median
from typing import Any

from . import satcatalog, satorbit, satpass

GROUP = "satnogs"  # CelesTrak's list of the satellites that SatNOGS stations listen to
NEW = "last-30-days"  # and of what was launched lately, for a signal that no other list has
SILENT = ("STARLINK", "ONEWEB", "KUIPER", "QIANFAN", "GUOWANG", " DEB", " R/B")  # not heard here
STEP_S = 5.0
MARGIN_S = 60.0  # of a curve before and after the recording: a satellite may be early or late
UP = -1.0  # degrees: lower than this it is not heard
MAX_CURVES = 250
MAX_ORBITS = 5000
LONGEST_S = 45 * 60.0
UNIT = 1e-9  # the shift is kept in these parts of the frequency (0.4 Hz at 437 MHz)

NEAR_HZ = 6000.0  # a transmitter is this close to its frequency
EARLY_S = 40.0  # an orbit some weeks old is this far off
OTHER_EARLY_S = 4.0  # allowed when the satellite is looked for
USUAL_S, USUAL_PER_DAY = 2.0, 0.3  # how far off an orbit usually is, by its age
WIDE_HZ = 350.0  # looks this far off a curve do not belong to it
SURELY = 15  # so many cannot be chance
MOMENT_S = 10.0
FEW = 4  # moments a signal has to be seen at, to be compared at all
MOVES_HZ = 1000.0  # and its shift must have changed by this much
GOOD_HZ = 250.0  # scatter of a signal that lies on its curve, at most
BESIDE = 3.0  # looks so many times their error off a curve are not part of it
SHARP_HZ = 100.0  # an error below this makes a look count in full
SPREAD_HZ = 60.0  # by which a clean look is off: a satellite's transmitter wanders too
CLEAR = 2.0  # the next satellite must fit this much worse
NEARLY = 3.0  # a satellite that is known to send here may be worse by so much
SHUFFLES = 6  # how often chance is tried
OVER_LUCK = 1.0  # and by how many moments a signal has to beat it
MOST_LOOKS = 90  # compared with every orbit, the strongest
FEW_SATELLITES = 3  # that show the radio's own error
STRANGER = 2.5  # by so many moments a satellite without an orbit must fit better
TRIED = 8  # signals and circles that are made to fit
MAX_TRACKS = 6
MAX_ASKED = 4  # satellites whose frequencies are asked for, for one signal
MAX_QUESTIONS = 10  # ... and for one recording
MAX_LOOKS = 3000
SPEED = 7.59  # km/s, of a satellite 550 km up
RADIUS, UNKNOWN_KM = 6371.0, 550.0
TURNS = 0.97  # an orbit across the poles against the Earth that turns below


class Curve:
    """The Doppler shift of one satellite, as a part of the frequency, over the
    recording's seconds."""

    def __init__(
        self,
        name: str,
        start: float,
        step: float,
        share: list[float],
        age: float | None = None,
        norad: int | None = None,
    ):
        if not step > 0 or len(share) < 2:
            raise ValueError("a curve needs two values and a step")
        self.name, self.start, self.step, self.share = name, start, step, share
        self.age, self.norad = age, norad  # days since the orbit was measured; its number
        self.period_s: float | None = None  # of a circle that was made to fit

    def at(self, t: float) -> float:
        """Smooth between the values (Catmull and Rom), level beyond them."""
        y, n = self.share, len(self.share)
        x = min(max((t - self.start) / self.step, 0.0), n - 1.0)
        if x == n - 1:
            return y[-1]
        k = int(x)
        u = x - k
        b, c = y[k], y[k + 1]
        a = y[k - 1] if k else 2 * b - c
        d = y[k + 2] if k + 2 < n else 2 * c - b
        return b + u * (c - a + u * (2 * a - 5 * b + 4 * c - d + u * (3 * (b - c) + d - a))) / 2

    def nearest(self) -> float | None:
        """When the shift passes zero on its way down: the closest approach."""
        y = self.share
        for k in range(len(y) - 1):
            if y[k] > 0 >= y[k + 1]:
                lo, hi = self.start + k * self.step, self.start + (k + 1) * self.step
                for _ in range(30):
                    mid = (lo + hi) / 2
                    lo, hi = (mid, hi) if self.at(mid) > 0 else (lo, mid)
                return (lo + hi) / 2
        return None


STEADY = Curve("", 0.0, 1e6, [0.0, 0.0])  # a signal from the ground


# -- the orbits ---------------------------------------------------------------------


def curves(
    orbits: Iterable[tuple[str, satpass.Orbit]],
    place: satpass.Location,
    began: datetime,
    seconds: float,
) -> list[Curve]:
    """The curves of those that were up during a recording."""
    out = []

    def when(s: float) -> datetime:
        return began + timedelta(seconds=s)

    looks = [min(seconds, k * 60.0) for k in range(int(seconds // 60) + 2)]
    steps = int((seconds + 2 * MARGIN_S) / STEP_S) + 2
    for name, orbit in orbits:
        with contextlib.suppress(satpass.SatError, ValueError, ZeroDivisionError):
            if max(orbit.elevation(place, when(s)) for s in looks) < UP:
                continue
            share = [orbit.doppler(place, when(k * STEP_S - MARGIN_S)) for k in range(steps)]
            age = round(abs(orbit.age_days(began)), 1)
            out.append(Curve(name, -MARGIN_S, STEP_S, share, age, orbit.catnr))
            if len(out) >= MAX_CURVES:
                break
    return out


def gather(
    source: satpass.ElementSource,
    catalog: satcatalog.Catalog,
    place: satpass.Location,
    began: datetime,
    seconds: float,
    own: satcatalog.Satellite | None = None,
) -> dict:
    """orbits.json: the curves of all known satellites that were up, and where the
    expected one was. Asks CelesTrak for its list twice a day at most."""
    seconds = min(seconds, LONGEST_S)
    names = {s.norad: s.name for s in catalog.satellites}
    known = {o.catnr: o for o in source.group(GROUP)[:MAX_ORBITS]}
    missing = [own] if own else list(catalog.satellites)
    more = source.orbits([s.name for s in missing if s.norad not in known])
    known.update({o.catnr: o for o in more.values()})
    mine = known.pop(own.norad, None) if own else None
    first = [mine] if mine else []
    named = [(names.get(o.catnr) or plain(o.name), o) for o in [*first, *known.values()]]
    found = curves(named, place, began, seconds)
    up = {c.norad for c in found}
    new = [(plain(o.name), o) for o in source.group(NEW)[:MAX_ORBITS] if o.catnr not in known
           and not (own and o.catnr == own.norad) and not any(s in o.name.upper() for s in SILENT)]  # fmt: skip
    sends = {s.name: sorted({d.freq for d in s.downlinks}) for s in catalog.satellites}
    return {
        **to_doc(found, mine, place, began, seconds),
        "new": to_doc(curves(new, place, began, seconds), None, place, began, seconds)["curves"],
        "own": own.name if own else None,
        "sends": {names[n]: sends[names[n]] for n in up if n in names},
        "known": len(named),
    }


def to_doc(
    found: list[Curve],
    own: satpass.Orbit | None,
    place: satpass.Location,
    began: datetime,
    seconds: float,
) -> dict:
    sky, lit = [], []
    for k in range(int(seconds / 10) + 2 if own else 0):
        at = began + timedelta(seconds=10 * k)
        lit.append(own.sunlit(at))
        up, az = satpass.look_angles(own.teme(at), place, at)
        sky.append([10 * k, round(az, 1), round(up, 1), round(own.distance(place, at), 1)])
    return {
        "start": -MARGIN_S,
        "step": STEP_S,
        "curves": [
            {
                "name": c.name,
                "norad": c.norad,
                "age": c.age,
                "share": [round(v / UNIT) for v in c.share],
            }
            for c in found
        ],
        "sky": sky,
        "sunlit": round(sum(lit) / len(lit), 2) if lit else None,
        "place": [place.lat, place.lon, place.alt],  # a station may move (moving.py)
    }


def from_doc(doc: dict) -> list[Curve]:
    return [
        Curve(
            str(c["name"]), float(doc["start"]), float(doc["step"]),
            [int(v) * UNIT for v in c["share"]], c.get("age"), c.get("norad"),
        )
        for c in doc["curves"][:MAX_CURVES]
    ]  # fmt: skip


# -- one signal along one curve ----------------------------------------------------


@dataclass
class Look:
    """A signal at one moment, as `sdrdsp doppler` gives it, in Hz of the air."""

    t: float
    hz: float
    error: float
    db: float
    width: float

    @property
    def moment(self) -> int:
        """Looks that follow each other closely say the same thing once."""
        return int(self.t // MOMENT_S)


@dataclass
class Fit:
    """How a signal lies along a curve."""

    curve: Curve
    sent: float  # the transmitter's frequency, Hz
    early: float  # s
    looks: list[Look]
    score: float
    rms: float = math.inf
    sent_error: float = math.inf
    early_error: float = math.inf
    others: dict[str, float] = field(default_factory=dict)
    sender: dict | None = None  # its transmitter that is known to be here
    only: bool = False  # nobody else who fits sends here

    @property
    def moments(self) -> int:
        return len({p.moment for p in self.looks})

    def fits(self, much: float = 1.6) -> bool:
        """Is the scatter what the looks' own errors explain?"""
        usual = math.sqrt(len(self.looks) / sum(map(_weight, self.looks)))
        return self.rms < min(GOOD_HZ, much * usual)

    def sure(self) -> bool:
        """Does it lie on this curve, and on no other one?"""
        if self.only:
            return True
        return self.fits(1.25) and all(v > CLEAR * max(self.rms, 30) for v in self.others.values())

    def moved(self) -> float:
        """By how much the shift changed while the signal was seen, Hz."""
        s = [self.curve.at(p.t + self.early) for p in self.looks]
        return (max(s) - min(s)) * self.sent if s else 0.0


def _weight(p: Look) -> float:
    return 1.0 / (p.error**2 + SPREAD_HZ**2)


def _place(rest: list[tuple[float, Look]], lo: float, hi: float) -> tuple[float, float]:
    """The frequency at which most looks meet, and how many (each moment counts once)."""
    bins: dict[int, set[int]] = {}
    size = WIDE_HZ / 2
    for r, p in rest:
        if lo <= r <= hi and p.error < 2 * WIDE_HZ:
            k = math.floor(r / size)
            bins.setdefault(k, set()).add(p.moment)
    best, where = 0.0, 0.0
    for k in bins:
        some = [bins.get(k + d, set()) for d in (-1, 0, 1)]
        full = len(some[1]) + 0.6 * len((some[0] | some[2]) - some[1])
        if full > best:
            best, where = full, (k + 0.5) * size
    near = [(r, p) for r, p in rest if abs(r - where) < 1.5 * WIDE_HZ]
    if near:
        total = sum(_weight(p) for _, p in near)
        where = sum(r * _weight(p) for r, p in near) / total
    return where, best


def fit(
    looks: list[Look],
    curve: Curve,
    around: float,
    lo: float = -math.inf,
    hi: float = math.inf,
    early: float = 0.0,
) -> Fit | None:
    """The signal between lo and hi that lies best along the curve. `early` is how many
    seconds the satellite may be off, `around` about the frequency it is scaled with."""
    step = 2.0
    tries = [k * step for k in range(-int(early / step), int(early / step) + 1)]
    best = (0.0, 0.0, 0.0)  # score, sent, early
    for dt in tries:
        rest = [(p.hz - around * curve.at(p.t + dt), p) for p in looks]
        sent, score = _place(rest, lo, hi)
        # Of equal ones the one that is nearest to the orbit.
        if (score, -abs(dt)) > (best[0], -abs(best[2])):
            best = (score, sent, dt)
    if best[0] < 2:
        return None
    score, sent, dt = best
    got = Fit(curve, sent, dt, [], score)
    for turn in range(12):
        got.looks = [
            p for p in looks
            if p.error < WIDE_HZ
            and abs(p.hz - got.sent - around * curve.at(p.t + got.early))
            < (1.5 * WIDE_HZ if turn < 3 else BESIDE * math.hypot(p.error, SPREAD_HZ))
        ]  # fmt: skip
        if len(got.looks) < 2:
            return None
        before = got.sent, got.early
        _improve(got, around, early)
        if turn > 3 and abs(before[0] - got.sent) < 0.5 and abs(before[1] - got.early) < 0.01:
            break
    return got


def _improve(got: Fit, around: float, most: float) -> None:
    """One step of least squares for the frequency and, if allowed, the time."""
    a = b = c = d = e = 0.0
    rows = []
    if most:  # what is known before: an orbit is hardly ever off by more than a little
        known = (USUAL_S + USUAL_PER_DAY * (got.curve.age or 0)) ** -2
        c, e = known, -got.early * known
    for p in got.looks:
        t = p.t + got.early
        r = p.hz - got.sent - around * got.curve.at(t)
        slope = around * (got.curve.at(t + 0.5) - got.curve.at(t - 0.5)) if most else 0.0
        w = _weight(p)
        rows.append((r, slope, w))
        a, b, c = a + w, b + w * slope, c + w * slope * slope
        d, e = d + w * r, e + w * slope * r
    n, loose = len(rows), 0.0
    det = a * c - b * b
    if most and det > 1e-6 * a * c > 0:
        df, dt = (c * d - b * e) / det, (a * e - b * d) / det
        dt = max(-3.0, min(3.0, dt))
        if abs(got.early + dt) > most:
            dt = math.copysign(most, got.early) - got.early
            df = (d - b * dt) / a
        got.sent += df
        got.early += dt
        chi = sum(w * (r - df - s * dt) ** 2 for r, s, w in rows) / max(1, n - 2)
        loose = max(1.0, chi)
        got.sent_error, got.early_error = math.sqrt(c / det * loose), math.sqrt(a / det * loose)
        left = [(r - df - s * dt, w) for r, s, w in rows]
    else:
        df = d / a
        got.sent += df
        left = [(r - df, w) for r, _, w in rows]
        chi = sum(w * r * r for r, w in left) / max(1, n - 1)
        got.sent_error = math.sqrt(max(1.0, chi) / a)
        got.early_error = math.inf
    got.rms = math.sqrt(sum(w * r * r for r, w in left) / sum(w for _, w in left))


def closest(got: Fit, around: float, km: float | None) -> tuple[float, float, float] | None:
    """(seconds, km, error in km) of the closest approach, from the curve's fall.

    Of two satellites at the same speed, the one twice as far away takes twice as long
    from high to low. So the orbit's curve is stretched in time until it fits best."""
    middle = got.curve.nearest()
    if middle is None or not km:
        return None

    def off(p: Look, sent: float, early: float, k: float) -> float:
        t = middle + (p.t + early - middle) / k
        return p.hz - sent - around * got.curve.at(t)

    x = [got.sent, got.early, 1.0]
    small = (1.0, 0.02, 0.002)
    inverse: list[list[float]] | None = None
    chi = 1.0
    for _ in range(12):
        ata = [[0.0] * 3 for _ in range(3)]
        atb = [0.0] * 3
        chi = 0.0
        for p in got.looks:
            w, r = _weight(p), off(p, *x)
            g = []
            for j in range(3):
                y = list(x)
                y[j] += small[j]
                g.append((r - off(p, *y)) / small[j])
            chi += w * r * r
            for i in range(3):
                atb[i] += w * g[i] * r
                for j in range(3):
                    ata[i][j] += w * g[i] * g[j]
        inverse = _inverse(ata)
        if inverse is None:
            return None
        move = [sum(inverse[i][j] * atb[j] for j in range(3)) for i in range(3)]
        move[2] = max(-0.15, min(0.15, move[2]))
        x = [a + b for a, b in zip(x, move, strict=True)]
        if not 0.3 < x[2] < 3:
            return None
        if abs(move[2]) < 1e-4:
            break
    if inverse is None:
        return None
    loose = max(1.0, chi / max(1, len(got.looks) - 3))
    error = math.sqrt(max(0.0, inverse[2][2]) * loose)
    return middle - x[1], x[2] * km, error * km


def _inverse(m: list[list[float]]) -> list[list[float]] | None:
    """Of a 3 x 3 matrix, None when it has none worth using."""
    scale = [math.sqrt(m[i][i]) if m[i][i] > 0 else 0.0 for i in range(3)]
    if min(scale) <= 0:
        return None
    a = [[m[i][j] / scale[i] / scale[j] for j in range(3)] for i in range(3)]
    (p, q, r), (s, t, u), (v, w, x) = a
    det = p * (t * x - u * w) - q * (s * x - u * v) + r * (s * w - t * v)
    if det < 1e-9:
        return None
    b = [
        [t * x - u * w, r * w - q * x, q * u - r * t],
        [u * v - s * x, p * x - r * v, r * s - p * u],
        [s * w - t * v, q * v - p * w, p * t - q * s],
    ]
    return [[b[i][j] / det / scale[i] / scale[j] for j in range(3)] for i in range(3)]


def every(looks: list[Look]) -> float | None:
    """The time between two bursts of a beacon, if it keeps to one."""
    starts: list[float] = []
    last = -math.inf
    for p in sorted(looks, key=lambda p: p.t):
        if p.t - last > 2.5:
            starts.append(p.t)
        last = p.t
    if len(starts) < FEW:
        return None
    best: tuple[int, float] = (0, 0.0)
    gaps = {round(b - a, 1) for n in (1, 2) for a, b in zip(starts, starts[n:], strict=False)}
    for gap in sorted(g for g in gaps if g >= 4)[:60]:
        for first in starts[:4]:
            period, begin = gap, first
            for _ in range(4):  # from few bursts to all of them the period gets better
                on = {}
                for t in starts:
                    n = round((t - begin) / period)
                    if abs(t - begin - n * period) < 0.6 + 0.01 * period:
                        on[n] = t
                if len(on) < FEW:
                    break
                mean_n, mean_t = sum(on) / len(on), sum(on.values()) / len(on)
                var = sum((n - mean_n) ** 2 for n in on)
                period = sum((n - mean_n) * (t - mean_t) for n, t in on.items()) / var
                begin = mean_t - mean_n * period
            else:
                # Most bursts are in time, and at least half of the times have one.
                whole = 2 * len(on) > max(on) - min(on)
                if whole and len(on) >= 0.75 * len(starts) and len(on) > best[0]:
                    best = len(on), period
    return round(best[1], 1) if best[0] else None


# -- who sends where ----------------------------------------------------------------

Lookup = Callable[[int], list[dict]]  # a catalogue number: its transmitters


class Senders:
    """The frequencies of the satellites: from the box's own list, else asked for."""

    def __init__(self, known: dict[str, list[float]] | None = None, lookup: Lookup | None = None):
        self.links = {name: [{"freq": f} for f in freqs] for name, freqs in (known or {}).items()}
        self.lookup, self.questions = lookup, MAX_QUESTIONS

    def of(self, curve: Curve) -> list[dict]:
        if curve.name not in self.links and self.lookup and curve.norad and self.questions:
            self.questions -= 1
            self.links[curve.name] = self.lookup(curve.norad)
        return self.links.get(curve.name, [])

    def near(self, curve: Curve, hz: float) -> dict | None:
        """The transmitter of this satellite that is meant by a frequency: {freq, what}."""
        rows = [(float(x["freq"]) + float(x.get("drift_hz") or 0), x) for x in self.of(curve)]
        rows = [(f, x) for f, x in rows if abs(f - hz) < NEAR_HZ]
        if not rows:
            return None
        freq, best = min(rows, key=lambda r: abs(r[0] - hz))
        text = " ".join(str(best.get(k) or "") for k in ("description", "mode"))
        return {"freq": freq, "what": plain(text) if text.strip() else None}


def transmitters(pause: Callable[[float], Any] = time.sleep) -> Lookup:
    """Asks the SatNOGS database, by the satellite's number alone. [] if it is silent."""
    from . import hamdownlinks

    catalogue = hamdownlinks.Catalogue()

    def lookup(norad: int) -> list[dict]:
        try:
            return catalogue.lookup(norad)["downlinks"]
        except LookupError:
            return []
        finally:
            pause(hamdownlinks.COOLDOWN + 0.1)  # it asks for a break between two questions

    return lookup


def _by_frequency(f: Fit, found: list[Curve], middle: float, senders: Senders) -> Fit:
    """Satellites that were launched together have nearly the same curve. Which of them
    sends on this frequency? The one that fits best of those is it."""
    reach = max(CLEAR * f.rms, GOOD_HZ)
    by_name = {c.name: c for c in found}
    names = [f.curve.name, *(n for n, v in f.others.items() if v < reach)]
    heard = [(n, x) for n in names[:MAX_ASKED] if (x := senders.near(by_name[n], f.sent))]
    if not heard:
        return f
    name, sender = heard[0]
    if name != f.curve.name:
        again = fit(f.looks, by_name[name], middle, early=OTHER_EARLY_S)
        if again is None or again.moments < 0.8 * f.moments:
            return f
        again.others = {f.curve.name: f.rms, **{n: v for n, v in f.others.items() if n != name}}
        f = again
    f.sender, f.only = sender, len(heard) == 1
    return f


# -- a whole recording ----------------------------------------------------------------


Shape = tuple[float, float, float]  # nearest at (s), the angle beside the orbit, its height


def circle(shape: Shape, seconds: float) -> Curve:
    """The curve of a satellite in a round orbit, seen from beside its path."""
    at, angle, height = shape
    a = RADIUS + height
    turn = math.sqrt(398600.44 / a**3) * TURNS
    side = math.cos(math.radians(angle))
    share = []
    for i in range(int((seconds + 2 * MARGIN_S) / STEP_S) + 2):
        u = turn * (i * STEP_S - MARGIN_S - at)
        far = math.sqrt(RADIUS**2 + a**2 - 2 * RADIUS * a * side * math.cos(u))
        share.append(-RADIUS * a * side * math.sin(u) * turn / far / satpass.LIGHT_KM_S)
    curve = Curve("", -MARGIN_S, STEP_S, share)
    curve.period_s = math.tau * TURNS / turn
    return curve


def circles(seconds: float) -> list[tuple[Shape, Curve]]:
    """Orbits that nobody knows: they come over at any moment and any distance."""
    shapes = [
        (k * 10.0, angle, UNKNOWN_KM)
        for angle in (0.5, 1.6, 2.8, 4.0, 5.3, 6.7, 8.2, 9.9, 11.8, 14.0, 16.5, 19.5)
        for k in range(-20, int(seconds / 10) + 21)
    ]
    return [(shape, circle(shape, seconds)) for shape in shapes]


def _stranger(
    looks: list[Look], some: list[tuple[Shape, Curve]], middle: float, seconds: float
) -> Fit | None:
    """The signal of a satellite without an orbit: the best circles, made to fit."""
    looks = sorted(looks, key=lambda p: -p.db)[:MOST_LOOKS]
    first = []
    for shape, curve in some:
        got = fit(looks, curve, middle, early=4.0)
        if got and got.moments >= FEW and got.moved() > MOVES_HZ:
            first.append((_rank(got), shape, got))
    first.sort(key=lambda x: -x[0])
    best: Fit | None = None
    tried: list[set[int]] = []
    for rank, start, got in first:
        some = {id(p) for p in got.looks}
        if some in tried:
            continue  # the same signal once more
        if len(tried) == TRIED:
            break
        tried.append(some)
        shape = start
        for part in (1.0, 1.0, 0.5, 0.5, 0.25, 0.25, 0.12):
            for k, step in enumerate((8.0, 1.5, 120.0)):
                for way in (-1, 1):
                    new = list(shape)
                    new[k] += way * part * step
                    if not (0 <= new[1] < 25 and 250 < new[2] < 1500):
                        continue
                    again = fit(looks, circle(tuple(new), seconds), middle, early=4.0)
                    if again and _rank(again) > rank:
                        rank, shape, got = _rank(again), tuple(new), again
        if _good(got) and (best is None or rank > _rank(best)):
            best = got
    return best


def tracks(
    looks: list[list[float]],
    middle: float,
    seconds: float,
    found: list[Curve],
    own: str | None = None,
    senders: Senders | None = None,
) -> tuple[list[Fit], list[Look]]:
    """The moving signals of a recording, the expected satellite's first, and what is
    left over."""
    left = [Look(float(p[0]), middle + float(p[1]), *map(float, p[2:5])) for p in looks[:MAX_LOOKS]]
    senders = senders or Senders()
    out: list[Fit] = []
    mine = next((c for c in found if c.name == own), None)
    for freq in sorted({x["freq"] for x in senders.of(mine)}) if mine else []:
        got, left = _expected(left, mine, freq, middle)
        if got:
            got.others = _others(got, left, found)
            got.sender = {"freq": freq, "what": None}
            # Where it was expected, on its own frequency: another one with the same curve
            # raises a doubt only if it is known to send here as well.
            alike = [c for c in found if got.others.get(c.name, 1e9) <= CLEAR * max(got.rms, 30)]
            got.only = got.fits(1.25) and not any(senders.near(c, got.sent) for c in alike)
            out.append(got)
            left = _without(left, got)
    unknown: list[tuple[Shape, Curve]] | None = None
    while len(out) < MAX_TRACKS and len(left) >= FEW:
        still = fit(left, STEADY, middle)
        some = _best(left, found, middle)
        if still and still.moments >= FEW and (not some or _rank(still) >= _rank(some[0])):
            left = _without(left, still)  # from the ground
            continue
        luck = _luck(left, found, middle) if some else 0.0
        best: Fit | None = None
        # The best one if chance does not do as well, else one that is known to send here.
        for got in some[:MAX_ASKED]:
            over = _rank(got) - luck
            if over <= -NEARLY:
                break
            got.others = _others(got, left, found)
            got = _by_frequency(got, found, middle, senders)
            if over > 0 or got.sender:
                best = got
                break
        # Or is it one that no list has? Only if that explains clearly more.
        unknown = unknown or circles(seconds)
        new = _stranger(left, unknown, middle, seconds)
        clearly = _rank(best) + STRANGER if best else FEW
        if new and _rank(new) > clearly:
            chance = _strange_luck(left, unknown, middle, seconds)
            best = new if _rank(new) > chance else best
        if best is None:
            break
        out.append(best)
        left = _without(left, best)
    return out, left


def _best(looks: list[Look], found: list[Curve], middle: float) -> list[Fit]:
    """The signals and the curves that go together, the best pair first."""
    looks = sorted(looks, key=lambda p: -p.db)[:MOST_LOOKS]
    got = [fit(looks, c, middle, early=OTHER_EARLY_S) for c in found]
    return sorted((g for g in got if g and _good(g)), key=_rank, reverse=True)


def _expected(
    looks: list[Look], curve: Curve, freq: float, middle: float
) -> tuple[Fit | None, list[Look]]:
    """The satellite that was to be recorded, near its known frequency, and the looks
    without the steady signals that were in the way."""

    def best(some: list[Look]) -> Fit | None:
        got = fit(some, curve, freq, freq - NEAR_HZ, freq + NEAR_HZ, EARLY_S)
        return got if got and got.moments >= FEW - 1 and got.rms < GOOD_HZ else None

    got = best(looks)
    while got:
        still = fit(looks, STEADY, middle, freq - 3 * NEAR_HZ, freq + 3 * NEAR_HZ)
        if still is None or still.moments < FEW or _rank(still) < _rank(got):
            break
        looks = _without(looks, still)
        got = best(looks)
    if got and got.moments < SURELY:
        tries = [best(some) for some in _mixed(looks, 4 * SHUFFLES)]
        if _rank(got) <= max((_rank(t) for t in tries if t), default=0.0) + OVER_LUCK:
            return None, looks
    return got, looks


def _mixed(looks: list[Look], times: int) -> Iterable[list[Look]]:
    """The same looks with their moments mixed up: what is left is chance."""
    dice = random.Random(1)
    for _ in range(times):
        at = [p.t for p in looks]
        dice.shuffle(at)
        yield [Look(t, p.hz, p.error, p.db, p.width) for t, p in zip(at, looks, strict=True)]


def _luck(looks: list[Look], found: list[Curve], middle: float) -> float:
    """How well a curve is matched by chance alone. With a hundred orbits some always
    pass through a handful of stray looks."""
    got = [_best(some, found, middle)[:1] for some in _mixed(looks, 2 * SHUFFLES)]
    return max((_rank(g[0]) for g in got if g), default=0.0) + OVER_LUCK


def _strange_luck(looks: list[Look], some: list, middle: float, seconds: float) -> float:
    got = [_stranger(mixed, some, middle, seconds) for mixed in _mixed(looks, SHUFFLES)]
    return max((_rank(g) for g in got if g), default=0.0) + OVER_LUCK


def _good(got: Fit) -> bool:
    few = got.moments < FEW + 2  # then it has to be a good one
    return got.moments >= FEW and got.fits(1.2 if few else 1.6) and got.moved() > MOVES_HZ


def _rank(got: Fit) -> float:
    """How much speaks for it: every moment counts by how close its best look is, and
    how closely that look says where the signal was."""
    best: dict[int, float] = {}
    for p in got.looks:
        off = p.hz - got.sent * (1 + got.curve.at(p.t + got.early))
        sigma = math.hypot(p.error, SPREAD_HZ)
        worth = max(0.0, 1 - (off / (BESIDE * sigma)) ** 2) * min(1.0, SHARP_HZ / sigma)
        best[p.moment] = max(best.get(p.moment, 0.0), worth)
    return sum(best.values())


def _others(got: Fit, looks: list[Look], found: list[Curve]) -> dict[str, float]:
    """How well the same signal lies along the curves of the other satellites: the
    three best, with the scatter in Hz."""
    out = {}
    for c in found:
        if c.name == got.curve.name:
            continue
        again = Fit(c, got.sent, 0.0, got.looks, 0.0)
        rest = [p.hz - got.sent * c.at(p.t) for p in got.looks]
        again.sent = median(rest)
        for _ in range(4):
            _improve(again, got.sent, OTHER_EARLY_S)
        out[c.name] = again.rms
    return dict(sorted(out.items(), key=lambda x: x[1])[:3])


def _without(looks: list[Look], got: Fit) -> list[Look]:
    """What is not part of this signal: neither on its curve nor within its width."""
    wide = max(p.width for p in got.looks)
    seen = sorted(p.t for p in got.looks)
    ids = {id(p) for p in got.looks}

    def part(p: Look) -> bool:
        if id(p) in ids:
            return True
        near = got.sent * (1 + got.curve.at(p.t + got.early))
        if abs(p.hz - near) > wide + 300:
            return False
        return any(abs(p.t - t) < 1.5 for t in seen)

    return [p for p in looks if not part(p)]


# -- the result ----------------------------------------------------------------------


def report(got: dict, orbits: dict, lookup: Lookup | None = None) -> dict:
    """signals/doppler.json: `got` is the answer of `sdrdsp doppler`, `lookup` knows
    the frequencies of satellites that are not in the box's own list."""
    middle, seconds = float(got["middle"]), float(got["seconds"])
    found = from_doc(orbits)
    own = orbits.get("own")
    senders = Senders(orbits.get("sends"), lookup)
    fits, left = tracks(got["looks"], middle, seconds, found, own, senders)
    new = from_doc({**orbits, "curves": orbits.get("new") or []})
    fits = [f if f.curve.name else _launched(f, new, middle) for f in fits]
    sky = orbits.get("sky") or []
    out = []
    for f in fits:
        name = f.curve.name or None
        row: dict[str, Any] = {
            "satellite": name,
            "expected": bool(name) and name == own,
            "freq": round(f.sent),
            "error_hz": _short(f.sent_error),
            "rms_hz": round(f.rms),
            "moments": len({round(p.t / 3) for p in f.looks}),
            "first_s": round(min(p.t for p in f.looks), 1),
            "last_s": round(max(p.t for p in f.looks), 1),
            "peak_db": round(max(p.db for p in f.looks), 1),
            "moved_hz": round(f.moved()),
            "every_s": every(f.looks),
            "others": [[n, round(v)] for n, v in f.others.items()],
            "sure": f.sure(),
        }
        if f.sender:
            known = f.sender["freq"]
            row["sender"] = f.sender["what"]
            row["offset_hz"] = round(f.sent - known)
            row["ppm"] = round((f.sent - known) / known * 1e6, 2)
        if turn := satorbit.turning(f.looks):
            row["turn_s"], row["turn_db"] = turn
        if row["expected"] and orbits.get("sunlit") is not None:
            row["sunlit"] = orbits["sunlit"]
        if name:
            row["new"] = f.curve.norad in {c.norad for c in new}
            row["age_days"] = f.curve.age
            if f.early_error < 2:
                row["early_s"], row["early_error_s"] = round(f.early, 2), _short(f.early_error)
        at = f.curve.nearest()
        if at is not None and -MARGIN_S / 2 < at - f.early < seconds + MARGIN_S / 2:
            row["nearest_s"] = round(at - f.early, 1)
            km = _distance(sky, at) if row["expected"] else None
            if km:
                row["orbit_km"] = round(km)
                heard = closest(f, f.sent, km)
                if heard and heard[2] < 0.2 * heard[1]:
                    row["nearest_km"], row["nearest_error_km"] = round(heard[1]), round(heard[2])
        if not name:
            guess = _unknown_distance(f)
            if guess:
                row["nearest_km"], row["nearest_error_km"] = guess
            if at is not None and f.curve.period_s:
                row["again_s"] = round(at - f.early + f.curve.period_s, -1)
        ends = [k * STEP_S for k in range(int(seconds / STEP_S) + 1)]
        row["curve"] = [[t, round(f.sent * (1 + f.curve.at(t + f.early)) - middle)] for t in ends]
        if "offset_hz" in row:  # as the orbit and the known frequency have it
            listed = f.sent - row["offset_hz"]
            row["orbit"] = [[t, round(listed * (1 + f.curve.at(t)) - middle)] for t in ends]
        row["said"] = sentences(row, lambda s: f"{{{s:.0f}}}")  # {seconds}, for a clock
        row["looks"] = [
            [p.t, round(p.hz - middle), round(p.error), p.db]
            for p in sorted(f.looks, key=lambda p: p.t)[:: max(1, len(f.looks) // 400)]
        ]
        out.append(row)
    return {
        "middle": middle,
        "seconds": seconds,
        "expected": own,
        "picture": got.get("picture"),
        "compared": len(found),
        "known": orbits.get("known"),
        "tracks": out,
        "sky": sky,
        "left": len(left),
    }


def _launched(f: Fit, new: list[Curve], middle: float) -> Fit:
    """A signal without an orbit: is it one that was launched in the last weeks? Those of
    one launch fly close together, so the next best ones are named with it."""
    some = _best(f.looks, new, middle)
    if not some or some[0].moments < 0.8 * f.moments or not some[0].fits():
        return f
    got = some[0]
    got.others = _others(got, f.looks, new)
    return got


def _short(x: float) -> float | None:
    return None if not math.isfinite(x) else round(x, 2 if x < 1 else 0)


def _distance(sky: list, t: float) -> float | None:
    """km at a second of the recording, from the table of the orbit."""
    for (a, *_r, x), (b, *_s, y) in pairwise(sky):
        if a <= t <= b:
            # Close to the smallest distance the straight line between two values is too
            # long by a few km at most: 10 s apart.
            return x + (y - x) * (t - a) / (b - a)
    return None


def _unknown_distance(f: Fit) -> tuple[int, int] | None:
    """Of a satellite without an orbit, from its curve's steepest part."""
    at = f.curve.nearest()
    if at is None:
        return None
    fall = -(f.curve.at(at + 2) - f.curve.at(at - 2)) / 4
    if fall <= 0:
        return None
    km = (SPEED * TURNS) ** 2 / (satpass.LIGHT_KM_S * fall) * RADIUS / (RADIUS + UNKNOWN_KM)
    return round(km, -1), round(0.2 * km, -1)


BRIEF = (
    "satellite", "expected", "freq", "error_hz", "rms_hz", "moments", "offset_hz", "ppm",
    "early_s", "early_error_s", "age_days", "nearest_s", "nearest_km", "nearest_error_km",
    "orbit_km", "every_s", "others", "sure", "sender", "turn_s", "turn_db", "sunlit", "again_s",
)  # fmt: skip


def brief(doc: dict) -> list[dict]:
    """What the note of the pass keeps of it."""
    return [{k: t[k] for k in BRIEF if t.get(k) is not None} for t in doc["tracks"]]


# -- several passes -------------------------------------------------------------------


RADIO = re.compile(r"(?:^|/)\d{8}T\d{6}Z_([^_/]+)_[^/]*$")  # in the name of a recording


def across(notes: list[dict]) -> list[dict]:
    """What the passes of each radio have in common. The transmitters of different
    satellites are off in different directions; what remains is the radio's own error,
    and that of the clock."""
    ppm: dict[str, dict[str, list[float]]] = {}
    early: dict[str, dict[str, list[float]]] = {}
    for note in notes:
        name = RADIO.search(str(note.get("recording") or ""))
        for t in note.get("doppler") or []:
            sat = t.get("satellite")
            if not name or not sat or not t.get("sure"):
                continue
            if t.get("ppm") is not None:
                ppm.setdefault(name[1], {}).setdefault(sat, []).append(float(t["ppm"]))
            if t.get("early_s") is not None and (t.get("age_days") or 0) < 5:
                early.setdefault(name[1], {}).setdefault(sat, []).append(float(t["early_s"]))

    def shared(rows: dict[str, list[float]]) -> tuple[float, float] | None:
        each = [median(v) for v in rows.values()]
        if len(each) < FEW_SATELLITES:
            return None
        middle = median(each)
        spread = 1.4826 * median(abs(v - middle) for v in each)
        return round(middle, 2), round(max(spread, 0.05) * 1.25 / math.sqrt(len(each)), 2)

    out = []
    for radio in sorted(set(ppm) | set(early)):
        rows = ppm.get(radio, {})
        row: dict[str, Any] = {"radio": radio, "satellites": len(rows)}
        row["passes"] = sum(map(len, rows.values()))
        if got := shared(rows):
            row["ppm"], row["ppm_error"] = got
        if got := shared(early.get(radio, {})):
            row["early_s"], row["early_error_s"] = got
        out.append(row)
    return out


# -- words --------------------------------------------------------------------------


def _some_hz(hz: float) -> str:
    return f"{hz / 1000:.1f} kHz" if abs(hz) >= 1000 else f"{hz:.0f} Hz"


def sentences(t: dict, clock: Callable[[float], str] | None = None) -> list[str]:
    """One signal in words, for the command line and the panel. `clock` turns seconds
    of the recording into a time of day."""
    freq = f"{t['freq'] / 1e6:.4f} MHz"
    out = []
    if not t.get("satellite"):
        out.append(f"{freq}: a satellite, but none of those whose orbit is known here")
    elif t.get("sure"):
        by = "its curve and its frequency" if "ppm" in t else "its curve"
        out.append(f"{freq}: {t['satellite']}, by {by} ({t['rms_hz']} Hz scatter)")
    elif also := [n for n, v in t.get("others") or [] if v <= CLEAR * max(t["rms_hz"], 30)]:
        out.append(f"{freq}: fits {t['satellite']}, but also {', '.join(also)}")
    else:
        out.append(
            f"{freq}: probably {t['satellite']}, {t['rms_hz']} Hz beside its curve on average"
        )
    if (off := t.get("offset_hz")) is not None:
        way = "above" if off >= 0 else "below"
        out.append(f"{_some_hz(abs(off))} {way} its known frequency ({t['ppm']:+.1f} ppm)")
    if (early := t.get("early_s")) is not None:
        sure = t.get("early_error_s") or 0
        if abs(early) <= max(2 * sure, 0.1):
            out.append(f"on time (± {max(sure, 0.1):.1f} s)")
        else:
            way = "early" if early > 0 else "late"
            km = abs(early) * SPEED
            out.append(
                f"{abs(early):.1f} s {way} (± {max(sure, 0.1):.1f} s), {km:.0f} km along its orbit"
            )
    if (at := t.get("nearest_s")) is not None:
        text = f"nearest at {clock(at) if clock else f'{at:.0f} s'}"
        if (km := t.get("nearest_km")) is not None:
            text += f", {km} ± {t['nearest_error_km']} km away"
            if "orbit_km" in t:
                text += f" (its orbit says {t['orbit_km']})"
        out.append(text)
    if t.get("again_s") is not None:
        when = clock(t["again_s"]) if clock else f"{t['again_s']:.0f} s"
        out.append(
            f"about one round later, near {when} (give or take 5 minutes), it may come again, "
            "if it passed east of you; if west, about half a day later"
        )
    if t.get("new"):
        out.append("launched in the last 30 days: the published orbit may be poor")
    if t.get("every_s"):
        out.append(f"sends every {t['every_s']:g} s")
    if t.get("turn_s"):
        out.append(
            f"goes up and down by {2 * t['turn_db']:.0f} dB every {t['turn_s']:g} s: "
            "it turns that fast, or half as fast"
        )
    return out


def radio_words(r: dict) -> str:
    """What several satellites say about a radio."""
    many = ["pass" if r["passes"] == 1 else "passes", "s" if r["satellites"] != 1 else ""]
    text = f"{r['radio']}: {r['passes']} {many[0]} of {r['satellites']} satellite{many[1]}"
    if "ppm" not in r:
        return f"{text}; from {FEW_SATELLITES} satellites on they give the radio's own error"
    text += f"; the radio reads {r['ppm']:+.1f} ± {r['ppm_error']:.1f} ppm"
    if "early_s" in r and abs(r["early_s"]) > 2 * r["early_error_s"]:
        # A satellite that seems early: it was later than the recording says.
        way = "early" if r["early_s"] > 0 else "late"
        text += f"; recordings are stamped {abs(r['early_s']):.1f} s {way}"
    return text


def plain(name: str) -> str:
    """CelesTrak's name of a satellite, fit for a table."""
    return re.sub(r"[^\x20-\x7a|~]", "", name).strip()[:40] or "?"


def dumps(doc: dict) -> str:
    return json.dumps(doc, separators=(",", ":"))
