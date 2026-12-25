#!/usr/bin/env python3
"""Real measurements of a box, made fit for the public website.

The website (tools/make_site.py) shows where real antennas heard aircraft and
how real radios answered to more gain. Their owner's address must not come
with it. Run this on the box, look at the file it writes, then commit it:

    python3 tools/site_capture.py coverage --messages /var/lib/sdrbox/messages.db \\
        --stations /etc/sdrbox/stations.yaml --heard "RTL-SDR=adsb" \\
        --heard "bladeRF x115=adsb-blade" --out site/captures/coverage.json
    python3 tools/site_capture.py gain --tuning /var/lib/sdrbox/gain/tuning.json \\
        --out site/captures/gain.json
    python3 tools/site_capture.py waterfall --recording /srv/sdr/iq/x.sigmf-meta \\
        --radio "Airspy R2" --kind dab --gain "15 dB" --out site/captures/waterfall.json
    python3 tools/site_capture.py check site/captures/*.json

Everything is opened read-only and no radio is used. What leaves the box:

coverage
  - squares of about 11 by 11 km on a fixed grid, 1 km high, and in each one
    a rough number of receptions (a power of the square root of ten)
  - only squares where two or more aircraft were heard, at least 3 km up and
    25 km or more from the drawn antenna: what flies low and near tells most
    about where an antenna stands
  - a random spot in a public district (SPOTS) as the place of the antenna,
    drawn again when it is close to the real one
  - the month, the number of days and a rounded total
gain
  - per kind of radio and band, the noise floor at each gain step
waterfall
  - a small picture of one signal meant for everybody (KINDS): a DAB+ ensemble,
    an FM broadcast station or an amateur beacon, never another band
  - how wide and long it is, the kind of radio, the gain and the month. Not the
    frequency, which would name the station. A row lasts half a second or more, so
    neither Morse nor speech can be read from it

Not in the files: the position of the antenna, its distance to anything,
levels of single senders, terrain, times, addresses, callsigns, station names
and serial numbers. `check` refuses any key or value it does not know; the
build and the tests run it too.

The aircraft stay where they flew. So the map is true to within a square, and
the mark in its middle is not the antenna. The region does show: nobody can
take that out of a coverage map.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import math
import random
import re
import sqlite3
import sys
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "sdrbox" / "src")]

FORMAT = 1
GRID_LAT, GRID_LON, GRID_M = 0.1, 0.15, 1000  # degrees, degrees, metres
MIN_AIRCRAFT = 2
MIN_LAYER, MAX_LAYER = 3, 14  # times GRID_M: from 3 km to under 15 km
NEAR_KM, FAR_KM = 25.0, 500.0
MAX_STEP = 12  # 10 ** (12 / 2) receptions in one square
MIN_SQUARES = 50
SPOT_STEP = 0.002  # degrees: the spot is a district, not a house
AWAY_KM = 1.5  # the spot keeps this far from the antenna
REGION_KM = 25.0  # and the antenna must be in that region, or the map makes no sense
RADIOS = ("RTL-SDR", "Airspy R2", "HackRF One", "bladeRF x115")
# Where the drawn antenna may stand: an outline (lat, lon) of districts.
SPOTS = {
    "Geneva, right bank": (
        (46.2105, 6.1445),
        (46.2195, 6.1480),
        (46.2390, 6.1420),
        (46.2340, 6.1180),
        (46.2300, 6.0860),
        (46.2165, 6.0900),
        (46.2095, 6.1200),
    ),
}
COVERAGE = {"format", "place", "spot", "grid", "captures"}
CAPTURE = {"radio", "month", "days", "receptions", "squares"}
GAIN = {"format", "month", "tunes"}
TUNE = {"radio", "band", "through", "picked", "steps"}
THROUGH = ("", "xb200", "biastee", "direct")  # what stood in front of the radio
DRIVERS = {
    "rtlsdr": "RTL-SDR",
    "airspy": "Airspy R2",
    "hackrf": "HackRF One",
    "bladerf": "bladeRF x115",
}
# Signals for everybody: name, where they are sent (Hz), and how much to show of it.
BEACONS = (
    *((f - 1000, f + 1000) for f in (14_100_000, 18_110_000, 21_150_000, 24_930_000, 28_200_000)),
    (144_400_000, 144_490_000),
    (432_400_000, 432_490_000),
    (1_296_800_000, 1_296_994_000),
)
KINDS = {
    "dab": (((174_000_000, 240_000_000),), 2_000_000),
    "fm": (((87_500_000, 108_000_000),), 400_000),
    "beacon": (BEACONS, 10_000),
}
WATERFALLS = {"format", "waterfalls"}
WATERFALL = {"radio", "kind", "month", "gain", "khz", "seconds"}
WATERFALL |= {"rows", "cols", "low_db", "high_db", "data"}
MIN_ROW_S = 0.5  # a Morse dot lasts about a tenth of a second
MIN_ROWS, MAX_ROWS, COLS = 120, 240, 256
ROW_FFTS = 32  # spread over each row
LABEL = re.compile(r"(?!.*[0-9a-f]{7})[A-Za-z0-9 .,/+()-]{1,40}")


class CaptureError(ValueError):
    pass


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    from sdrbox.coverage import distance_km as km

    return km(*a, *b)


# --------------------------------------------------------------------- reading


def _open(path: str | Path) -> sqlite3.Connection:
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


Heard = tuple[float, float, float, str, int]  # lat, lon, metres, who, day


def heard_by(path: str | Path, stations: Iterable[str]) -> Iterator[Heard]:
    """Every stored aircraft position that these stations received themselves."""
    from sdrbox.reach3d import received

    names = list(stations)
    db = _open(path)
    try:
        rows = db.execute(
            "SELECT ts, ident, data FROM messages WHERE kind='adsb'"
            f" AND station IN ({','.join('?' * len(names))})",
            names,
        )
        for ts, ident, data in rows:
            try:
                got = received("adsb", json.loads(data))
            except ValueError:
                continue
            if got is not None:
                yield got["lat"], got["lon"], got["alt_m"], ident or "", int(ts // 86400)
    finally:
        db.close()


def home_of(stations: str | Path) -> tuple[float, float]:
    from sdrbox.config import load

    here = load(stations).sections.get("location")  # with what the dashboard saved
    if not isinstance(here, dict) or here.get("lat") is None or here.get("lon") is None:
        raise CaptureError("the stations file has no location")
    return float(here["lat"]), float(here["lon"])


# --------------------------------------------------------------- the spot


def inside(point: tuple[float, float], outline: Iterable[tuple[float, float]]) -> bool:
    ring = list(outline)
    lat, lon = point
    odd = False
    for (la1, lo1), (la2, lo2) in zip(ring, ring[1:] + ring[:1], strict=True):
        if (la1 > lat) != (la2 > lat) and lon < (lo2 - lo1) * (lat - la1) / (la2 - la1) + lo1:
            odd = not odd
    return odd


def draw_spot(place: str, home: tuple[float, float], rng: random.Random) -> list[float]:
    ring = SPOTS[place]
    lats, lons = [p[0] for p in ring], [p[1] for p in ring]
    middle = sum(lats) / len(lats), sum(lons) / len(lons)
    if distance_km(home, middle) > REGION_KM:
        raise CaptureError(f"the antenna is not in the region of: {place}")
    while True:
        spot = tuple(
            round(round(rng.uniform(min(v), max(v)) / SPOT_STEP) * SPOT_STEP, 3)
            for v in (lats, lons)
        )
        if inside(spot, ring) and distance_km(home, spot) >= AWAY_KM:
            return list(spot)


# ------------------------------------------------------------------- the file


def middle_of(square: list[int]) -> tuple[float, float]:
    return (square[0] + 0.5) * GRID_LAT, (square[1] + 0.5) * GRID_LON


def _rounded(n: int) -> int:
    unit = 10 ** max(0, len(str(n)) - 2)
    return n // unit * unit


def _month(day: int) -> str:
    return time.strftime("%Y-%m", time.gmtime(day * 86400))


def capture(heard: Iterable[Heard], spot: list[float], radio: str) -> dict:
    """What one radio heard, as squares."""
    squares: dict[tuple[int, int, int], list] = {}
    days: set[int] = set()
    for lat, lon, alt, who, day in heard:
        key = math.floor(lat / GRID_LAT), math.floor(lon / GRID_LON), math.floor(alt / GRID_M)
        got = squares.setdefault(key, [0, set()])
        got[0] += 1
        got[1].add(who)
        days.add(day)
    kept, total = [], 0
    for key, (n, who) in sorted(squares.items()):
        far = distance_km(tuple(spot), middle_of(list(key)))
        if (
            len(who) >= MIN_AIRCRAFT
            and MIN_LAYER <= key[2] <= MAX_LAYER
            and NEAR_KM <= far <= FAR_KM
        ):
            kept.append([*key, min(MAX_STEP, int(2 * math.log10(n)))])
            total += n
    if len(kept) < MIN_SQUARES:
        raise CaptureError(f"{radio}: too little was heard for a map, {len(kept)} squares")
    return {
        "radio": radio,
        "month": _month(max(days)),
        "days": len(days),
        "receptions": _rounded(total),
        "squares": kept,
    }


def coverage(
    by_radio: dict[str, Iterable[Heard]],
    home: tuple[float, float],
    place: str,
    rng: random.Random | None = None,
) -> dict:
    spot = draw_spot(place, home, rng or random.SystemRandom())
    return check(
        {
            "format": FORMAT,
            "place": place,
            "spot": spot,
            "grid": [GRID_LAT, GRID_LON, GRID_M],
            "captures": [capture(heard, spot, radio) for radio, heard in by_radio.items()],
        }
    )


def gain(tuning: dict) -> dict:
    """The gain sweeps of a box: the noise floor at each step, per radio and band."""
    tunes, last = [], 0.0
    for key, radio in (tuning.get("radios") or {}).items():
        name = DRIVERS.get(key.partition(":")[0])
        for band, rec in (radio.get("bands") or {}).items():
            steps = [
                [s["label"], round(float(s["floor_dbfs_hz"]), 1), bool(s.get("usable"))]
                for s in rec.get("steps") or []
                if s.get("floor_dbfs_hz") is not None and s.get("label")
            ]
            band, _, through = band.partition("|")
            if name and through in THROUGH and band in _bands() and len(steps) >= 5:
                tunes.append(
                    {"radio": name, "band": band, "through": through, "steps": steps}
                    | {"picked": next((s[0] for s in steps if s[0] == rec.get("label")), None)}
                )
                last = max(last, float(rec.get("tuned_at") or 0))
    if not tunes:
        raise CaptureError("no gain sweep with its steps")
    tunes.sort(key=lambda t: (t["band"], t["radio"], t["through"]))
    return check({"format": FORMAT, "month": _month(int(last // 86400)), "tunes": tunes})


def waterfall(
    recording: str,
    radio: str,
    kind: str,
    gain_text: str,
    freq: float | None = None,
    width: float | None = None,
    start: float = 0.0,
) -> dict:
    """The picture of one signal in a SigMF recording."""
    import numpy as np

    from sdrdsp import sigmf_io

    meta = sigmf_io.read_meta(recording)
    rate, tuned = meta["sample_rate"], meta["frequency"]
    freq = tuned if freq is None else freq
    ranges, usual = KINDS[kind]
    home = next(((lo, hi) for lo, hi in ranges if lo <= freq <= hi), None)
    if home is None:
        raise CaptureError(f"only signals meant for everybody: {kind} is not sent there")
    width = min(width or usual, home[1] - home[0])
    low, high = freq - width / 2, freq + width / 2
    if width == home[1] - home[0]:  # a beacon's own two kilohertz
        low, high = home
    if low < home[0] or high > home[1]:
        raise CaptureError(f"only signals meant for everybody: the picture leaves the {kind} band")
    if max(abs(low - tuned), abs(high - tuned)) > rate / 2:
        raise CaptureError("that part of the band is not in the recording")
    when = str((meta["raw"].get("captures") or [{}])[0].get("core:datetime", ""))
    if not _is_month(when[:7]):
        raise CaptureError("the recording does not say when it was made")

    total = meta["data"].stat().st_size // sigmf_io.DATATYPES[meta["datatype"]][0]
    first = int(start * rate)
    seconds = int((total - first) / rate)  # whole seconds, no exact length
    if not 0 <= first < total or seconds < MIN_ROWS * MIN_ROW_S:
        raise CaptureError(f"the picture needs at least {MIN_ROWS * MIN_ROW_S:.0f} s")
    rows = min(MAX_ROWS, int(seconds / MIN_ROW_S))
    per_row = int(seconds * rate / rows)
    size = 1 << math.ceil(math.log2(rate * COLS / width))  # FFT bins no wider than a column
    if size > per_row:
        raise CaptureError("the picture is too narrow for this sample rate")
    freqs = np.fft.fftfreq(size, 1 / rate) + tuned
    column = np.floor((freqs - low) / width * COLS).astype(int)
    shown = (column >= 0) & (column < COLS)
    count = np.bincount(column[shown], minlength=COLS)
    window = np.hanning(size)
    scale = float(window.sum()) ** 2
    db = np.empty((rows, COLS))
    for r in range(rows):
        at = first + r * per_row
        ffts = min(ROW_FFTS, per_row // size)
        power = np.zeros(size)
        for s0 in np.linspace(at, at + per_row - size, ffts).astype(int):
            power += np.abs(np.fft.fft(sigmf_io.read_samples(recording, s0, size) * window)) ** 2
        added = np.bincount(column[shown], power[shown], minlength=COLS)
        db[r] = 10 * np.log10(added / count / ffts / scale + 1e-20)
    low_db, high_db = (round(float(v), 1) for v in np.percentile(db, [2, 99.9]))
    high_db = max(high_db, low_db + 1)
    picture = np.clip((db - low_db) / (high_db - low_db) * 255, 0, 255).astype(np.uint8)
    return {
        "radio": radio,
        "kind": kind,
        "month": when[:7],
        "gain": gain_text,
        "khz": round(width / 1000),
        "seconds": seconds,
        "rows": rows,
        "cols": COLS,
        "low_db": low_db,
        "high_db": high_db,
        "data": base64.b64encode(picture.tobytes()).decode(),
    }


def with_waterfall(path: Path, new: dict) -> dict:
    """The file with this picture added, in the place of the same radio's old one."""
    old = []
    if path.exists():
        doc = check(json.loads(path.read_text(encoding="utf-8")))
        if set(doc) != WATERFALLS:
            raise CaptureError(f"{path.name} holds something else than waterfalls")
        old = doc["waterfalls"]
    same = (new["radio"], new["kind"])
    kept = [w for w in old if (w["radio"], w["kind"]) != same]
    pictures = sorted([*kept, new], key=lambda w: (w["kind"], w["radio"]))
    return check({"format": FORMAT, "waterfalls": pictures})


def _bands() -> set[str]:
    from sdrbox.gainmodel import BANDS

    return {name for name, *_ in BANDS}


def _need(ok: bool, what: str) -> None:
    if not ok:
        raise CaptureError(f"not fit to publish: {what}")


def _whole(v, low: int, high: int) -> bool:
    return type(v) is int and low <= v <= high


def _is_month(v) -> bool:
    return isinstance(v, str) and re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", v) is not None


def check(doc: dict) -> dict:
    """Refuse a file that holds anything but what this tool puts in."""
    known = isinstance(doc, dict) and set(doc) in (COVERAGE, GAIN, WATERFALLS)
    _need(known, "unknown or missing entries")
    _need(doc["format"] == FORMAT, "format")
    if set(doc) == GAIN:
        _check_gain(doc)
    elif set(doc) == WATERFALLS:
        _check_waterfalls(doc)
    else:
        _check_coverage(doc)
    return doc


def _check_coverage(doc: dict) -> None:
    _need(doc["place"] in SPOTS, "place")
    spot = doc["spot"]
    _need(isinstance(spot, list) and len(spot) == 2, "spot")
    for v in spot:
        _need(type(v) is float and abs(v / SPOT_STEP - round(v / SPOT_STEP)) < 1e-6, "spot")
    _need(inside(tuple(spot), SPOTS[doc["place"]]), "the spot is outside its district")
    _need(doc["grid"] == [GRID_LAT, GRID_LON, GRID_M], "grid")
    _need(isinstance(doc["captures"], list) and doc["captures"], "captures")
    for c in doc["captures"]:
        _need(isinstance(c, dict) and set(c) == CAPTURE, "unknown or missing entries")
        _need(c["radio"] in RADIOS, "radio")
        _need(_is_month(c["month"]), "month")
        _need(_whole(c["days"], 1, 3650), "days")
        _need(_whole(c["receptions"], 1, 10**10), "receptions")
        _need(c["receptions"] == _rounded(c["receptions"]), "receptions are not rounded")
        squares = c["squares"]
        _need(isinstance(squares, list) and len(squares) >= MIN_SQUARES, "squares")
        for s in squares:
            _need(isinstance(s, list) and len(s) == 4, "a square")
            _need(all(type(v) is int for v in s), "a square")
            _need(MIN_LAYER <= s[2] <= MAX_LAYER, "a square's height")
            _need(0 <= s[3] <= MAX_STEP, "a square's count")
            far = distance_km(tuple(spot), middle_of(s))
            _need(NEAR_KM <= far <= FAR_KM, "a square's distance")
        _need(squares == sorted(squares), "the order of the squares")


def _check_gain(doc: dict) -> None:
    _need(_is_month(doc["month"]), "month")
    _need(isinstance(doc["tunes"], list) and doc["tunes"], "tunes")
    for t in doc["tunes"]:
        _need(isinstance(t, dict) and set(t) == TUNE, "unknown or missing entries")
        _need(t["radio"] in RADIOS, "radio")
        _need(t["band"] in _bands() and t["through"] in THROUGH, "band")
        _need(isinstance(t["steps"], list) and t["steps"], "steps")
        for s in t["steps"]:
            _need(isinstance(s, list) and len(s) == 3, "a step")
            _need(isinstance(s[0], str) and LABEL.fullmatch(s[0]) is not None, "a step's name")
            _need(type(s[1]) is float and -250 < s[1] < 50 and type(s[2]) is bool, "a step")
        _need(t["picked"] in [None, *(s[0] for s in t["steps"])], "the step that was picked")


def _check_waterfalls(doc: dict) -> None:
    _need(isinstance(doc["waterfalls"], list) and doc["waterfalls"], "waterfalls")
    for w in doc["waterfalls"]:
        _need(isinstance(w, dict) and set(w) == WATERFALL, "unknown or missing entries")
        _need(w["radio"] in RADIOS, "radio")
        _need(w["kind"] in KINDS, "kind")
        _need(_is_month(w["month"]), "month")
        _need(isinstance(w["gain"], str) and LABEL.fullmatch(w["gain"]) is not None, "gain")
        _need(_whole(w["khz"], 1, KINDS[w["kind"]][1] // 1000), "width")
        _need(_whole(w["seconds"], int(MIN_ROWS * MIN_ROW_S), 3600), "seconds")
        levels = [w["low_db"], w["high_db"]]
        _need(all(type(v) is float and -250 < v < 50 for v in levels), "levels")
        _need(w["cols"] == COLS and _whole(w["rows"], MIN_ROWS, MAX_ROWS), "size of the picture")
        _need(w["seconds"] / w["rows"] >= MIN_ROW_S, "rows of the picture")
        try:
            raw = base64.b64decode(w["data"], validate=True)
        except (TypeError, ValueError, binascii.Error):
            raw = b""
        same = base64.b64encode(raw).decode() == w["data"]
        _need(same and len(raw) == w["rows"] * COLS, "picture")


def hertz(text: str) -> float:
    from sdrdsp.units import parse_hz

    return float(parse_hz(text))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="what", required=True)
    p = sub.add_parser("coverage", help="where the antennas heard aircraft")
    p.add_argument("--messages", required=True, help="the message store (messages.db)")
    p.add_argument("--stations", required=True, help="the stations file, for the real position")
    p.add_argument(
        "--heard",
        required=True,
        action="append",
        metavar="RADIO=STATION[,STATION]",
        help=f"which stations ran on which kind of radio ({', '.join(RADIOS)}); repeatable",
    )
    p.add_argument("--place", choices=list(SPOTS), default=next(iter(SPOTS)))
    p.add_argument("--out", required=True)
    p = sub.add_parser("gain", help="the noise floor at each gain step")
    p.add_argument("--tuning", required=True, help="the box's gain/tuning.json")
    p.add_argument("--out", required=True)
    p = sub.add_parser("waterfall", help="a picture of one signal meant for everybody")
    p.add_argument("--recording", required=True, help="a SigMF recording of 60 s or more")
    p.add_argument("--radio", required=True, choices=RADIOS)
    p.add_argument("--kind", required=True, choices=list(KINDS))
    p.add_argument("--gain", required=True, help='as set, for example "15 dB"')
    p.add_argument("--freq", type=hertz, help="middle of the picture (default: the recording's)")
    p.add_argument("--width", type=hertz, help="default: 2M for dab, 400k for fm, 10k for beacon")
    p.add_argument("--start", type=float, default=0.0, help="seconds into the recording")
    p.add_argument("--out", required=True, help="an existing file gets one picture more")
    p = sub.add_parser("check", help="only check files made before")
    p.add_argument("files", nargs="+")
    args = ap.parse_args(argv)
    try:
        if args.what == "check":
            for name in args.files:
                _tell(check(json.loads(Path(name).read_text(encoding="utf-8"))))
            return 0
        if args.what == "coverage":
            by_radio = {}
            for text in args.heard:
                radio, _, names = text.partition("=")
                if radio not in RADIOS or not names:
                    p.error(f"--heard {text}: RADIO=STATION, RADIO one of {', '.join(RADIOS)}")
                by_radio[radio] = heard_by(args.messages, names.split(","))
            doc = coverage(by_radio, home_of(args.stations), args.place)
        elif args.what == "waterfall":
            new = waterfall(
                args.recording, args.radio, args.kind, args.gain, args.freq, args.width, args.start
            )
            doc = with_waterfall(Path(args.out), new)
        else:
            doc = gain(json.loads(Path(args.tuning).read_text(encoding="utf-8")))
        Path(args.out).write_text(json.dumps(doc, separators=(",", ":")) + "\n", encoding="utf-8")
        _tell(doc)
    except (CaptureError, OSError, ValueError, KeyError, sqlite3.Error) as exc:
        print(f"site_capture: {exc}", file=sys.stderr)
        return 1
    return 0


def _tell(doc: dict) -> None:
    for c in doc.get("captures", []):
        layers = [s[2] for s in c["squares"]]
        print(
            f"{c['radio']}: {len(c['squares'])} squares, about {c['receptions']} receptions,"
            f" {c['days']} days up to {c['month']}, {min(layers)} to {max(layers) + 1} km high"
        )
    for t in doc.get("tunes", []):
        print(f"{t['radio']}, {t['band']}: {len(t['steps'])} gain steps")
    for w in doc.get("waterfalls", []):
        size = f"{w['khz']} kHz by {w['seconds']} s"
        print(f"{w['radio']}, {w['kind']}: {size}, gain {w['gain']}, {w['month']}")
    if "spot" in doc:
        print(f"antenna drawn at {doc['spot']} ({doc['place']})")


if __name__ == "__main__":
    raise SystemExit(main())
