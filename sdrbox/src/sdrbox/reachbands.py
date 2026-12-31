"""Every band and every source in one list, for the 3D reception map (reception.py).

The map draws one band at a time. An antenna is used on many, and what it does at
1090 MHz says nothing about 70 cm. So this part puts together, for each band and each
radio apart, everything the box received with a known place or direction, or with a
level alone:

    who and how far   aircraft, ships, APRS, ACARS, weather balloons, sensors (the cells
                      of the map), stations of WSPR and FT8 by their locator
    heard or not      aircraft that were there (reachmiss.py), senders on the registers
                      and repeater lists (reachfixed.py), GPS satellites and satellites of
                      recorded passes above the skyline, and what the experiment
                      known-senders looks for: time senders, Orbcomm, Iridium, Inmarsat
    level alone       repeaters and networks whose place nobody publishes, TETRAPOL cells

with the antenna and the radio, the gain, the time that was listened, and the sources
that brought nothing: because nobody listened, or although somebody did.

A steady sender (a transmitter, a repeater, a cell) is also a yardstick: its level before
and after a change of the antenna, on the same radio, needs no place at all.

Nothing here tunes a radio, and no service is asked. What stands between 380 and 400 MHz,
networks of the authorities, is counted and never listed: no place, no frequency, no name.
"""

from __future__ import annotations

import contextlib
import json
import math
import statistics
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

from . import coverage
from .invent import PanelError
from .reach3d import DEG, KM, LEVEL, LEVELS, TS, N, Place, sectors_of, who_bit, who_count
from .reach3d import WHO as MASK
from .reachparts import Decode, Part, day_of

WAYS = 12  # directions of 30 degrees
WAY_DEG = 360 // WAYS
RISE = (-90.0, 5.0, 15.0, 45.0, 90.0)  # elevation: near the horizon to overhead
TICK_S = 240.0  # the longest time one look at the running stations stands for
LOGS_S = 600.0  # between two readings of the WSPR and FT8 logs
ONE_SPOT_S = 900.0  # a station that two programs heard on one band in this time counts once
MAX_ROWS = 60_000  # of each table
MOST_LOOKS = 500  # at satellites, waiting for their orbits
AGAIN_S = 1800.0  # until the orbits are asked for again
AZ_STEP, EL_STEP = 10, 5  # degrees: how fine a satellite's place in the sky is kept
MAX_GAINS = 6  # of one band in the answer; the rest is one more
CLEAR_DEG = 2.0  # a satellite counts from so far above the skyline
NEAR = 0.6  # of the usual reach: an aircraft in sight this near should be heard
SAME_DB = 1.5  # a change of the level below this is none
SPREAD_DB = 6.0  # between the senders of one band: a change of direction, not of strength alone
OVERHEAD = (
    "gps",
    "sat",
    "orbcomm",
    "iridium",
    "inmarsat",
)  # heard over a wall that hides everything low
HIGHER = 2.0  # times the frequency: a wall may stop this band and let the other pass
WITHOUT = "Transmitters, repeaters and coast stations are not judged this time"
STEADY = 4  # senders heard before and after a change, to say something
LIMIT_DB = -6.0  # a direction this much below the rest is weak
QUIET_S = 1800.0  # of listening before a source counts as silent


class Band(NamedTuple):
    id: str
    name: str
    short: str
    low: float
    high: float


BANDS = (
    Band("lw", "Long wave, time senders", "Long wave", 30.0e3, 300.0e3),
    Band("160m", "160 m", "160 m", 1.8e6, 2.0e6),
    Band("80m", "80 m", "80 m", 3.5e6, 4.0e6),
    Band("60m", "60 m", "60 m", 5.2e6, 5.5e6),
    Band("40m", "40 m", "40 m", 7.0e6, 7.3e6),
    Band("30m", "30 m", "30 m", 10.1e6, 10.15e6),
    Band("20m", "20 m", "20 m", 14.0e6, 14.35e6),
    Band("17m", "17 m", "17 m", 18.06e6, 18.17e6),
    Band("15m", "15 m", "15 m", 21.0e6, 21.45e6),
    Band("12m", "12 m", "12 m", 24.89e6, 24.99e6),
    Band("10m", "10 m", "10 m", 28.0e6, 29.7e6),
    Band("6m", "6 m", "6 m", 50.0e6, 54.0e6),
    Band("4m", "4 m", "4 m", 70.0e6, 70.5e6),
    Band("fm", "FM radio, 88 to 108 MHz", "FM radio", 76.0e6, 108.0e6),
    Band("air", "Air band, 108 to 137 MHz", "Air band", 108.0e6, 137.0e6),
    Band("wx", "Satellites, 137 MHz", "137 MHz", 137.0e6, 138.0e6),
    Band("2m", "2 m, 144 to 148 MHz", "2 m", 144.0e6, 148.0e6),
    Band("vhf", "VHF, 148 to 174 MHz", "148 to 174 MHz", 148.0e6, 174.0e6),
    Band("dab", "DAB+, 174 to 240 MHz", "DAB+", 174.0e6, 240.0e6),
    Band("gov", "380 to 400 MHz", "380 to 400 MHz", 380.0e6, 400.0e6),
    Band("sonde", "Weather balloons, 400 to 406 MHz", "400 to 406 MHz", 400.0e6, 406.0e6),
    Band("uhf", "UHF, 406 to 430 MHz", "406 to 430 MHz", 406.0e6, 430.0e6),
    Band("70cm", "70 cm, 430 to 440 MHz", "70 cm", 430.0e6, 440.0e6),
    Band("uhf2", "UHF, 440 to 470 MHz", "440 to 470 MHz", 440.0e6, 470.0e6),
    Band("868", "862 to 928 MHz", "862 to 928 MHz", 862.0e6, 928.0e6),
    Band("1090", "Aircraft, 1090 MHz", "1090 MHz", 1030.0e6, 1095.0e6),
    Band("23cm", "23 cm", "23 cm", 1240.0e6, 1300.0e6),
    Band("inmarsat", "Inmarsat, 1525 to 1559 MHz", "Inmarsat", 1525.0e6, 1559.0e6),
    Band("gps", "GPS, 1575 MHz", "GPS", 1559.0e6, 1610.0e6),
    Band("iridium", "Iridium, 1616 to 1626.5 MHz", "Iridium", 1616.0e6, 1626.5e6),
)
BY_ID = {b.id: b for b in BANDS}
ORDER = {b.id: i for i, b in enumerate(BANDS)}


class Source(NamedTuple):
    label: str
    counts: str  # what `n` counts
    hz: float  # where it is, when no station says
    start: str  # how to begin with it
    unit: str = ""  # of its level
    who: str = "senders"


NETWORKS = "Decoders page, Networks across radios"
SOURCES = {
    "aircraft": Source("Aircraft (ADS-B)", "positions", 1090e6,
                       "Aircraft (ADS-B), with a 1090 MHz antenna", "dBFS at 100 km",
                       "aircraft"),
    "ground": Source("Aircraft on the ground", "positions", 1090e6, "", "dBFS at 100 km",
                     "aircraft"),
    "gps": Source("GPS satellites", "measurements", 1575.42e6,
                  "GPS panel: a sky check, with the box position set", "dB-Hz", "satellites"),
    "ships": Source("Ships (AIS)", "positions", 162e6, "Ships (AIS 162 MHz)", "dB at 10 km",
                    "ships"),
    "base": Source("AIS base stations", "messages", 162e6, "Ships (AIS 162 MHz)", "dB",
                   "stations"),
    "aprs": Source("APRS stations", "positions", 144.8e6, "APRS 144.800 MHz", "", "stations"),
    "digi": Source("APRS digipeaters", "packets", 144.8e6, "APRS 144.800 MHz", "", "digipeaters"),
    "acars": Source("Aircraft messages (ACARS)", "messages with a place", 131.725e6,
                    "Aircraft messages (ACARS)", "", "aircraft"),
    "sonde": Source("Weather balloons", "positions", 403e6,
                    "Experiment: radiosonde, about 1 and 13 o'clock", "", "balloons"),
    "fm": Source("FM transmitters", "looks that found one", 98e6, "Experiment: fm-stations",
                 "dB over the noise", "transmitters"),
    "dmr": Source("DMR repeaters", "looks that found one", 438.8e6,
                  f"Experiment: dmr, or {NETWORKS}", "dB over the noise", "repeaters"),
    "tetra": Source("TETRA base stations", "looks that found one", 420e6,
                    f"Experiment: tetra, or {NETWORKS}", "dB over the noise", "carriers"),
    "tetrapol": Source("TETRAPOL base stations", "looks that found one", 392e6,
                       f"{NETWORKS}, with the band 390 to 395 MHz", "dB over the noise",
                       "carriers"),
    "sat": Source("Satellites of recorded passes", "10 s steps heard", 137.9e6,
                  "a schedule that records satellite passes", "dB over the noise", "passes"),
    "nav": Source("VOR of airports", "looks that found one", 113e6,
                  "Experiment: known-senders, 108 to 118 MHz", "dB over the noise", "VOR"),
    "dab": Source("DAB+ transmitters", "looks that found one", 227.36e6,
                  "Experiment: known-senders, on a DAB+ block", "dB over the noise",
                  "transmitters"),
    "repeater": Source("FM repeaters", "looks that found one", 145.7e6,
                       "Experiment: known-senders, 145.7 or 438.8 MHz", "dB over the noise",
                       "repeaters"),
    "beacon": Source("Amateur beacons", "looks that found one", 432.45e6,
                     "Experiment: known-senders, 50.45, 144.45, 432.45 or 1296.85 MHz",
                     "dB over the noise", "beacons"),
    "ncdxf": Source("Short-wave beacons (NCDXF)", "times heard", 14.1e6,
                    "Experiment: known-senders, 14.1, 18.11, 21.15, 24.93 or 28.2 MHz",
                    "dB below 100 W and still heard", "beacons"),
    "time": Source("Time senders", "looks that found one", 77.5e3,
                   "Experiment: known-senders, 77.5 kHz (DCF77), 60 kHz (MSF) or 162 kHz",
                   "dB over the noise", "senders"),
    "orbcomm": Source("Orbcomm satellites", "looks that found one", 137.5e6,
                      "Experiment: known-senders, 137.5 MHz", "dB over the noise", "satellites"),
    "inmarsat": Source("Inmarsat satellites", "looks that found one", 1541.45e6,
                       "Experiment: known-senders, 1537.1, 1537.7 or 1541.45 MHz",
                       "dB over the noise", "satellites"),
    "iridium": Source("Iridium satellites", "looks that found one", 1626.27e6,
                      "Experiment: known-senders, 1626.27 MHz", "dB over the noise",
                      "satellites"),
    "sensors": Source("Sensors that send their place", "positions", 433.92e6,
                      "ISM sensors 433 MHz", "", "senders"),
    "wspr": Source("WSPR stations", "reports", 14.0956e6,
                   "a receiver for short wave with wsprd, WSJT-X or OpenWebRX+",
                   "dB as if sent with 1 W",
                   "stations"),
    "ft8": Source("FT8 and FT4 stations", "reports", 14.074e6,
                  "a receiver for short wave with WSJT-X, JTDX or OpenWebRX+", "dB", "stations"),
}  # fmt: skip
# From the log files of WSJT-X, JTDX and wsprd, and from OpenWebRX+ by the message log. The
# radio of these is not written down.
LOGS = {"wspr": "WSPR spots", "ft8": "FT8 spots"}
# What the cells of the map are here.
OF_KIND = {"adsb": "aircraft", "ground": "ground", "ais": "ships", "aprs": "aprs",
           "ism": "sensors", "acars": "acars", "other": "sonde"}  # fmt: skip
# The distance the level of a source is told for: a cell keeps it as if 1 km away.
AT_KM = {"aircraft": 100.0, "ground": 100.0, "ships": 10.0}
OF_FIXED = {"fm": "fm", "dmr": "dmr", "tetra": "tetra", "aprs": "digi", "ais": "base",
            "nav": "nav", "beacon": "beacon", "repeater": "repeater", "dab": "dab"}  # fmt: skip
OF_EXPERIMENT = {"fm-stations": "fm", "dmr": "dmr", "tetra": "tetra", "tetrapol": "tetrapol",
                 "radiosonde": "sonde", "wspr": "wspr"}  # fmt: skip
# What the experiment known-senders looks for on a frequency (LOOKS in sdrdsp/known).
KNOWN_AT = (
    ("time", 39e3, 163e3), ("ncdxf", 14.0985e6, 14.1015e6), ("ncdxf", 18.1085e6, 18.1115e6),
    ("ncdxf", 21.1485e6, 21.1515e6), ("ncdxf", 24.9285e6, 24.9315e6),
    ("ncdxf", 28.1985e6, 28.2015e6), ("beacon", 28.2015e6, 28.33e6), ("beacon", 50e6, 50.52e6),
    ("beacon", 70e6, 70.1e6), ("nav", 108e6, 118e6), ("orbcomm", 137e6, 138e6),
    ("beacon", 144.25e6, 144.5e6), ("repeater", 144.5e6, 148e6), ("dab", 174e6, 240e6),
    ("beacon", 432.25e6, 432.55e6), ("repeater", 430e6, 450e6), ("beacon", 1296e6, 1297.1e6),
    ("inmarsat", 1525e6, 1559e6), ("iridium", 1616e6, 1626.5e6),
)  # fmt: skip
# Senders of time signals on long wave: (name, Hz, latitude, longitude), as in
# sdrdsp/known/longwave.py. By day and by night they reach a lot further than DUE_KM.
TIME_SENDERS = (
    ("DCF77", 77500.0, 50.0167, 9.0),
    ("MSF", 60000.0, 54.9, -3.2667),
    ("WWVB", 60000.0, 40.6833, -105.05),
    ("JJY", 40000.0, 37.3667, 140.85),
    ("JJY", 60000.0, 33.4667, 130.1833),
    ("ALS162", 162000.0, 47.1667, 2.2),
)
DUE_KM = 1000.0
JUDGED = {"aircraft": 30, "gps": 6, "sat": 12, "fm": 2, "dmr": 2, "tetra": 2, "digi": 2,
          "base": 2, "nav": 2, "beacon": 2, "repeater": 2, "dab": 2, "orbcomm": 12,
          "iridium": 12}  # due in one direction, to say that it is weak  # fmt: skip
# The minutes of one aircraft, the snapshots of one satellite and the steps of one pass are
# heard or missed together: so many of them count as one for the chance.
TOGETHER = {"aircraft": 10.0, "gps": coverage.SKY_TOGETHER, "sat": 10.0, "orbcomm": 10.0,
            "iridium": 10.0}  # fmt: skip


def band_of(hz: float) -> Band | None:
    return next((b for b in BANDS if b.low <= hz < b.high), None)


def known_at(hz: float) -> str:
    """What the experiment known-senders looks for on a frequency, "" for nothing."""
    return next((kind for kind, low, high in KNOWN_AT if low <= hz <= high), "")


def way_of(az: float) -> int:
    return int(az % 360 // WAY_DEG)


def rise_of(deg: float) -> int:
    return next((i for i, top in enumerate(RISE[1:-1]) if deg < top), len(RISE) - 2)


# ---------------------------------------------------------------- what runs


def jobs_of(st: Any, freq: Callable[[Any], float | None]) -> list[tuple[str, float]]:
    """(sources, Hz) of what a running station listens to; several when it goes round. The
    sources are joined with +, and "" when it is something else."""
    from .netplan import PlanError, station_slices
    from .store import DECODER_KIND

    if st.run == "sdrdsp":
        command, name = st.extra.get("command"), str(st.extra.get("name"))
        if command == "netwatch":
            with contextlib.suppress(PlanError):
                return [("+".join(k.systems), k.hz) for k in station_slices(st.extra)]
            return []
        job = OF_EXPERIMENT.get(name, "") if command == "invent" else ""
        if command == "adsb":
            job = "aircraft"
    else:
        from .config import decoder_name

        kind = DECODER_KIND.get(decoder_name(st.decoder)) if st.decoder else None
        job = OF_KIND.get(kind or "", "") if kind != "other" else ""
    hz = freq(st) or (SOURCES[job].hz if job else None)
    if st.run == "sdrdsp" and st.extra.get("command") == "invent" and name == "known-senders":
        hz = hz or SOURCES["nav"].hz
        job = known_at(hz)
    if hz is None:
        return []
    if st.run == "sdrdsp" and st.extra.get("command") == "record" and 137e6 <= hz < 138e6:
        job = "sat"
    return [(job, float(hz))]


def gain_words(st: Any, applied: dict | None) -> str:
    """The setting a station runs with, as the gain panel says it."""
    if applied and applied.get("label"):
        return str(applied["label"])
    if getattr(st, "gain", None) is not None:
        return f"{st.gain:g} dB"
    return "automatic"


# ---------------------------------------------------------------- one source


class Tally:
    """What one source gave on one band and radio."""

    def __init__(self, source: str):
        self.source = source
        self.n = self.who = self.due = self.heard = self.unplaced = 0
        self.last: float | None = None
        self.levels: list[tuple[float, float]] = []  # (dB, weight)
        self.km: float | None = None
        self.within: float | None = None  # km: `due` counts what is nearer
        self.ways = [{"n": 0, "due": 0, "heard": 0, "km": None, "db": None, "limit": None}
                     for _ in range(WAYS)]  # fmt: skip
        self.rise = [[0, 0] for _ in RISE[1:]]  # heard, due
        self._grid = [[[0, 0] for _ in RISE[1:]] for _ in range(WAYS)]  # the same by direction
        self._off: list[list[float]] = [[] for _ in range(WAYS)]

    def seen(self, n: int, ts: float | None, km: float | None = None) -> None:
        self.n += n
        if ts is not None and n:
            self.last = max(self.last or 0.0, ts)
        if km is not None and n:
            self.km = max(self.km or 0.0, km)

    def toward(self, az: float, n: int = 0, km: float | None = None) -> None:
        w = self.ways[way_of(az)]
        w["n"] += n
        if km is not None and n:
            w["km"] = max(w["km"] or 0.0, km)

    def judge(self, az: float, deg: float | None, due: int, heard: int) -> None:
        """Of `due` that should be heard there, `heard` were."""
        w = self.ways[way_of(az)]
        w["due"] += due
        w["heard"] += heard
        self.due += due
        self.heard += heard
        own = self._grid[way_of(az)]
        for r in (own[0],) if deg is None else (own[rise_of(deg)], self.rise[rise_of(deg)]):
            r[0] += heard
            r[1] += due

    def off(self, az: float, db: float) -> None:
        """One sender's level against the usual one of its band."""
        self._off[way_of(az)].append(db)

    def told(self) -> dict:
        for w, off in zip(self.ways, self._off, strict=True):
            if len(off) >= 2:
                w["db"] = round(statistics.median(off), 1)
            w["km"] = None if w["km"] is None else round(w["km"], 1)
        weak, fine = weak_ways(self.source, self.ways, self._grid)
        level = _middle(self.levels)
        s = SOURCES[self.source]
        return {
            "id": self.source, "label": s.label, "counts": s.counts, "whom": s.who, "n": self.n,
            "who": self.who, "unplaced": self.unplaced, "last": self.last,
            "km": None if self.km is None else round(self.km, 1),
            "due": self.due, "heard": self.heard,
            "within_km": None if self.within is None else round(self.within),
            "level": None if level is None else round(level, 1), "unit": s.unit,
            "ways": self.ways if any(w["n"] or w["due"] for w in self.ways) else None,
            "rise": self.rise if any(r[1] for r in self.rise) else None,
            "weak": weak, "fine": fine,
        }  # fmt: skip


def _middle(pairs: list[tuple[float, float]]) -> float | None:
    if not pairs:
        return None
    half, run = sum(w for _, w in pairs) / 2, 0.0
    for v, w in sorted(pairs):
        run += w
        if run >= half:
            return v
    return None


def weak_ways(source: str, ways: list[dict],
              grid: list[list[list[int]]] | None = None) -> tuple[list[int], list[int]]:  # fmt: skip
    """(directions in which this source does clearly worse than elsewhere, those in which it
    does as well as usual). What lies between, and what the land hides, is neither."""
    enough = JUDGED.get(source)
    if enough is None:
        return [], []
    fair = coverage.fair_shares(grid or [[[w["heard"], w["due"]]] for w in ways], enough,
                       TOGETHER.get(source, 1.0))  # fmt: skip
    share = {i: s for i, (s, _) in fair.items()}
    usual = statistics.median(share.values()) if len(share) >= 4 else None
    weak, fine = [], []
    for i, w in enumerate(ways):
        if w["limit"] == "terrain":
            continue
        worse = (usual is not None and i in share and share[i] <= min(usual - 0.25, 0.67 * usual)
                 and fair[i][1] >= coverage.SURE)  # fmt: skip
        if worse or w["limit"] == "blocked" or (w["db"] is not None and w["db"] <= LIMIT_DB):
            weak.append(i)
        elif (share[i] >= usual - 0.1 if usual is not None and i in share
              else i in share or w["limit"] == "even"):  # fmt: skip
            fine.append(i)
    return weak, fine


# ---------------------------------------------------------------- the part


class Bands(Part):
    name = "bands"
    tables = ("bands_on", "bands_far", "bands_net", "bands_known")
    schema = """
        CREATE TABLE IF NOT EXISTS bands_on (
            setup INTEGER NOT NULL, day INTEGER NOT NULL, device TEXT NOT NULL,
            band TEXT NOT NULL, job TEXT NOT NULL, gain TEXT NOT NULL,
            seconds REAL NOT NULL, first REAL NOT NULL, last REAL NOT NULL,
            PRIMARY KEY (setup, day, device, band, job, gain)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS bands_far (
            setup INTEGER NOT NULL, day INTEGER NOT NULL, source TEXT NOT NULL,
            band TEXT NOT NULL, way INTEGER NOT NULL,
            n INTEGER NOT NULL, who INTEGER NOT NULL, level REAL NOT NULL,
            levels INTEGER NOT NULL, km REAL NOT NULL, ts REAL NOT NULL,
            PRIMARY KEY (setup, day, source, band, way)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS bands_net (
            setup INTEGER NOT NULL, day INTEGER NOT NULL, device TEXT NOT NULL,
            hz INTEGER NOT NULL, n INTEGER NOT NULL, level REAL NOT NULL,
            levels INTEGER NOT NULL, seconds REAL NOT NULL, ts REAL NOT NULL,
            PRIMARY KEY (setup, day, device, hz)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS bands_known (
            setup INTEGER NOT NULL, day INTEGER NOT NULL, device TEXT NOT NULL,
            source TEXT NOT NULL, band TEXT NOT NULL, az INTEGER NOT NULL, el INTEGER NOT NULL,
            n INTEGER NOT NULL, due INTEGER NOT NULL, who INTEGER NOT NULL, level REAL NOT NULL,
            levels INTEGER NOT NULL, km REAL NOT NULL, ts REAL NOT NULL,
            PRIMARY KEY (setup, day, device, source, band, az, el)) WITHOUT ROWID;"""
    kinds = ("other",)

    def __init__(self, engine: Any):
        super().__init__(engine)
        self.logs: tuple[Path, Path] | None = None  # of WSPR, of FT8
        self._on: dict[tuple, list] = {}  # key: [seconds, first, last]
        self._far: dict[tuple, list] = {}  # key: [n, who, level sum, levels, km, ts]
        self._net: dict[tuple, list] = {}  # key: [n, level sum, levels, seconds, ts]
        self._known: dict[tuple, list] = {}  # key: [n, due, who, level sum, levels, km, ts]
        self._sky: deque[tuple] = deque(maxlen=MOST_LOOKS)  # wait for the orbits
        self._orbits: Any = None
        self._asked = -math.inf  # when the orbits were not to be had
        self._counted: dict[str, float] = {}  # station: the time it is counted up to
        self._read_logs = -math.inf

    # -- collecting
    def read(self, decodes: list[Decode], setup_at: Callable[[float], int | None]) -> None:
        """TETRAPOL carriers of base stations: how many, how strong. The other networks and
        the transmitters are read by reachfixed.py."""
        num = coverage._num
        for d in decodes:
            v, result = d.data, d.data.get("result")
            if v.get("event") != "invent" or v.get("name") not in ("tetrapol", "known-senders"):
                continue
            setup = setup_at(d.ts)
            if setup is None or not isinstance(result, dict):
                continue
            at = (setup, day_of(d.ts), d.device)
            if v.get("name") == "known-senders":
                self._look(at, d.ts, v, result)
                continue
            self._cell(at, 0, d.ts, seconds=num(v.get("seconds")) or 0.0)  # it was looked for
            found = result.get("carriers")
            for c in found if isinstance(found, list) else []:
                hz = num(c.get("frequency_hz")) if isinstance(c, dict) else None
                if hz is not None and c.get("direction") != "up":
                    self._cell(at, round(hz / 2500) * 2500, d.ts, 1, num(c.get("level_db")))

    def _look(self, at: tuple, ts: float, v: dict, result: dict) -> None:
        """A look at senders whose place is known without a list (the others are read by
        reachfixed.py): time senders, short-wave beacons, satellites."""
        num, kind = coverage._num, result.get("kind")
        centre, rate = num(v.get("freq")), num(v.get("rate"))
        home = self.engine.home()
        if centre is None or rate is None or home is None:
            return
        found = result.get("senders")
        found = [s for s in found if isinstance(s, dict)] if isinstance(found, list) else []
        if kind == "ncdxf":
            for s in found:
                there, steps = (num(s.get("lat")), num(s.get("lon"))), num(s.get("steps"))
                if None not in there:
                    # 100 W, 10 W, 1 W and 0.1 W: the last one that was heard.
                    level = None if not steps else 10.0 * (steps - 1)
                    self._point(at, kind, centre, ts, str(s.get("call")), there, home, 1, 0, level)
        elif kind == "time":
            heard = {s.get("name"): num(s.get("level_db")) for s in found}
            for name, hz, lat, lon in TIME_SENDERS:
                due = (abs(hz - centre) <= 0.4 * rate
                       and coverage.distance_km(*home, lat, lon) <= DUE_KM)  # fmt: skip
                if due or name in heard:
                    self._point(at, kind, hz, ts, name, (lat, lon), home, int(name in heard),
                                int(due), heard.get(name))  # fmt: skip
        elif kind in ("orbcomm", "iridium", "inmarsat"):
            self._sky.append((at, ts, kind, centre, rate, num(v.get("seconds")) or 0.0, result))

    def _point(self, at: tuple, source: str, hz: float, ts: float, who: str,
               there: tuple[float, float], home: tuple[float, float], n: int, due: int,
               level: float | None) -> None:  # fmt: skip
        self._put(at, source, hz, ts, who, coverage.bearing_deg(*home, *there), None,
                  coverage.distance_km(*home, *there), n, due, level)  # fmt: skip

    def _put(self, at: tuple, source: str, hz: float, ts: float, who: str, az: float | None,
             el: float | None, km: float, n: int, due: int, level: float | None) -> None:  # fmt: skip
        band = band_of(hz)
        if band is None:
            return
        key = (*at, source, band.id, -1 if az is None else int(az % 360 // AZ_STEP),
               -1 if el is None else int(min(el, 89.9) // EL_STEP))  # fmt: skip
        v = self._known.setdefault(key, [0, 0, 0, 0.0, 0, 0.0, 0.0])
        v[0] += n
        v[1] += due
        if n:
            v[2] |= who_bit(who)
            v[5] = max(v[5], km)
        if n and level is not None:
            v[3] += level
            v[4] += 1
        v[6] = max(v[6], ts)

    def look_up(self, now: float) -> None:
        """Which satellites the looks since the last time heard, from their orbits."""
        from . import knownsky, satpass

        home, orbits = self.engine.home(), {}
        while self._sky:
            at, ts, kind, centre, rate, seconds, result = self._sky.popleft()
            if home is None:
                continue
            here = satpass.Location(*home, 0.0)
            start = coverage._num(result.get("t0"))
            points: list | None = None
            if kind == "inmarsat":
                points = knownsky.inmarsat(result, here, centre, rate)
            elif start is not None and seconds and now - start <= knownsky.MAX_AGE_S:
                if kind not in orbits:
                    orbits[kind] = self._group(knownsky.GROUP[kind])
                if orbits[kind]:
                    tell = getattr(knownsky, kind)
                    points = tell(result, orbits[kind], here, start, seconds)
            if points is None:  # heard, and nobody can say from where
                n = len(result.get("senders") or ())
                if n:
                    self._put(at, kind, centre, ts, "?", None, None, 0.0, 1, 0, None)
                continue
            for p in points:
                self._put(at, kind, centre, ts, p.name, p.az, p.el, 0.0, int(p.heard), 1, p.level)

    def _group(self, name: str) -> list:
        from . import satpass
        from .scheduler import ScheduleError, element_source

        try:
            if self._orbits is None:
                self._orbits = element_source(self.engine.manager.config)
            if self.engine.clock() < self._asked + AGAIN_S:
                return []
            found = self._orbits.group(name)
            if not found:
                self._asked = self.engine.clock()  # no network: not every minute
            self._orbits.errors.clear()
            return found
        except (satpass.SatError, ScheduleError, ValueError, AttributeError, OSError):
            return []  # no sgp4, or no file: what was heard counts without a direction

    def _cell(self, at: tuple, hz: int, ts: float, n: int = 0, level: float | None = None,
              seconds: float = 0.0) -> None:  # fmt: skip
        v = self._net.setdefault((*at, hz), [0, 0.0, 0, 0.0, 0.0])
        v[0] += n
        if level is not None:
            v[1] += level
            v[2] += 1
        v[3] += seconds
        v[4] = max(v[4], ts)

    def tick(self, now: float) -> None:
        """Which radio listens to what, and with which gain; more of the logs."""
        jobs = getattr(getattr(self.engine.manager, "supervisor", None), "jobs", None)
        running = {k for k, j in jobs().items() if j.state == "running"} if jobs else set()
        for name in running:
            self.count(name, now)
        for name in [k for k in self._counted if k not in running]:
            del self._counted[name]
        if self._sky:
            self.look_up(now)
        if now - self._read_logs >= LOGS_S:
            self._read_logs = now
            self.read_logs(now)

    def count(self, station: str, now: float | None = None, stopped: bool = False) -> None:
        """Add the time a station ran since it was last counted."""
        now = self.engine.clock() if now is None else now
        manager = self.engine.manager
        job = manager.supervisor.jobs().get(station)
        since = max(self._counted.get(station, 0.0), getattr(job, "started_at", now))
        if stopped:
            self._counted.pop(station, None)
        else:
            self._counted[station] = now
        st = manager.station(station)
        device = self.engine.device_of(station)
        setups = self.engine.history().setups()
        home = self.engine.home()
        setup = self.engine._setup_at(setups, home, now) if home else None
        seconds = min(now - since, TICK_S)
        if st is None or device is None or setup is None or seconds <= 0:
            return
        from .gain import station_freq

        gains = (getattr(manager, "extensions", None) or {}).get("gain")
        applied = gains._applied(station) if gains is not None else None
        label = gain_words(st, applied)
        what = jobs_of(st, lambda s: station_freq(s, getattr(manager, "config", None)))
        for source, hz in what:
            band = band_of(hz)
            if band is None:
                continue
            key = (setup["id"], day_of(now), device, band.id, source, label)
            with self._lock:
                v = self._on.setdefault(key, [0.0, since, now])
                v[0] += seconds / len(what)
                v[1], v[2] = min(v[1], since), max(v[2], now)

    def read_logs(self, now: float) -> None:
        """The stations of the WSPR and FT8 logs, and of OpenWebRX+ in the message log (kind
        `ham`), since the last reading. One that both have counts once."""
        from .trafficmap import ft8_log_spots, ham_spots, wspr_log_spots

        hist, home = self.engine.history(), self.engine.home()
        setups, store = hist.setups(), self.engine.store()
        if home is None or not setups or (self.logs is None and store is None):
            return
        kept = hist.fact("bands_logs") or {}
        since = {k: float(kept.get(k, now - 86400.0)) for s in LOGS for k in (s, f"{s}_messages")}
        # What was counted before is read again as far as a spot of now can be the same one.
        early = min(since.values()) - ONE_SPOT_S
        rows = store.rows("ham", early, until=now, newest=True)[::-1] if store else []
        for source in LOGS:
            from_log: list[dict] = []
            if self.logs is not None:
                from_log = (
                    wspr_log_spots(self.logs[0], early, now)
                    if source == "wspr"
                    else ft8_log_spots(self.logs[1], early, now, [])
                )
            heard = ham_spots(rows, source == "wspr")
            for name, found, others in (
                (source, from_log, [s for s in heard if s["time"] <= since[f"{source}_messages"]]),
                (f"{source}_messages", heard, from_log),
            ):
                new = [s for s in found if s["time"] > since[name]]
                also = defaultdict(list)
                for s in others:
                    also[s["call"], s["band"]].append(s["time"])
                for s in new:
                    if any(abs(t - s["time"]) < ONE_SPOT_S for t in also[s["call"], s["band"]]):
                        continue
                    setup = self.engine._setup_at(setups, home, s["time"])
                    if setup is not None:
                        self.spot(setup["id"], source, s, home)
                # A silent source moves on too, or each reading would go back further.
                since[name] = max([since[name], now - 86400.0, *(s["time"] for s in new)])
        hist.save(self.write, bands_logs=since)

    def spot(self, setup: int, source: str, s: dict, home: tuple[float, float]) -> None:
        """One station heard. WSPR says its power: its level as if it had sent with 1 W."""
        band = band_of((s.get("mhz") or 0.0) * 1e6)
        if band is None:
            return
        there = (s["lat"], s["lon"])
        km = coverage.distance_km(*home, *there)
        way = way_of(coverage.bearing_deg(*home, *there))
        v = self._far.setdefault((setup, day_of(s["time"]), source, band.id, way),
                                 [0, 0, 0.0, 0, 0.0, 0.0])  # fmt: skip
        v[0] += 1
        v[1] |= who_bit(s["call"])
        if s.get("snr") is not None:
            v[2] += s["snr"] - (s["dbm"] - 30 if source == "wspr" else 0)
            v[3] += 1
        v[4], v[5] = max(v[4], km), max(v[5], s["time"])

    def write(self, db: Any) -> None:
        with self._lock:
            on, self._on = self._on, {}
        db.executemany(
            "INSERT INTO bands_on VALUES (?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT (setup, day, device, band, job, gain) DO UPDATE SET"
            " seconds = seconds + excluded.seconds, first = min(first, excluded.first),"
            " last = max(last, excluded.last)",
            [(*k, *v) for k, v in on.items()],
        )
        db.executemany(
            "INSERT INTO bands_far VALUES (?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT (setup, day, source, band, way) DO UPDATE SET n = n + excluded.n,"
            " who = who | excluded.who, level = level + excluded.level,"
            " levels = levels + excluded.levels, km = max(km, excluded.km),"
            " ts = max(ts, excluded.ts)",
            [(*k, *v) for k, v in self._far.items()],
        )
        db.executemany(
            "INSERT INTO bands_net VALUES (?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT (setup, day, device, hz) DO UPDATE SET n = n + excluded.n,"
            " level = level + excluded.level, levels = levels + excluded.levels,"
            " seconds = seconds + excluded.seconds, ts = max(ts, excluded.ts)",
            [(*k, *v) for k, v in self._net.items()],
        )
        db.executemany(
            "INSERT INTO bands_known VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT (setup, day, device, source, band, az, el) DO UPDATE SET"
            " n = n + excluded.n, due = due + excluded.due, who = who | excluded.who,"
            " level = level + excluded.level, levels = levels + excluded.levels,"
            " km = max(km, excluded.km), ts = max(ts, excluded.ts)",
            [(*k, *v) for k, v in self._known.items()],
        )
        self._far.clear()
        self._net.clear()
        self._known.clear()

    def reset(self) -> None:
        self._on.clear()
        self._known.clear()
        self._sky.clear()
        self._far.clear()
        self._net.clear()

    def compact(self, db: Any, today: int) -> None:
        """Old days become weeks and months, as in the map itself."""
        from .reception import block

        held = (self._on, self._far, self._net, self._known)
        self._on, self._far, self._net, self._known = {}, {}, {}, {}
        for table, keys in (("bands_on", 6), ("bands_far", 5), ("bands_net", 4),
                            ("bands_known", 7)):  # fmt: skip
            for (day,) in db.execute(f"SELECT DISTINCT day FROM {table}").fetchall():
                if block(day, today) == day:
                    continue
                into = {"bands_on": self._on, "bands_far": self._far, "bands_net": self._net,
                        "bands_known": self._known}[table]  # fmt: skip
                for r in db.execute(f"SELECT * FROM {table} WHERE day = ?", (day,)).fetchall():
                    into[(r[0], block(day, today), *r[2:keys])] = list(r[keys:])
                # One day at a time: two of them may fall on the same block.
                self.write(db)
                db.execute(f"DELETE FROM {table} WHERE day = ?", (day,))
            while db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > MAX_ROWS:
                db.execute(f"DELETE FROM {table} WHERE day = (SELECT min(day) FROM {table})")
        self._on, self._far, self._net, self._known = held

    # -- answering
    def answer(self, days: int = 30, setup: int | None = None) -> dict:
        home, hist = self.engine._ready()
        fixed = next((p for p in self.engine.parts if p.name == "fixed"), None)
        without = None  # why the senders that never move are not in it
        if fixed is not None and fixed._made:
            try:
                fixed._fill_demo(hist)
            except PanelError as exc:
                without = str(exc)
        setups = hist.setups()
        index, place, first = self.engine._period(home, setups, setup, days)
        since = max(setups[index]["started"] if index >= 0 else 0.0,
                    self.engine.clock() - days * 86400 if days else 0.0)  # fmt: skip
        until = (setups[index]["until"] if index >= 0 else None) or math.inf

        def work() -> dict:
            if index < 0:
                return self._empty()
            book = Book(self, hist, setups[index], place, first or 0, since, until)
            book.without = without
            book.fill(fixed, days)
            return {
                "setup": setups[index]["id"], "days": days, "demo": self.engine.demo,
                "rise": list(RISE), "way_deg": WAY_DEG,
                "rows": book.rows(self._steady(hist, setups, index)), "idle": book.idle(),
                "without": book.without,
            }  # fmt: skip

        lists = fixed._lists()[1] if fixed is not None and not self.engine.demo else None
        out = self.cached(hist, ("bands", days, setup, lists, self._stamp()), work)
        if out["without"]:
            with self._lock:  # the next one who asks may have more luck
                self._kept.clear()
        return out | {"findings": findings(out["rows"])}

    def _empty(self) -> dict:
        return {"setup": None, "days": 0, "demo": self.engine.demo, "rise": list(RISE),
                "way_deg": WAY_DEG, "rows": [], "idle": Book.nothing(),
                "without": None}  # fmt: skip

    def _stamp(self) -> Any:
        """Changes with the GPS results and the antenna answers, which are not in the
        history."""
        path = getattr(getattr(self.engine.manager, "gps", None), "results", None)
        when = None
        if path is not None:
            with contextlib.suppress(OSError):
                when = Path(path).stat().st_mtime_ns
        return when, json.dumps([self.engine.antenna(d) for d in self.engine.radios()])

    def _steady(self, hist: Any, setups: list[dict], index: int) -> dict[tuple, dict]:
        """How much stronger the same steady senders arrive than with the antenna setup
        before, per band and radio. Their place need not be known, only that it stayed."""
        if index < 1:
            return {}
        now, old = setups[index], setups[index - 1]
        from .reception import MOVED_KM

        if coverage.distance_km(now["lat"], now["lon"], old["lat"], old["lon"]) > MOVED_KM:
            return {}
        both = (old["id"], now["id"])
        rows = self.rows(
            hist, "fixed_heard",
            "SELECT setup, device, kind, hz, who, sum(level) / sum(levels) FROM fixed_heard"
            " WHERE setup IN (?, ?) AND levels > 0 GROUP BY setup, device, kind, hz, who", both,
        ) + self.rows(
            hist, "bands_net",
            "SELECT setup, device, 'tetrapol', hz, '', sum(level) / sum(levels) FROM bands_net"
            " WHERE setup IN (?, ?) AND levels > 0 GROUP BY setup, device, hz", both,
        )  # fmt: skip
        levels: dict[tuple, dict[int, float]] = {}
        for number, *key, level in rows:
            levels.setdefault(tuple(key), {})[number] = level
        off: dict[tuple, list[float]] = defaultdict(list)
        for (device, _, hz, _), by in levels.items():
            band = band_of(hz)
            if band and len(by) == 2:
                off[band.id, device].append(by[now["id"]] - by[old["id"]])
        gains: dict[tuple, dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))
        for number, device, band_id, gain in self.rows(
            hist, "bands_on",
            "SELECT DISTINCT setup, device, band, gain FROM bands_on WHERE setup IN (?, ?)", both,
        ):  # fmt: skip
            gains[band_id, device][number].add(gain)
        out = {}
        for key, values in off.items():
            if len(values) < STEADY:
                continue
            of = gains[key]
            out[key] = {
                "n": len(values), "db": round(statistics.median(values), 1),
                "from": round(min(values), 1), "to": round(max(values), 1),
                "than": old["label"],
                # None: from a time when the gain was not written down.
                "other_gain": of[both[0]] != of[both[1]] if of[both[0]] and of[both[1]] else None,
            }  # fmt: skip
        return out

    def routes(self, app: Any, ask: Callable) -> None:
        from fastapi import Query

        from .reception import MAX_DAYS

        @app.get("/api/reception/bands")
        async def bands(days: int = Query(30, ge=0, le=MAX_DAYS), setup: int | None = None):
            return await ask(self.answer, days, setup)

    # -- the demo
    def demo(self, demo: Any, setups: list[int]) -> None:
        """Two radios of the made-up station: one stays on aircraft, the other goes round."""
        from .trafficmap import WsprLite, _demo_ft8, _demo_wspr, ft8_spots, wspr_spots

        moved = demo.now - demo.MOVED_DAYS_AGO * 86400
        first = demo.now - demo.DAYS * 86400
        one, two = demo.devices
        plan = (  # radio, band, source, hours a day, gain with each of the two setups
            (one, "1090", "aircraft", 23.5, ("42.1 dB", "42.1 dB")),
            (two, "2m", "aprs", 15.0, ("33.8 dB", "33.8 dB")),
            (two, "sonde", "sonde", 3.2, ("40.2 dB", "40.2 dB")),
            (two, "70cm", "sensors", 0.6, ("40.2 dB", "40.2 dB")),
            (two, "70cm", "dmr", 0.7, ("40.2 dB", "40.2 dB")),
            (two, "gov", "tetrapol", 0.4, ("40.2 dB", "40.2 dB")),
            (two, "fm", "fm", 0.1, ("14.4 dB", "8.7 dB")),
        )
        for k in range(int(demo.DAYS)):
            ts = first + (k + 0.4) * 86400
            i = int(ts >= moved)
            for device, band, source, hours, gains in plan:
                gain = "38.6 dB" if device == one and k >= demo.DAYS - 2 else gains[i]
                self._on[setups[i], day_of(ts), device, band, source, gain] = [
                    hours * 3600, ts, ts + hours * 3600]  # fmt: skip
        for i, ts in enumerate((moved - 86400, demo.now - 86400)):
            at = (setups[i], day_of(ts), two)
            for k in range(7):  # made-up cells, on frequencies nobody uses there
                self._cell(at, 399_000_000 + k * 100_000, ts, 40, 14.0 + 2.3 * k + 3.1 * i)
        for source, spots in (
            ("wspr", wspr_spots(_demo_wspr(demo.now), 0, math.inf, WsprLite)),
            ("ft8", ft8_spots(_demo_ft8(demo.now), 0, math.inf)),
        ):
            for s in spots:
                self.spot(setups[1], source, s, demo.home)


class Book:
    """All of one antenna setup and time, sorted by band and radio."""

    def __init__(self, part: Bands, hist: Any, setup: dict, place: Place, first: int,
                 since: float, until: float):  # fmt: skip
        self.part, self.engine, self.hist, self.place = part, part.engine, hist, place
        self.setup, self.first, self.since, self.until = setup, first, since, until
        self.tallies: dict[tuple[str, str], dict[str, Tally]] = {}
        # (band, radio): seconds, times and gains, and the seconds of each source there
        self.on: dict[tuple[str, str], dict] = {}
        self.listened: dict[str, float] = defaultdict(float)
        self.without: str | None = None  # why the senders that never move are missing

    def tally(self, source: str, hz: float, device: str) -> Tally | None:
        band = band_of(hz)
        if band is None:
            return None
        return self.tallies.setdefault((band.id, device), {}).setdefault(source, Tally(source))

    def _rows(self, table: str, what: str, group: str) -> list[tuple]:
        return self.part.rows(
            self.hist, table,
            f"SELECT {what} FROM {table} WHERE setup = ? AND day >= ? GROUP BY {group}",
            (self.setup["id"], self.first),
        )  # fmt: skip

    def fill(self, fixed: Any, days: int) -> None:
        self._time()
        self._cells()
        if fixed is not None:
            try:
                self._fixed(fixed)
            except PanelError as exc:  # its sums were refused: the rest is worth showing
                self.without = str(exc)
        self._cells_without_place()
        self._known_senders()
        self._logs()
        self._gps()
        self._passes(days)

    # -- the sources
    def _time(self) -> None:
        for device, band, job, gain, seconds, first, last in self._rows(
            "bands_on", "device, band, job, gain, sum(seconds), min(first), max(last)",
            "device, band, job, gain",
        ):  # fmt: skip
            o = self.on.setdefault((band, device), {"seconds": 0.0, "first": first, "last": last,
                                                    "gains": defaultdict(float)})  # fmt: skip
            o["seconds"] += seconds
            o["first"], o["last"] = min(o["first"], first), max(o["last"], last)
            o["gains"][gain] += seconds
            for source in job.split("+") if job else ():
                self.listened[source] += seconds

    def _looked(self, source: str, hz: float, device: str, seconds: float, last: float) -> None:
        """Time from before the box wrote down what it listened to, or from a radio that
        moves between slices: what the results themselves say."""
        band = band_of(hz)
        if band is None or not last:
            return
        o = self.on.setdefault((band.id, device), {"seconds": 0.0, "first": None, "last": last,
                                                   "gains": defaultdict(float)})  # fmt: skip
        o["seconds"] = max(o["seconds"], seconds)
        o["last"] = max(o["last"], last)
        self.listened[source] = max(self.listened[source], seconds, 1.0)

    def _sensors_hz(self, device: str) -> float:
        """Sensors send on 433 or on 868 MHz: where this radio listened most."""
        at = {
            b: o["seconds"] for (b, d), o in self.on.items() if d == device and b in ("70cm", "868")
        }
        return 868.3e6 if at and max(at, key=lambda b: at[b]) == "868" else SOURCES["sensors"].hz

    def _cells(self) -> None:
        """What the cells of the map hold: aircraft, ships, APRS, ACARS, balloons, sensors."""
        groups: dict[tuple[str, str], dict[tuple, list]] = {}
        for k, v in self.hist.cells(self.setup["id"], self.first).items():
            groups.setdefault((k[0], k[1]), {})[k] = v
        for (kind, device), cells in groups.items():
            source = OF_KIND[kind]
            hz = self._sensors_hz(device) if source == "sensors" else SOURCES[source].hz
            t = self.tally(source, hz, device)
            assert t is not None
            sight, agl = self.place.sight(device)
            mask, away = 0, 20 * math.log10(AT_KM.get(source, 1.0))
            for key, v in cells.items():
                t.seen(v[N], v[TS])
                mask |= v[MASK]
                if v[LEVELS] and key[5] == "direct" and source in AT_KM:
                    t.levels.append((v[LEVEL] / v[LEVELS] - away, v[LEVELS]))
            t.who = who_count(mask)
            sectors = sectors_of(cells, kind, sight, agl, self.place.ground_m)
            limits: list[list[str]] = [[] for _ in range(WAYS)]
            for s in sectors:
                az = (s["from_deg"] + s["to_deg"]) / 2
                t.toward(az, s["n"], s["reach_km"])
                limits[way_of(az)].append(s["limit"])
                if s["level_db"] is not None:
                    t.off(az, s["level_db"])
            for w, found in zip(t.ways, limits, strict=True):
                w["limit"] = next(
                    (x for x in ("blocked", "terrain", "even") if 2 * found.count(x) > len(found)),
                    None,
                )
            reach = [s["reach_km"] for s in sectors if s["reach_km"]]
            t.km = max(reach, default=None) or max(v[KM] for v in cells.values())
            solid = [s["reach_km"] for s in sectors
                     if s["reach_km"] and s["targets"] >= coverage.FEW]  # fmt: skip
            if kind == "adsb" and solid:
                self._watched(t, device, NEAR * statistics.median(solid))

    def _watched(self, t: Tally, device: str, within: float) -> None:
        """Minutes an aircraft was there, in direct sight and near, heard or not."""
        cells = self.hist.cells(self.setup["id"], self.first, "adsb", device, table="watched")
        for key, v in cells.items():
            if key[5] == "direct" and v[KM] <= within:
                t.within = within
                t.judge((key[2] + 0.5) * 5, v[DEG], v[N], v[LEVELS])

    def _fixed(self, fixed: Any) -> None:
        """Senders that never move, of the registers and lists and of those that say where
        they are; and those whose place nobody knows, by their level alone."""
        from .reachfixed import _should

        got = fixed.judged(self.hist, self.setup["id"], self.place, self.first)
        if got is None:
            return
        for device, kind, low, high, _, seconds, last in got.looks:
            source = OF_FIXED[kind]
            if source not in ("digi", "base"):  # their time is that of APRS and AIS
                self._looked(source, (low + high) / 2, device, seconds, last)
        for s in got.senders:
            if not s["n"] and not _should(s):
                continue
            t = self.tally(OF_FIXED[s["kind"]], s["hz"], got.radio[s["kind"]])
            if t is None:
                continue
            if s["n"]:
                t.who += 1
                t.seen(s["n"], s["ts"], s["km"])
                t.toward(s["az"], s["n"], s["km"])
                if s["level"] is not None:
                    t.levels.append((s["level"], 1))
                if s["against"] is not None:
                    t.off(s["az"], s["against"])
            if _should(s):
                t.judge(s["az"], None, 1, int(s["n"] > 0))
        others = [(r[1], r[2], *r[4:8], r[0]) for r in got.rows
                  if r[4] and r[0] != got.radio.get(r[1])]  # fmt: skip
        for kind, hz, n, level, levels, ts, device in [
            *((*u, got.radio[u[0]]) for u in got.unplaced), *others,
        ]:  # fmt: skip
            t = self.tally(OF_FIXED[kind], hz, device)
            if t is None:
                continue
            t.who += 1
            t.unplaced += 1
            t.seen(n, ts)
            if levels:
                t.levels.append((level / levels, 1))

    def _cells_without_place(self) -> None:
        for device, hz, n, level, levels, seconds, ts in self._rows(
            "bands_net", "device, hz, sum(n), sum(level), sum(levels), sum(seconds), max(ts)",
            "device, hz",
        ):  # fmt: skip
            if not hz:
                self._looked("tetrapol", SOURCES["tetrapol"].hz, device, seconds, ts)
                continue
            t = self.tally("tetrapol", SOURCES["tetrapol"].hz, device)
            assert t is not None
            t.who += 1
            t.unplaced += 1
            t.seen(n, ts)
            if levels:
                t.levels.append((level / levels, 1))

    def _known_senders(self) -> None:
        """Time senders, short-wave beacons and satellites that were looked for."""
        who: dict[tuple, int] = defaultdict(int)
        for device, source, band, az, el, n, due, mask, level, levels, km, ts in self.part.rows(
            self.hist, "bands_known",
            "SELECT device, source, band, az, el, n, due, who, level, levels, km, ts"
            " FROM bands_known WHERE setup = ? AND day >= ?", (self.setup["id"], self.first),
        ):  # fmt: skip
            toward = (az + 0.5) * AZ_STEP
            up = None if el < 0 else (el + 0.5) * EL_STEP
            t = self.tally(source, BY_ID[band].low, device)
            assert t is not None
            t.seen(n, ts, km or None)
            if levels:
                t.levels.append((level / levels, levels))
            who[source, band, device] |= mask
            t.who = who_count(who[source, band, device])
            if az < 0:
                t.unplaced = 1
                continue
            t.toward(toward, n, km or None)
            if due and (up is None or self._up(device, toward, up)):
                # A look tells one satellite once, so n is never more than due.
                t.judge(toward, up, due, min(n, due))

    def _logs(self) -> None:
        who: dict[tuple, int] = defaultdict(int)
        rows = self.part.rows(
            self.hist, "bands_far",
            "SELECT source, band, way, n, who, level, levels, km, ts FROM bands_far"
            " WHERE setup = ? AND day >= ?", (self.setup["id"], self.first),
        )  # fmt: skip
        for source, band, way, n, mask, level, levels, km, ts in rows:
            t = self.tally(source, BY_ID[band].low, LOGS[source])
            assert t is not None
            t.seen(n, ts, km)
            t.toward((way + 0.5) * WAY_DEG, n, km)
            who[source, band] |= mask
            t.who = who_count(who[source, band])
            if levels:
                t.levels.append((level / levels, levels))

    def _up(self, device: str, az: float, el: float) -> bool:
        """High enough over the land that way to be heard."""
        return el >= max(5.0, self.place.sight(device)[0].limit(az)[0] + CLEAR_DEG)

    def _gps(self) -> None:
        """Every GPS satellite is a sender at a known place that is always on."""
        num, who, off = coverage._num, defaultdict(set), []
        for e in self.engine._sky_entries(self.since):
            sky = e.get("sky")
            if not isinstance(sky, list) or not sky or e["time"] >= self.until:
                continue
            t = self.tally("gps", SOURCES["gps"].hz, str(e.get("device") or "?"))
            assert t is not None
            device = str(e.get("device") or "?")
            strength = {s.get("prn"): num(s.get("cn0_dbhz")) for s in e.get("satellites") or []
                        if isinstance(s, dict)}  # fmt: skip
            for s in sky:
                if not isinstance(s, dict):
                    continue
                az, el = num(s.get("azimuth")), num(s.get("elevation"))
                if az is None or el is None or not 0 <= el <= 90 or not self._up(device, az, el):
                    continue
                heard = bool(s.get("heard"))
                t.judge(az, el, 1, int(heard))
                if heard:
                    t.seen(1, e["time"])
                    t.toward(az, 1)
                    who[device].add(s.get("prn"))
                    db = strength.get(s.get("prn"))
                    if db is not None:
                        t.levels.append((db, 1))
                        off.append((t, az, el, db))
            t.who = len(who[device])
        usual = {id(t): _middle(t.levels) or 0.0 for t in {id(o[0]): o[0] for o in off}.values()}
        for t, az, el, db in off:  # low ones are weaker with every antenna
            if 15 <= el <= 60:
                t.off(az, db - usual[id(t)])

    def _passes(self, days: int) -> None:
        passes = (
            demo_passes(self.engine) if self.engine.demo else self.engine._sats(days, self.setup)
        )
        for p in passes:
            device = str(p.get("device") or "?")
            when = coverage._num(p.get("time"))
            if (when or 0.0) >= self.until:
                continue
            t = self.tally("sat", coverage._num(p.get("freq")) or SOURCES["sat"].hz, device)
            if t is None:
                continue
            up = [d for d in p["dots"] if self._up(device, d[0], d[1])]
            for az, el, heard, db in up:
                t.judge(az, el, 1, heard)
                if heard:
                    t.toward(az, 1)
                    if db is not None:
                        t.levels.append((db, 1))
            n = sum(d[2] for d in up)
            t.seen(n, when)
            t.who += bool(n)

    # -- the answer
    def rows(self, steady: dict[tuple, dict]) -> list[dict]:
        out = []
        for key in {*self.on, *(k for k, v in self.tallies.items() if v)}:
            band, device = BY_ID[key[0]], key[1]
            on = self.on.get(key)
            told = sorted((t.told() for t in self.tallies.get(key, {}).values()),
                          key=lambda s: list(SOURCES).index(s["id"]))  # fmt: skip
            told = [s for s in told if s["n"] or s["due"]]
            if not told and not (on and on["seconds"]):
                continue
            log = device in LOGS.values()
            gains = sorted(on["gains"].items(), key=lambda g: -g[1]) if on else []
            more = sum(s for _, s in gains[MAX_GAINS:])
            gains = gains[:MAX_GAINS] + ([("others", more)] if more else [])
            antenna = None
            if not log:
                a = self.engine.antenna(device)
                antenna = {k: a.get(k) for k in ("label", "type", "height_m", "place", "heading",
                                                 "answered")}  # fmt: skip
            out.append({
                "band": band.id, "name": band.name, "short": band.short, "low_hz": band.low,
                "high_hz": band.high, "device": device, "log": log, "antenna": antenna,
                "seconds": round(on["seconds"]) if on else None,
                "first": on["first"] if on else None,
                "last": max([on["last"] if on else 0.0, *(s["last"] or 0.0 for s in told)]) or None,
                "gains": [{"gain": g, "seconds": round(s)} for g, s in gains],
                "sources": told, "change": steady.get(key),
            })  # fmt: skip
        return sorted(out, key=lambda r: (-ORDER[r["band"]], r["device"]))

    @staticmethod
    def nothing(of: Iterable[str] | None = None) -> list[dict]:
        return [
            {"id": k, "label": s.label, "start": s.start, "state": "never", "seconds": 0}
            for k, s in SOURCES.items()
            if s.start and (of is None or k in of)
        ]

    def idle(self) -> list[dict]:
        """The sources that brought nothing: nobody listened, for too short, or although
        somebody did."""
        told = {t.source for by in self.tallies.values() for t in by.values() if t.n}
        if self.without:  # whether those were heard is not known
            told |= set(OF_FIXED.values())
        out = self.nothing([k for k in SOURCES if k not in told])
        for s in out:
            # Digipeaters and base stations are on the channel of APRS and of the ships.
            same = {"digi": "aprs", "base": "ships"}.get(s["id"], s["id"])
            s["seconds"] = round(self.listened.get(same, 0.0))
            if s["seconds"]:
                s["state"] = "silent" if s["seconds"] >= QUIET_S else "short"
        return out


# ---------------------------------------------------------------- in words


def spans(ways: Iterable[int]) -> list[tuple[int, int]]:
    """Directions that lie beside each other as (from, to) in degrees."""
    left = sorted(set(ways))
    if len(left) == WAYS:
        return [(0, 360)]
    out: list[list[int]] = []
    for w in left:
        if out and out[-1][1] == w:
            out[-1][1] = w + 1
        else:
            out.append([w, w + 1])
    if len(out) > 1 and out[0][0] == 0 and out[-1][1] == WAYS:
        out[0][0] = out.pop()[0]
    return [(a * WAY_DEG, b * WAY_DEG % 360) for a, b in out]


def span_words(ways: Iterable[int]) -> str:
    said = [
        f"between {a}° and {b or 360}° ({coverage.compass(a)} to {coverage.compass(b % 360)})"
        for a, b in spans(ways)
    ]
    return "B" + " and ".join(said)[1:]


def _list(words: Iterable[str]) -> str:
    got = list(dict.fromkeys(words))
    return got[0] if len(got) == 1 else f"{', '.join(got[:-1])} and {got[-1]}"


def _judges(rows: list[dict]) -> Iterator[tuple[dict, dict]]:
    for r in rows:
        for s in r["sources"]:
            if s["weak"] or s["fine"]:
                yield r, s


def findings(rows: list[dict]) -> list[dict]:
    """What several bands say together, and what changed: sentences for the page, the
    antenna survey and the command line."""
    out = []
    weak: list[dict[str, str]] = [{} for _ in range(WAYS)]  # band: its short name
    fine: list[dict[str, str]] = [{} for _ in range(WAYS)]
    able: dict[str, str] = {}
    for r, s in _judges(rows):
        able[r["band"]] = r["short"]
        for w in s["weak"]:
            weak[w][r["band"]] = r["short"]
        for w in s["fine"] if s["id"] not in OVERHEAD else ():
            fine[w][r["band"]] = r["short"]
    several: dict[tuple[str, ...], list[int]] = {}
    alone: dict[str, list[int]] = {}
    for i in range(WAYS):
        if len(weak[i]) > 1:
            several.setdefault(tuple(sorted(weak[i], key=lambda b: ORDER[b])), []).append(i)
        for b in weak[i] if len(weak[i]) == 1 else ():
            alone.setdefault(b, []).append(i)
    for bands, ways in several.items():
        names = _list(BY_ID[b].short for b in bands)
        out.append({"kind": "around", "ways": ways, "bands": list(bands), "text":
                    f"{span_words(ways)}, {names} are {'both' if len(bands) == 2 else 'all'} weaker "
                    "than elsewhere. What several "
                    "bands have in common is hardly one antenna's own pattern: look for a wall, "
                    "a mast, a roof or trees on that side."})  # fmt: skip
    for band, ways in alone.items():
        others = {b: n for w in ways for b, n in fine[w].items() if b != band}
        text = f"{span_words(ways)}, {BY_ID[band].short} is weaker than elsewhere"
        if others:
            text += f", and {_list(others.values())} {'is' if len(others) == 1 else 'are'} not. "
            if BY_ID[band].low > HIGHER * max(BY_ID[b].high for b in others):
                text += ("A wall, a roof or trees stop high frequencies before low ones, so it "
                         "can be those as well as the antenna, its place or its cable.")  # fmt: skip
            else:
                text += ("So the antenna on that band, its place or its cable is a more likely "
                         "cause than a wall.")  # fmt: skip
        else:
            text += ". No other band can tell for that side yet, so the cause stays open."
        out.append({"kind": "alone", "ways": ways, "bands": [band], "text": text})
    if len(able) > 1 and not out:
        out.append(
            {
                "kind": "even",
                "ways": [],
                "bands": list(able),
                "text": f"No direction is clearly weaker than the others in {_list(able.values())}.",
            }
        )
    for r in rows:
        c = r["change"]
        if not c:
            continue
        same = f"{r['short']} on {r['device']}: the same {c['n']} steady senders arrive"
        if abs(c["db"]) < SAME_DB:
            text = f"{same} as strong as with “{c['than']}”"
        else:
            more = "stronger" if c["db"] > 0 else "weaker"
            text = f"{same} {abs(c['db']):g} dB {more} than with “{c['than']}”"
        if c["to"] - c["from"] >= SPREAD_DB:
            text += (f" in the middle, single ones between {c['from']:+g} and {c['to']:+g} dB: "
                     "some directions won and others lost")  # fmt: skip
        text += "."
        if c["other_gain"]:
            text += " The gain was another one too, so this is not the antenna alone."
        out.append({"kind": "change", "ways": [], "bands": [r["band"]], "text": text})
    for r in rows:
        long = [g for g in r["gains"] if g["seconds"] >= 0.1 * (r["seconds"] or 1)]
        if len(long) > 1:
            out.append({"kind": "gain", "ways": [], "bands": [r["band"]], "text":
                        f"{r['short']} on {r['device']} ran with {len(long)} gains in this time "
                        f"({_list(g['gain'] for g in long)}): their levels are mixed here. "
                        "Start a new antenna setup when you change the gain, and they stay "
                        "apart."})  # fmt: skip
    return out


def _span(seconds: float) -> str:
    if seconds >= 7200:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 60:.0f} min" if seconds >= 120 else f"{seconds:.0f} s"


def lines(d: dict) -> Iterator[str]:
    """The same answer for the command line."""
    for r in d["rows"]:
        what = [f"listened {_span(r['seconds'])}"] if r["seconds"] else []
        what += [f"gain {g['gain']}" for g in r["gains"][:1]]
        if (a := r["antenna"]) and a["answered"]:
            what.insert(0, f"{a['label']}, {a['height_m']:g} m")
        yield f"{r['name']} on {r['device']}: {', '.join(what) or 'from its log'}"
        for s in r["sources"]:
            said = [f"{s['heard']:,} of {s['due']:,} heard ({100 * s['heard'] / s['due']:.0f} %)"
                    if s["due"] else f"{s['n']:,} {s['counts']}"]  # fmt: skip
            if s["who"]:
                said.append(f"{s['who']} {s['whom']}"
                            + (f", {s['unplaced']} of them somewhere" if s["unplaced"] else ""))  # fmt: skip
            if s["km"] is not None:
                said.append(f"up to {s['km']:.0f} km")
            if s["level"] is not None:
                said.append(f"typically {s['level']:.0f} {s['unit']}")
            if s["weak"]:
                said.append(f"weak {span_words(s['weak'])[0].lower()}{span_words(s['weak'])[1:]}")
            yield f"  {s['label']}: {', '.join(said)}"
    for f in d["findings"]:
        yield f"- {f['text']}"
    if d.get("without"):
        yield f"{WITHOUT}: {d['without']}"
    for state, words in (("silent", "Listened, and heard none"), ("never", "Nobody listened")):
        if left := [s["label"] for s in d["idle"] if s["state"] == state]:
            yield f"{words}: {', '.join(left)}"


# ---------------------------------------------------------------- the demo


def demo_passes(engine: Any) -> list[dict]:
    """Made-up passes of a weather satellite, seen by the made-up antenna of today."""
    import random

    from .receptiondemo import Demo

    rng, out = random.Random(3), []
    device = [*engine.radios(), "demo-1090", "demo-vhf"][1]
    for k, (rise_at, top, side) in enumerate(
        ((10, 72, 1), (350, 34, 1), (160, 55, -1), (190, 81, 1), (15, 24, -1), (175, 41, 1),
         (205, 63, -1), (340, 48, -1)),
    ):  # fmt: skip
        dots = []
        for i in range(1, 78):
            part = i / 78
            el = top * math.sin(math.pi * part) ** 1.4
            az = (rise_at + side * 180 * (0.5 + 0.5 * math.tanh(3.2 * (part - 0.5)))) % 360
            db = 9 + 14 * math.sin(math.radians(el)) ** 0.6 + Demo.pattern(1, az, el)
            db += rng.gauss(0, 1.5)
            dots.append([round(az, 1), round(el, 1), int(db > 6.5), round(db, 1)])
        out.append({"satellite": "made up", "freq": 137.9e6, "device": device,
                    "time": engine.clock() - (k + 1) * 43_000, "dots": dots})  # fmt: skip
    return out
