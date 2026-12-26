"""Radio noise of power lines, railways, substations, wind turbines and solar plants.

Every level is an estimate with a stated origin (docs/rf-map.md, "Power lines,
railways and plants"):

    formula    CISPR TR 18-3 for lines of 200 kV and more
    measured   a published measurement
    limit      only an emission limit is published. The limit is the upper end,
               and the estimate sits MARGIN_DB below it
    guess      nothing usable was found

Levels are Fa, dB above thermal noise (ITU-R P.372), as a mean (rms) level.
Published field strengths come with a bandwidth and a detector: `fa_db` turns
them into Fa. The spread is part of each level, never hidden.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

SILENT = -200.0  # dB: nothing to add
NARROW_HZ, WIDE_HZ = 9e3, 120e3  # CISPR bandwidths below and above 30 MHz
FREE_SPACE_DB = 51.5  # dBuA/m to dBuV/m: 377 ohm
# Mean level of corona noise below a quasi-peak reading, and below a peak
# reading (LWA memo 168, table 2: rms -10 dB, peak +5 dB against quasi-peak).
QUASI_PEAK_DB, PEAK_DB = 10.0, 15.0
# Published emissions sit below their limits. Wind turbines: 10 to 20 dB below
# CISPR 11 (Bundesnetzagentur report G001/00339/15, quoted in arXiv:1812.04731).
# The same margin is taken for solar plants and substations, for want of a number.
MARGIN_DB = 15.0


@dataclass(frozen=True)
class Source:
    """What one kind of line or plant is taken to radiate, and how well that is known."""

    label: str
    basis: str  # formula, measured, limit or guess
    down: float  # dB: the lower and upper end around the estimate
    up: float
    note: str


HIGH = Source(
    "Power lines from 200 kV",
    "formula",
    5.0,  # ten per cent on the gradient at the conductors
    20.0,  # heavy rain: 17 to 25 dB (CISPR TR 18-3, 5.2)
    "CISPR TR 18-3, fair weather. Heavy rain reaches the upper end.",
)
SPARKING = Source(
    "Power lines below 200 kV",
    "measured",
    10.0,  # two lines measured by Pakala lie 22 dB apart (NTIA 96-330, table 3)
    10.0,
    "Mean of five 115 kV lines (OT Report 74-38). A line in good order is quieter.",
)
RAIL = Source(
    "Railways, trams and trolleybuses",
    "measured",
    10.0,
    20.0,  # the reference in the report holds the noise of its own receiver
    "Metro cars at full power against the ambient (NBSIR 82-1669). Quiet between trains.",
)
STATION = Source(
    "Substations from 76 kV",
    "limit",
    MARGIN_DB,
    MARGIN_DB,
    "At most the limit of ICES-004, fair weather.",
)
KIOSK = Source("Smaller substations", "guess", MARGIN_DB, MARGIN_DB, "No measurement found.")
TURBINE = Source(
    "Wind turbines", "limit", MARGIN_DB, MARGIN_DB, "At most the limit of CISPR 11 on site."
)
TURBINE_UHF = Source(
    "Wind turbines",
    "measured",
    10.0,
    7.0,  # one entry in the report's table 9 is 7 dB above its stated maximum
    "Strongest of 14 turbines (ECC Report 321).",
)
SOLAR = Source(
    "Solar plants", "limit", MARGIN_DB, MARGIN_DB, "At most the limit of CISPR 11 on site."
)


def fa_db(dbuv_m, freq: float, bandwidth: float):
    """Fa of a mean field strength in a bandwidth: P.372's E = Fa + 20 log f + B - 95.5."""
    return dbuv_m - 20 * math.log10(freq / 1e6) - 10 * math.log10(bandwidth) + 95.5


def _bandwidth(freq: float) -> float:
    return NARROW_HZ if freq < 30e6 else WIDE_HZ


def _fall(dist, start: float, freq: float, near: float) -> np.ndarray:
    """dB lost from `start` metres outward: `near` dB per decade, then 40 beyond
    five wavelengths or 100 m, where the ground wave and the reflection from the
    ground take over (checked against table 1 of TNO's paper, see the tests)."""
    d = np.maximum(dist, start)
    turn = max(100.0, 5 * 299_792_458.0 / freq)
    return near * np.log10(np.minimum(d, turn) / start) + 40 * np.log10(np.maximum(d / turn, 1.0))


# --- lines of 200 kV and more ------------------------------------------------

# Highest gradient at the conductors (kV/cm) and their radius (cm) of usual lines,
# from the voltage up: a twin bundle at 380 kV, single conductors at 220 kV.
CONDUCTORS = ((300.0, 15.5, 1.6), (200.0, 14.5, 1.4))


def corona_dbuv(kv: float, dist_m, freq: float) -> np.ndarray:
    """Field of a line of 200 kV or more in fair weather, dBuV/m quasi-peak in 9 kHz.

    Level: CISPR TR 18-3 (2010), 5.3, the CIGRE formula for 200 to 765 kV at
    0.5 MHz and 20 m. Frequency: the usual log-squared curve, and from 10 MHz
    on the 20 dB per decade of the television bands (LWA memo 168, which has
    the same curve for direct current). Distance: 33 dB per decade, between
    the 20 beside the line and the 40 far away of that memo.
    """
    level = next(3.5 * g + 12 * r - 30 for low, g, r in CONDUCTORS if kv >= low)
    f = max(freq, 0.15e6) / 1e6
    shape = 5 - 10 * math.log10(10 * min(f, 10.0)) ** 2 - 20 * math.log10(max(f / 10.0, 1.0))
    d = np.maximum(np.asarray(dist_m, float), 20.0)
    return level + shape - 33 * np.log10(d / 20.0)


def _corona(kv: float, d: np.ndarray, freq: float) -> np.ndarray:
    f = max(freq, 0.15e6)
    return fa_db(corona_dbuv(kv, d, freq) - QUASI_PEAK_DB, f, NARROW_HZ)


# --- lines below 200 kV: sparks at loose and dirty parts ----------------------


def _sparks(d: np.ndarray, freq: float) -> np.ndarray:
    """OT Report 74-38 (Spaulding and Disney, 1974), 4.1.2, rms, 0.25 to 250 MHz.

    Under five 115 kV lines, 16 m away, the mean falls 27.7 dB per decade of
    frequency. NTIA Report 96-330 extends that line to 1 GHz and finds about
    0 dB there: 83 dB at 1 MHz. Such a line at 102 MHz equals business,
    residential and rural surroundings at 130, 180 and 240 m: 13.5 dB per
    decade from the line out to 240 m, and 36 between those three points.
    """
    d = np.maximum(d, 16.0)
    level = 83.0 - 27.7 * math.log10(max(freq, 0.25e6) / 1e6)
    return (
        level
        - 13.5 * np.log10(np.minimum(d, 240.0) / 16.0)
        - 36 * np.log10(np.maximum(d / 240.0, 1.0))
    )


# --- railways -----------------------------------------------------------------


def _rail_slope(freq: float) -> float:
    """dB per decade of distance near the track: EN 50121-2:2017, n x 20 log D."""
    steps = ((0.4e6, 36.0), (1.6e6, 33.0), (110e6, 24.0))
    return next((slope for top, slope in steps if freq < top), 20.0)


def _rail(d: np.ndarray, freq: float) -> np.ndarray:
    """NBSIR 82-1669 (Adams, 1982): metro cars at full power, 16 m from the track,
    10 kHz: 10 dB above the ambient from 1 to 3 MHz, 5 dB from 4 to 7 MHz, only
    short impulses above 8 MHz. The report has the ambient of a remote site and
    no number for it: P.372's rural noise is taken, so the level is a low one.
    """
    level = 67.2 + 10 - 27.7 * math.log10(max(freq, 0.15e6) / 1e6)
    level -= 10.3 * math.log10(max(freq, 0.15e6) / 1.73e6)  # 5 dB less at 5.3 MHz
    return level - _fall(d, 16.0, freq, _rail_slope(freq))


def rail_peak_limit_db(dist_m: float, freq: float) -> float | None:
    """The most that a train may reach in short peaks, or None above 30 MHz.

    EN 50121-2 / IEC 62236-2, figure 1: peak in 9 kHz at 10 m. The numbers at
    its highest curve are 75 dBuA/m at 150 kHz and 25 dBuA/m at 30 MHz, read
    from the text of a preview and not from the drawing.
    """
    if not 0.15e6 <= freq <= 30e6:
        return None
    h = 75 - 50 * math.log10(freq / 0.15e6) / math.log10(200)
    return float(
        fa_db(h + FREE_SPACE_DB, freq, NARROW_HZ)
        - _fall(np.asarray(dist_m, float), 10.0, freq, _rail_slope(freq))
    )


# --- substations --------------------------------------------------------------

# ICES-004 issue 5 (Canada, 2022), table 2, 76 to 200 kV: dBuA/m quasi-peak in
# 9 kHz, 15 m from the property line. Higher classes add a constant.
STATION_LIMIT = (
    (0.15, 0.87), (0.5, -2.53), (1.0, -4.58), (2.0, -6.68), (3.0, -8.13),
    (5.0, -10.33), (10.0, -14.35), (20.0, -20.43), (30.0, -26.23),
)  # fmt: skip
STATION_CLASS = ((600.0, 14.0), (400.0, 11.0), (300.0, 7.0), (200.0, 4.0), (0.0, 0.0))
STATION_FROM_KV = 76.0


def _station_limit(kv: float, d: np.ndarray, freq: float) -> np.ndarray:
    f = min(max(freq / 1e6, 0.15), 30.0)
    at, level = zip(*STATION_LIMIT, strict=True)
    h = float(np.interp(math.log10(f), [math.log10(x) for x in at], level))
    h += next(add for above, add in STATION_CLASS if kv > above)
    h -= 20 * math.log10(max(freq / 30e6, 1.0))  # like the lines
    # Table 3 of the standard: 18.25 dB less at 60 m, 30 dB per decade.
    fall = 30 * np.log10(np.maximum(d, 15.0) / 15.0)
    mean = h + FREE_SPACE_DB - QUASI_PEAK_DB
    return fa_db(mean, max(freq, 0.15e6), NARROW_HZ) - fall


def _kiosk(d: np.ndarray, freq: float) -> np.ndarray:
    return (
        30.0 - 16 * np.log10(np.maximum(d, 15.0) / 30.0) - 20 * math.log10(max(freq, 0.5e6) / 1e6)
    )


# --- wind turbines and solar plants -------------------------------------------

# CISPR 11:2024, table 20: class A, group 1, measured on site at 30 m, over
# 20 kVA. dBuV/m quasi-peak in 9 kHz, from 30 MHz in 120 kHz; below 30 MHz the
# table has dBuA/m, 51.5 dB lower. Nothing published above 1 GHz: taken on.
ON_SITE = ((0.49e6, 65.0), (3.95e6, 55.0), (20e6, 40.0), (30e6, 30.0), (230e6, 30.0))
ON_SITE_ABOVE = 37.0


def _on_site_limit(d: np.ndarray, freq: float) -> np.ndarray:
    """Converters send steady lines: quasi-peak and rms are the same."""
    e = next((level for top, level in ON_SITE if freq < top), ON_SITE_ABOVE)
    return fa_db(e, max(freq, 0.15e6), _bandwidth(freq)) - _fall(d, 30.0, freq, 20.0)


TURBINE_UHF_HZ = 600e6


def _turbine_uhf(d: np.ndarray, freq: float) -> np.ndarray:
    """ECC Report 321 (2020), rms from about 150 m: at most -147 dBW/Hz at
    610 MHz and -150 at 1413 MHz, as power of an isotropic source."""
    eirp = -147 - 8.2 * math.log10(freq / 610e6)
    at_30_m = eirp + 204 - 20 * math.log10(4 * math.pi * 30.0 * freq / 299_792_458.0)
    return at_30_m - _fall(d, 30.0, freq, 20.0)


# --- all of them --------------------------------------------------------------


def estimate(kind: str, kv: float, dist_m, freq: float) -> tuple[Source | None, np.ndarray]:
    """(what the level rests on, dB above thermal) at a distance. None: silent."""
    d = np.asarray(dist_m, float)
    if kind == "power_line":
        if kv >= 200:
            return HIGH, _corona(kv, d, freq)
        if kv < 1:  # too little voltage for a spark through air
            return None, np.full(d.shape, SILENT)
        return SPARKING, _sparks(d, freq)
    if kind == "railway":
        return RAIL, _rail(d, freq)
    if kind == "substation":
        if kv < STATION_FROM_KV:
            return KIOSK, _kiosk(d, freq)
        return STATION, _station_limit(kv, d, freq) - MARGIN_DB
    if kind == "wind_turbine" and freq >= TURBINE_UHF_HZ:
        return TURBINE_UHF, _turbine_uhf(d, freq)
    return (TURBINE if kind == "wind_turbine" else SOLAR), _on_site_limit(d, freq) - MARGIN_DB


def same_level(kind: str, kv: float) -> tuple[str, float]:
    """Kind and voltage that stand for every line or plant with the same estimate."""
    if kind == "power_line":
        return kind, next((v for v in (*(c[0] for c in CONDUCTORS), 1.0) if kv >= v), 0.0)
    if kind == "substation":
        if kv < STATION_FROM_KV:
            return kind, 0.0
        above = next(v for v, _ in STATION_CLASS if kv > v)
        return kind, max(above + 1.0, STATION_FROM_KV)
    return kind, 0.0


def line_noise_db(kind: str, kv: float, dist_m, freq: float) -> np.ndarray:
    """Noise (dB above thermal) near a line, railway or plant; -200 where it is below thermal."""
    _, level = estimate(kind, kv, dist_m, freq)
    return np.where(level > 0, level, SILENT)


def corners(line: dict) -> list:
    """Every known point of a line, or of a plant and its outline."""
    return [*line["points"], *(p for part in line.get("outline") or [] for p in part)]


TABLE_M = 30.0


def table(lines: list[dict], freq: float) -> list[dict]:
    """How loud each kind among these lines is at 30 m, how sure that is and why."""
    rows: dict[tuple, dict] = {}
    for ln in lines:
        kind, kv = ln["kind"], float(ln.get("kv") or 110)
        source, level = estimate(kind, kv, TABLE_M, freq)
        if source is None:
            continue
        db = float(level)
        row = rows.setdefault((source.label, source.basis), {
            "label": source.label, "basis": source.basis, "note": source.note, "at_m": TABLE_M,
            "count": 0, "db": db, "low_db": db - source.down, "high_db": db + source.up,
        })  # fmt: skip
        row["count"] += 1
        if db > row["db"]:  # several voltages: the loudest
            row.update(db=db, low_db=db - source.down, high_db=db + source.up)
        if source is RAIL:
            row["peak_limit_db"] = rail_peak_limit_db(TABLE_M, freq)
    return sorted(rows.values(), key=lambda r: -r["db"])
