"""What several passes tell about a satellite, and what one long signal does.

One pass (satdoppler.py) gives the time and the nearest distance. More of them give:

  - a better orbit (`correct`): from three passes on, the orbital elements are moved until
    the curves of all passes fit. As `rffit` of strf does, for the days after a launch,
    when the published orbits are poor. Four numbers are fitted: where the satellite is
    on its orbit, how fast it goes round, and the two angles of the orbit's plane. Its
    shape is left alone, a low orbit is nearly round;
  - how its frequency moves over the weeks, in the sun and in the shadow (`weeks`);

and one signal of some minutes how the satellite turns (`turning`): its strength goes up
and down. A weather satellite's wide signal has a curve too (`carrier`): `sdrdsp reduce
--follow` finds its middle to some Hz, a check of the radio's clock on every day.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from . import satdoppler, satpass

FEWEST = 3  # passes for an orbit
MOST = 12  # the newest
DAYS = 14.0  # older ones say little about the orbit of today
PER_PASS = 60  # looks that are used of one pass, spread over it
LOOSE = (0.3, 0.03 / 1440, math.radians(0.3), math.radians(1.0))  # what is known before
TURNS_FIT = 25
SIGMA_HZ = 40.0  # a transmitter's own wandering in a pass

TURN_FROM_S, TURN_LOOKS, TURN_SPAN_S = 4.0, 60, 100.0
TURN_DB = 0.7  # half of the way between weak and strong
TURN_CHANCE = 1e-5
WEEK_S = 7 * 86400.0


class NotEnough(ValueError):
    """Why an orbit cannot be corrected."""


@dataclass
class Seen:
    """One pass of one satellite: when it began, and [s, Hz, error] of its looks."""

    began: datetime
    looks: list[tuple[float, float, float]]
    name: str = ""


@dataclass
class Corrected:
    orbit: satpass.Orbit
    passes: int
    before_hz: float  # scatter of the looks about the published orbit's curves
    after_hz: float
    ahead_s: float  # how far the satellite is ahead of the published orbit, at the last pass
    ahead_error_s: float
    # The last pass, foretold from the others: how far off the published orbit had it,
    # and how far the corrected one. The proof that it got better.
    told_before_s: float | None = None
    told_after_s: float | None = None

    @property
    def better(self) -> bool:
        if self.told_before_s is None or self.told_after_s is None:
            return False
        # Less than a second is what one pass is unsure by.
        return abs(self.told_before_s) > 1 and abs(self.told_after_s) < 0.7 * abs(
            self.told_before_s
        )


def moved(orbit: satpass.Orbit, by: Iterable[float]) -> satpass.Orbit:
    """The same satellite with other elements: `by` is what to add to the mean anomaly
    (rad), the mean motion (rad a minute), the inclination and the node (rad)."""
    api = satpass._sgp4_api()
    s, (dm, dn, di, dnode) = orbit.satrec, by
    new = api.Satrec()
    epoch = s.jdsatepoch - 2433281.5 + s.jdsatepochF
    new.sgp4init(
        api.WGS72, "i", s.satnum, epoch, s.bstar, s.ndot, s.nddot, s.ecco, s.argpo,
        min(math.pi, max(0.0, s.inclo + di)), (s.mo + dm) % math.tau, s.no_kozai + dn,
        (s.nodeo + dnode) % math.tau,
    )  # fmt: skip
    for key in ("classification", "intldesg", "ephtype", "elnum", "revnum"):
        if hasattr(s, key):
            setattr(new, key, getattr(s, key))
    return satpass.Orbit(orbit.name, new)


def _minutes(orbit: satpass.Orbit, when: datetime) -> float:
    return orbit.age_days(when) * 1440.0


def _middle(p: Seen) -> datetime:
    return p.began + timedelta(seconds=median(t for t, _, _ in p.looks))


def _some(looks: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    looks = sorted(looks)
    step = max(1.0, len(looks) / PER_PASS)
    return [looks[int(k * step)] for k in range(min(len(looks), PER_PASS))]


def _rest(
    orbit: satpass.Orbit, place: satpass.Location, passes: list[Seen], share: list[list[float]]
) -> tuple[list[float], list[float], float]:
    """What is left of each look after the best frequency of its pass, its weight, and
    the weighted scatter in Hz."""
    rest, weight = [], []
    for p, s in zip(passes, share, strict=True):
        w = [1 / (e * e + SIGMA_HZ**2) for _, _, e in p.looks]
        # hz = sent * (1 + share): the frequency that was sent follows for each pass.
        up = [1 + x for x in s]
        sent = sum(a * b * c for a, b, (_, c, _) in zip(w, up, p.looks, strict=True)) / sum(
            a * b * b for a, b in zip(w, up, strict=True)
        )
        rest += [hz - sent * b for b, (_, hz, _) in zip(up, p.looks, strict=True)]
        weight += w
    chi = sum(w * r * r for r, w in zip(rest, weight, strict=True))
    return rest, weight, math.sqrt(chi / sum(weight))


def _shares(orbit: satpass.Orbit, place: satpass.Location, passes: list[Seen]) -> list[list[float]]:
    return [
        [orbit.doppler(place, p.began + timedelta(seconds=t)) for t, _, _ in p.looks]
        for p in passes
    ]


def _solve(a: list[list[float]], b: list[float]) -> tuple[list[float], list[list[float]]]:
    """x of a x = b, and the inverse of a (Gauss and Jordan)."""
    n = len(b)
    m = [[*row, b[i], *(1.0 if i == j else 0.0 for j in range(n))] for i, row in enumerate(a)]
    for i in range(n):
        best = max(range(i, n), key=lambda r: abs(m[r][i]))
        m[i], m[best] = m[best], m[i]
        if m[i][i] == 0:
            raise NotEnough("the passes do not say enough about the orbit")
        m[i] = [v / m[i][i] for v in m[i]]
        for r in range(n):
            if r != i and (f := m[r][i]):
                m[r] = [v - f * w for v, w in zip(m[r], m[i], strict=True)]
    return [row[n] for row in m], [row[n + 1 :] for row in m]


def _begin(orbit: satpass.Orbit, place: satpass.Location, passes: list[Seen]) -> list[float]:
    """A first guess: how many seconds early or late each pass was, and a line through it."""
    early = []
    for p in passes:
        seconds = max(t for t, _, _ in p.looks) + 1
        curve = _curve(orbit, place, p.began, seconds)
        looks = [satdoppler.Look(t, hz, e, 0.0, 0.0) for t, hz, e in p.looks]
        around = median(hz for _, hz, _ in p.looks)
        got = satdoppler.fit(looks, curve, around, early=satdoppler.EARLY_S)
        if got and got.moments >= satdoppler.FEW:
            early.append((_minutes(orbit, _middle(p)), got.early * orbit.satrec.no_kozai / 60))
    if not early:
        return [0.0] * 4
    x, y = (sum(v) / len(early) for v in zip(*early, strict=True))
    var = sum((a - x) ** 2 for a, _ in early)
    slope = sum((a - x) * (b - y) for a, b in early) / var if var > 60**2 else 0.0
    slope = max(-3 * LOOSE[1], min(3 * LOOSE[1], slope))
    return [y - slope * x, slope, 0.0, 0.0]


def _curve(
    orbit: satpass.Orbit, place: satpass.Location, began: datetime, seconds: float
) -> satdoppler.Curve:
    step, margin = satdoppler.STEP_S, satdoppler.MARGIN_S
    n = int((seconds + 2 * margin) / step) + 2
    share = [orbit.doppler(place, began + timedelta(seconds=k * step - margin)) for k in range(n)]
    return satdoppler.Curve(orbit.name, -margin, step, share, 0.0, orbit.catnr)


def _fitted(
    orbit: satpass.Orbit, place: satpass.Location, passes: list[Seen]
) -> tuple[list[float], list[list[float]], float]:
    """(what to add to the elements, its covariance, the scatter in Hz)."""
    x = _begin(orbit, place, passes)
    small = (1e-5, 1e-9, 1e-5, 1e-5)
    scale = LOOSE
    inverse: list[list[float]] = []
    scatter = math.inf
    for _ in range(TURNS_FIT):
        rest, weight, scatter = _rest(orbit, place, passes, _shares(moved(orbit, x), place, passes))
        columns = []
        for j in range(4):
            y = list(x)
            y[j] += small[j]
            other, _, _ = _rest(orbit, place, passes, _shares(moved(orbit, y), place, passes))
            columns.append(
                [(a - b) / small[j] * scale[j] for a, b in zip(rest, other, strict=True)]
            )
        a = [
            [sum(w * p * q for w, p, q in zip(weight, columns[i], columns[j], strict=True))
             for j in range(4)]
            for i in range(4)
        ]  # fmt: skip
        b = [
            sum(w * p * r for w, p, r in zip(weight, columns[i], rest, strict=True))
            - x[i] / scale[i]
            for i in range(4)
        ]
        for i in range(4):
            a[i][i] += 1.0  # each may differ by about its LOOSE from what was published
        move, inverse = _solve(a, b)
        # Far from the answer a curve is no line: small steps.
        most = max(abs(m) for m in move)
        k = min(1.0, 0.3 / most) if most else 1.0
        x = [v + k * m * s for v, m, s in zip(x, move, scale, strict=True)]
        if most < 1e-6:
            break
    loose = max(1.0, scatter / SIGMA_HZ)
    cov = [[inverse[i][j] * scale[i] * scale[j] * loose**2 for j in range(4)] for i in range(4)]
    return x, cov, scatter


def _off(orbit: satpass.Orbit, place: satpass.Location, p: Seen) -> float | None:
    """How many seconds a pass was early against an orbit."""
    curve = _curve(orbit, place, p.began, max(t for t, _, _ in p.looks) + 1)
    looks = [satdoppler.Look(t, hz, e, 0.0, 0.0) for t, hz, e in p.looks]
    got = satdoppler.fit(looks, curve, median(hz for _, hz, _ in p.looks), early=satdoppler.EARLY_S)
    return got.early if got and got.early_error < 3 else None


def correct(orbit: satpass.Orbit, place: satpass.Location, passes: list[Seen]) -> Corrected:
    """The orbit that fits the passes best, with what it is worth."""
    passes = sorted((p for p in passes if len(p.looks) >= 6), key=lambda p: p.began)
    passes = [Seen(p.began, _some(p.looks), p.name) for p in passes][-MOST:]
    if len(passes) < FEWEST:
        raise NotEnough(f"{len(passes)} passes with a clear curve; it needs {FEWEST}")
    _, _, before = _rest(orbit, place, passes, _shares(orbit, place, passes))
    x, cov, after = _fitted(orbit, place, passes)
    minutes = _minutes(orbit, _middle(passes[-1]))
    n = orbit.satrec.no_kozai / 60  # rad a second
    error = cov[0][0] + 2 * minutes * cov[0][1] + minutes**2 * cov[1][1]
    out = Corrected(
        moved(orbit, x), len(passes), before, after,
        (x[0] + minutes * x[1]) / n, math.sqrt(max(0.0, error)) / n,
    )  # fmt: skip
    if len(passes) > FEWEST - 1:
        foretold, _, _ = _fitted(orbit, place, passes[:-1])
        out.told_before_s = _off(orbit, place, passes[-1])
        out.told_after_s = _off(moved(orbit, foretold), place, passes[-1])
    return out


def tle(orbit: satpass.Orbit) -> str:
    """Three lines that every program for satellites reads."""
    from sgp4.exporter import export_tle

    return "\n".join((satdoppler.plain(orbit.name)[:24], *export_tle(orbit.satrec))) + "\n"


def seen(doc: dict, name: str, began: datetime) -> Seen | None:
    """The looks at one satellite in a signals/doppler.json."""
    for t in doc.get("tracks") or []:
        if t.get("satellite") == name and (t.get("sure") or t.get("expected")):
            middle = float(doc["middle"])
            return Seen(began, [(float(s), middle + hz, float(e)) for s, hz, e, _ in t["looks"]])
    return None


def words(got: Corrected) -> list[str]:
    way = "ahead of" if got.ahead_s > 0 else "behind"
    out = [
        f"{got.passes} passes: the satellite is {abs(got.ahead_s):.1f} s (± "
        f"{max(got.ahead_error_s, 0.1):.1f} s) {way} its published orbit, "
        f"{abs(got.ahead_s) * satdoppler.SPEED:.0f} km",
        f"scatter about the curves: {got.before_hz:.0f} Hz with the published orbit, "
        f"{got.after_hz:.0f} Hz with the corrected one",
    ]
    if got.told_after_s is not None and got.told_before_s is not None:
        out.append(
            "the last pass, foretold from the others: "
            f"{abs(got.told_before_s):.1f} s off by the published orbit, "
            f"{abs(got.told_after_s):.1f} s by the corrected one"
        )
        if not got.better:
            out.append("so the published orbit is good enough: keep it")
    return out


# -- the satellite turns ----------------------------------------------------------------


def turning(looks: Iterable[Any]) -> tuple[float, float] | None:
    """(seconds, dB) between two strong moments of a signal, and half of the way from weak
    to strong. None when it is too short, or does not keep to one time.

    A look says how strong the signal was in one second, so nothing below 4 s is seen."""
    at = sorted((p.t, p.db) for p in looks)
    if len(at) < TURN_LOOKS or at[-1][0] - at[0][0] < TURN_SPAN_S:
        return None
    got = _period(at)
    if got is None:
        return None
    period, half, chance = got
    if chance > TURN_CHANCE or half < TURN_DB:
        return None
    # A Morse text repeats itself too, but a chance peak is in one half of the pass alone.
    middle = len(at) // 2
    for part in (at[:middle], at[middle:]):
        span = part[-1][0] - part[0][0]
        again = _strength(_level(part), period, span)
        if again < 0.4 * half:
            return None
    return round(period, 1), round(half, 1)


def _level(at: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The strength without what the distance does to it: a smooth line is taken off."""
    first, span = at[0][0], at[-1][0] - at[0][0] or 1.0
    x = [2 * (t - first) / span - 1 for t, _ in at]
    a = [[sum(v ** (i + j) for v in x) for j in range(5)] for i in range(5)]
    b = [sum(db * v**i for v, (_, db) in zip(x, at, strict=True)) for i in range(5)]
    line, _ = _solve(a, b)
    return [
        (t, db - sum(c * v**i for i, c in enumerate(line)))
        for v, (t, db) in zip(x, at, strict=True)
    ]


def _strength(at: list[tuple[float, float]], period: float, _span: float) -> float:
    """Half of the way from weak to strong with this period."""
    turn = math.tau / period
    c = sum(y * math.cos(turn * t) for t, y in at) / len(at)
    s = sum(y * math.sin(turn * t) for t, y in at) / len(at)
    return 2 * math.hypot(c, s)


def _period(at: list[tuple[float, float]]) -> tuple[float, float, float] | None:
    at = _level(at)
    span = at[-1][0] - at[0][0]
    power = sum(y * y for _, y in at) / len(at)
    if power <= 0:
        return None
    # Four steps for each period that fits once more into the pass.
    slow, fast = 3.0 / span, 1.0 / TURN_FROM_S
    n = int((fast - slow) * span * 4)
    tries = [slow + k * (fast - slow) / n for k in range(n + 1)] if n > 0 else []
    if not tries:
        return None
    best = max(tries, key=lambda f: _strength(at, 1 / f, span))
    for step in (0.5, 0.25, 0.12, 0.06):
        d = step * (fast - slow) / n
        best = max((best - d, best, best + d), key=lambda f: _strength(at, 1 / f, span))
    half = _strength(at, 1 / best, span)
    z = len(at) * half * half / (4 * power)  # of a periodogram (Lomb, Scargle)
    return 1 / best, half, min(1.0, (fast - slow) * span * math.exp(-z))


# -- over the weeks -----------------------------------------------------------------------


def weeks(notes: Iterable[dict]) -> list[dict]:
    """For each satellite: its passes in the order of time, and how its frequency moves."""
    rows: dict[str, list[dict]] = {}
    for note in notes:
        for t in note.get("doppler") or []:
            if t.get("satellite") and t.get("sure") and t.get("ppm") is not None:
                row = {
                    "time": note.get("time"),
                    "offset_hz": t["offset_hz"],
                    "ppm": t["ppm"],
                    "sunlit": t.get("sunlit"),
                }
                rows.setdefault(t["satellite"], []).append(row)
    out = []
    for name in sorted(rows):
        points = sorted((r for r in rows[name] if r["time"]), key=lambda r: r["time"])
        if points:
            out.append({"satellite": name, "points": points, "said": _moves(points)})
    return out


def _moves(points: list[dict]) -> str:
    hz = [p["offset_hz"] for p in points]
    many = f"{len(points)} pass{'' if len(points) == 1 else 'es'}"
    text = f"{many}, {median(hz):+.0f} Hz from its frequency"
    at = [datetime.fromisoformat(p["time"]).timestamp() / WEEK_S for p in points]
    if len(points) >= 5 and at[-1] - at[0] >= 1:
        # The middle of the slopes between all pairs: one odd pass does not turn it.
        pairs = [
            (hz[j] - hz[i]) / (at[j] - at[i])
            for i in range(len(at)) for j in range(i + 1, len(at)) if at[j] - at[i] > 1 / 7
        ]  # fmt: skip
        slope = median(pairs)
        rest = [h - slope * t for h, t in zip(hz, at, strict=True)]
        spread = 1.4826 * median(abs(r - median(rest)) for r in rest)
        if abs(slope) * (at[-1] - at[0]) > 2 * max(spread, 20.0):
            text += f", moving by {slope:+.0f} Hz a week"
        else:
            text += ", steady"
    sun = [p["offset_hz"] for p in points if (p["sunlit"] or 0) > 0.9 and p["sunlit"] is not None]
    dark = [p["offset_hz"] for p in points if p["sunlit"] is not None and p["sunlit"] < 0.1]
    if len(sun) >= 3 and len(dark) >= 3:
        text += f"; {median(sun) - median(dark):+.0f} Hz in the sun against the shadow"
    return text


# -- weather satellites --------------------------------------------------------------------


def carrier(
    followed: dict, orbit: satpass.Orbit, place: satpass.Location, began: datetime, freq: float
) -> dict | None:
    """One track as satdoppler.report has it, short, from the middle of a wide signal.

    followed: {"centre": Hz, "track": [[s, Hz from it], ...]} of `sdrdsp reduce`."""
    middle = float(followed["centre"])
    looks = [satdoppler.Look(float(t), middle + float(hz), 10.0, 0.0, 0.0)
             for t, hz in followed.get("track") or []]  # fmt: skip
    if len(looks) < 6:
        return None
    seconds = max(p.t for p in looks) + 1
    curve = _curve(orbit, place, began, seconds)
    curve.age = round(abs(orbit.age_days(began)), 1)
    got = satdoppler.fit(looks, curve, freq, early=satdoppler.EARLY_S)
    if got is None or got.moments < satdoppler.FEW or not got.fits():
        return None
    row: dict[str, Any] = {
        "satellite": orbit.name,
        "expected": True,
        "freq": round(got.sent),
        "rms_hz": round(got.rms),
        "moments": got.moments,
        "offset_hz": round(got.sent - freq),
        "ppm": round((got.sent - freq) / freq * 1e6, 2),
        "age_days": curve.age,
        "others": [],
        "sure": True,
    }
    if got.early_error < 2:
        row["early_s"] = round(got.early, 2)
        row["early_error_s"] = satdoppler._short(got.early_error)
    up = [k * 10.0 for k in range(int(seconds / 10) + 1)]
    lit = [orbit.sunlit(began + timedelta(seconds=s)) for s in up]
    row["sunlit"] = round(sum(lit) / len(lit), 2)
    return row
