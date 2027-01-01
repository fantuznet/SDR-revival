"""Antenna survey: which antenna hears how far, in which direction.

A survey is run on demand from the dashboard's "Antenna survey" panel (or
read back with `sdrbox survey`). The wizard asks, for each radio taking
part, what it should listen to (aircraft, ships, APRS, a station already
running, or only a noise check) and about its antenna: type (all-round or
directional), which way a directional one points, its beamwidth, height
above ground and where it sits (above the roof, attic, window...). Then:

1. it starts the decoders it was asked for (as quick stations, the same as
   the radio menu; a radio busy with something else is left alone unless
   the answer says "take it over", and the station it replaced is started
   again at the end). A radio can also take every source in turn
   (surveyturns.py): aircraft, GPS, DMR, TETRA, FM, DAB+, VOR, APRS, ships,
   ACARS, weather balloons, satellites,
2. listens for the chosen time; the panel shows the coverage building up,
3. stops what it started, runs a short noise check per band on the radios
   that are now free (`sdrdsp noisemap`, one gain, receive only),
4. reads the decodes with a position from the message store and turns them
   into coverage per radio and antenna, a composite of all of them, the
   terrain horizon (when terrain tiles are on the box), a comparison with
   the previous survey, and advice (coverage.py). What was heard on every
   band, by source and direction, is a list of its own (surveybands.py).

Surveys are kept as JSON in <state>/survey (default /var/lib/sdrbox/survey).

    GET    /api/survey             radios, last answers, current run, list
    POST   /api/survey/start       the wizard's answers
    POST   /api/survey/finish      stop listening now and analyse
    POST   /api/survey/abandon     stop without a result
    GET    /api/survey/layer       latest finished survey, small form for maps (204: none yet)
    GET    /api/survey/{id}        one survey in full
    DELETE /api/survey/{id}

Receive only: nothing here transmits.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from . import coverage, fileio, gainmodel, moving, netplan, origin, sdrdsp_jobs, surveyturns
from .gainmodel import stored_stages
from .paths import native

OWNER = "antenna survey"
DEFAULT_DIR = native("/var/lib/sdrbox/survey")
JOBS = ("adsb", "ais", "aprs")
CHOICES = ("all", *JOBS, "gps", "running", "noise")
JOB_LABELS = {
    "all": "Every source in turn (aircraft, GPS, DMR, TETRA, FM, APRS, ..)",
    "adsb": "Aircraft (ADS-B 1090 MHz)",
    "ais": "Ships (AIS 162 MHz)",
    "aprs": "APRS (144.800 MHz)",
    "gps": "GPS satellites: which part of the sky it sees (L1)",
    "running": "Whatever already runs on it",
    "noise": "Only a noise check",
}
JOB_BAND = {
    "adsb": (1088e6, 1092e6),
    "ais": (161.9e6, 162.1e6),
    "aprs": (144.7e6, 144.9e6),
    "gps": (1573.42e6, 1577.42e6),
}
NEAR_FM_KM = 60.0
NOISE_OF = {"all": JOBS}  # the bands a radio is checked on that took every source in turn
GPS_EVERY_S = 90.0  # a GPS snapshot per sky-view radio this often while listening
# HackRF: LNA 40, VGA 28. At 30 dB its 8-bit steps hid every signal a real antenna
# brought, at 48 the weak ones (issue 645). Less on the FM band: noise_gain().
NOISE_GAIN = {
    "rtlsdr": 30.0,
    "airspy": 15.0,
    "airspyhf": 0.0,
    "hackrf": float(gainmodel.HACKRF_START),
    "bladerf": 30.0,
    "sdrplay": 20.0,
}


def noise_gain(driver: str, low: float | None = None, high: float | None = None) -> float:
    """The gain of a noise check between low and high Hz."""
    if driver == "hackrf":
        return float(gainmodel.hackrf_start(low, high))
    return NOISE_GAIN.get(driver, 20.0)


DURATIONS = (60, 300, 900, 1800, 3600, 7200)
MIN_S, MAX_S = 10, 86_400
LIVE_EVERY_S = 10.0
NOISE_TIMEOUT_S = 600.0
ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}(-[0-9]+)?$")
KEEP = 50  # surveys kept; older ones are deleted


class SurveyError(ValueError):
    pass


# ---------------------------------------------------------------- answers


# Bands the noise check offers, by group: (label, start Hz, stop Hz).
# Satellites: what can be heard from the ground with these radios (all
# under 6 GHz). A radio only checks the ones it reaches.
NOISE_BANDS: dict[str, tuple[str, str, float, float]] = {
    "fm": ("Broadcast", "FM broadcast 87.5-108 MHz", 87.5e6, 108e6),
    "dab": ("Broadcast", "DAB+ band III 174-240 MHz", 174e6, 240e6),
    "airband": ("Aviation and marine", "Airband 118-137 MHz", 118e6, 137e6),
    "acars": ("Aviation and marine", "ACARS / VDL2 131-137 MHz", 131e6, 137e6),
    "marine": ("Aviation and marine", "Marine VHF 156-162.1 MHz", 156e6, 162.1e6),
    "ais": ("Aviation and marine", "AIS 161.9-162.1 MHz", 161.9e6, 162.1e6),
    "adsb": ("Aviation and marine", "ADS-B / Mode S 1088-1092 MHz", 1088e6, 1092e6),
    "6m": ("Amateur", "6 m 50-52 MHz", 50e6, 52e6),
    "4m": ("Amateur", "4 m 70-70.5 MHz", 70e6, 70.5e6),
    "2m": ("Amateur", "2 m 144-146 MHz", 144e6, 146e6),
    "70cm": ("Amateur", "70 cm 430-440 MHz", 430e6, 440e6),
    "23cm": ("Amateur", "23 cm 1240-1300 MHz", 1240e6, 1300e6),
    "13cm": ("Amateur", "13 cm 2300-2450 MHz", 2300e6, 2450e6),
    "cb": ("Utility and ISM", "CB 26.96-27.41 MHz", 26.96e6, 27.41e6),
    "pmr446": ("Utility and ISM", "PMR446 446.0-446.2 MHz", 446e6, 446.2e6),
    "ism433": ("Utility and ISM", "ISM 433.05-434.79 MHz", 433.05e6, 434.79e6),
    "ism868": ("Utility and ISM", "SRD 863-870 MHz", 863e6, 870e6),
    "pocsag": ("Utility and ISM", "DAPNET / pagers 439.9-440 MHz", 439.9e6, 440e6),
    "wifi24": ("Utility and ISM", "WiFi / ISM 2.4 GHz 2400-2483.5 MHz", 2400e6, 2483.5e6),
    "wx137": (
        "Satellites",
        "Weather satellites (Meteor LRPT, old NOAA APT) 137-138 MHz",
        137e6,
        138e6,
    ),
    "amsat2m": ("Satellites", "Amateur satellites and ISS 145.8-146 MHz", 145.8e6, 146e6),
    "amsat70": ("Satellites", "Amateur satellites 435-438 MHz", 435e6, 438e6),
    "gps": ("Satellites", "GPS L1 / Galileo E1 1573.4-1577.4 MHz", 1573.42e6, 1577.42e6),
    "glonass": ("Satellites", "GLONASS L1 1598-1606 MHz", 1598e6, 1606e6),
    "inmarsat": ("Satellites", "Inmarsat L-band 1525-1559 MHz", 1525e6, 1559e6),
    "iridium": ("Satellites", "Iridium 1616-1626.5 MHz", 1616e6, 1626.5e6),
    "hrpt": ("Satellites", "HRPT weather (Metop, Meteor, FengYun) 1690-1710 MHz", 1690e6, 1710e6),
}
# The base stations of digital networks, as the network watch divides them.
NOISE_BANDS |= {
    b.id: ("Digital networks", b.label, b.low, b.high)
    for b in netplan.BANDS
    if b.id in ("tetrapol-390", "tetra-410", "tetra-420", "tetra-460", "dmr-uhf", "dmr-vhf")
}
MAX_BAND_HZ = 100e6
ONE_FREQ_HZ = 200e3  # a single frequency is checked +-100 kHz
_RANGE = re.compile(r"\s*(?::|\.\.|\bto\b|(?<=[0-9a-zA-Z])\s*[-–]\s*)\s*")


def local_bands(config: Any, table: dict = NOISE_BANDS) -> dict[str, tuple[str, str, float, float]]:
    """`table` with the bands of the station's country (regions.py): other edges,
    without the ones it does not have, and for NOISE_BANDS with those only it has."""
    from . import openwebrx, regions

    changed = regions.bands(config)
    if not changed:
        return table

    def row(name: str, group: str, low: float, high: float) -> tuple[str, str, float, float]:
        name = re.sub(r" [0-9.]+-[0-9.]+( MHz)?$", "", name)  # the edges follow
        group = {"ham": "Amateur", "broadcast": "Broadcast"}.get(group, "Utility and ISM")
        if not re.search(r"[0-9]-[0-9.]+ MHz", name):  # "Radiosondes 400-406 MHz (AEMET)"
            name += f" {low / 1e6:g}-{high / 1e6:g} MHz"
        return group, name, float(low), float(high)

    out = {k: row(*changed[k]) if changed.get(k) else b for k, b in table.items()}
    out = {k: b for k, b in out.items() if changed.get(k, b) is not None}
    if table is NOISE_BANDS:
        new = (k for k, b in changed.items() if b and k not in openwebrx.CATALOGUE)
        # 33 cm is ism915 under another name, fm-ext a part of fm. Below 24 MHz the check
        # needs a converter.
        twice = ("33cm", "fm-ext")
        out |= {k: row(*changed[k]) for k in new if k not in twice and changed[k][2] >= 24e6}
    return out


def job_labels(config: Any) -> dict[str, str]:
    return {**JOB_LABELS, "aprs": f"APRS ({_aprs_hz(config) / 1e6:.3f} MHz)"}


def job_band(job: str, config: Any) -> tuple[float, float] | None:
    if job == "aprs":
        hz = _aprs_hz(config)
        return hz - 100e3, hz + 100e3
    return JOB_BAND.get(job)


def _aprs_hz(config: Any) -> int:
    from . import regions

    return regions.aprs_hz(config)


def _freq(text: str, unit_hint: str = "") -> float:
    """A frequency as people type it: 144M, 144 MHz, 144.5m, 1.09G, 433920k,
    or a plain number, which here means MHz (nobody checks noise at 144 Hz).
    unit_hint: the unit written after the stop of a range (144-146 MHz)."""
    from .units import parse_freq

    if not text.strip():
        raise ValueError("empty")
    return float(parse_freq(text, unit_hint))


def parse_bands(text: str, known: dict = NOISE_BANDS) -> list[tuple[float, float]]:
    """Extra bands for the noise check: '144:146', '144-146 MHz', '430M..440M',
    '1090' (one frequency), or a name from NOISE_BANDS ('2m', 'gps').
    Separate several with commas or semicolons."""
    out = []
    parts = [p.strip() for p in re.split(r"[,;\n]", str(text or "")) if p.strip()]
    for part in parts:
        key = part.lower().replace(" ", "")
        if key in known:
            out.append(known[key][2:])
            continue
        pieces = _RANGE.split(part, maxsplit=1)
        # The unit written after the stop frequency applies to the start too: 144-146 MHz.
        unit = re.search(r"([kKmMgG])(?:hz|Hz|HZ)?\s*$", pieces[-1])
        try:
            if len(pieces) == 2:
                lo = _freq(pieces[0], unit.group(1).upper().replace("K", "k") if unit else "")
                hi = _freq(pieces[1])
            else:
                f = _freq(part)
                lo, hi = f - ONE_FREQ_HZ / 2, f + ONE_FREQ_HZ / 2
        except ValueError:
            raise SurveyError(
                f"band {part!r}: not a frequency range. Write start:stop like 144:146 "
                f"(MHz), 430M-440M, one frequency like 1090, or a band name "
                f"({', '.join(list(known)[:6])}, ...)"
            ) from None
        if hi <= lo:
            raise SurveyError(f"band {part!r}: the stop frequency must be above the start")
        if hi - lo > MAX_BAND_HZ:
            raise SurveyError(
                f"band {part!r} is {(hi - lo) / 1e6:g} MHz wide; at most "
                f"{MAX_BAND_HZ / 1e6:g} MHz per band (split it in two)"
            )
        if lo < 9e3 or hi > 6e9:
            raise SurveyError(f"band {part!r}: outside 9 kHz to 6 GHz")
        out.append((lo, hi))
    if len(out) > 12:
        raise SurveyError("at most 12 extra bands")
    return out


# A noise row's numbers and the range a real reading can have (as rfmeasure).
NOISE_FIELDS = {
    "gain": (-50.0, 150.0),
    "floor_db": (-250.0, 50.0),
    "peak_db": (-300.0, 50.0),
    "signals": (0, 1_000_000),
    "clip_pct": (0.0, 100.0),
}
MAX_NOISE_LINE = 4096


def _finite(value: Any, low: float, high: float) -> bool:
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def noise_row(line: str) -> dict | None:
    """One `sdrdsp noisemap` reading, checked; None for anything else.

    A malformed or partial line (a missing field, NaN, a band that is not two
    frequencies) is dropped instead of ending the survey's analysis or being
    saved as JSON a browser cannot parse."""
    if len(line) > MAX_NOISE_LINE or not line.startswith("{"):
        return None
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(row, dict) or row.get("event") != "noisemap":
        return None
    return checked_noise(row)


def checked_noise(row: dict) -> dict | None:
    """Validate the measurement fields common to a sweep and a saved survey."""
    band = row.get("band")
    if (
        not isinstance(band, list)
        or len(band) != 2
        or not all(_finite(f, 0.0, 1e11) for f in band)
        or band[1] <= band[0]
    ):
        return None
    if not all(_finite(row.get(k), lo, hi) for k, (lo, hi) in NOISE_FIELDS.items()):
        return None
    rate = row.get("rate")
    if rate is not None and not _finite(rate, 0.0, 1e9):
        rate = None
    return {
        "band": [float(band[0]), float(band[1])],
        "gain": row["gain"],
        "rate": rate,
        **({"bins": bins} if type(bins := row.get("bins")) is int and 1 <= bins <= 65536 else {}),
        "floor_db": row["floor_db"],
        "peak_db": row["peak_db"],
        "signals": int(row["signals"]),
        "clip_pct": row["clip_pct"],
        **({"adc_limited": row["adc_limited"]} if type(row.get("adc_limited")) is bool else {}),
        **({"gain_stages": stages} if (stages := stored_stages(row.get("gain_stages"))) else {}),
    }


def _skipped(bands: list[tuple[float, float]]) -> dict:
    names = ", ".join(f"{a / 1e6:g}-{b / 1e6:g} MHz" for a, b in bands)
    return {"error": f"not checked, outside what this radio reaches: {names}"}


def band_names(ids: Any, known: dict = NOISE_BANDS) -> list[str]:
    if ids in (None, ""):
        return []
    if not isinstance(ids, list) or any(i not in known for i in ids):
        bad = [i for i in (ids if isinstance(ids, list) else [ids]) if i not in known]
        raise SurveyError(f"unknown band {bad[0]!r}" if bad else "noise_presets must be a list")
    return list(dict.fromkeys(ids))


def source_names(device: str, raw: Any) -> list[str]:
    """What a radio takes in turn; without an answer the usual ones."""
    if raw is None:
        return list(surveyturns.USUAL)
    known = surveyturns.CHOICES
    if not isinstance(raw, list) or (bad := [s for s in raw if s not in known]):
        what = f"unknown source {bad[0]!r}" if isinstance(raw, list) else "sources must be a list"
        raise SurveyError(f"{device}: {what}; one of {', '.join(known)}")
    if not raw:
        raise SurveyError(f"{device}: pick at least one source")
    return [s for s in known if s in raw]


def parse_setup(raw: Any, devices: list[str], bands: dict = NOISE_BANDS) -> dict:
    """The wizard's answers, checked. SurveyError says what is wrong."""
    if not isinstance(raw, dict):
        raise SurveyError("the survey answers must be a JSON object")
    try:
        duration = int(float(raw.get("duration_s", 900)))
    except (TypeError, ValueError):
        raise SurveyError("duration_s must be a number of seconds") from None
    if not MIN_S <= duration <= MAX_S:
        raise SurveyError(f"listen between {MIN_S} s and {MAX_S // 3600} h")
    rows = raw.get("receivers")
    if not isinstance(rows, list) or not rows:
        raise SurveyError("pick at least one radio")
    receivers, seen = [], set()
    profiles = 0
    for row in rows:
        if not isinstance(row, dict):
            raise SurveyError("each radio is an object")
        dev = str(row.get("device") or "")
        if dev not in devices:
            raise SurveyError(f"unknown radio {dev!r}")
        if dev in seen:
            raise SurveyError(f"{dev} is listed twice")
        seen.add(dev)
        job = str(row.get("job") or "running")
        if job not in CHOICES:
            raise SurveyError(f"{dev}: job must be one of {', '.join(CHOICES)}")
        try:
            ant = coverage.antenna(row.get("antenna"))
        except ValueError as exc:
            raise SurveyError(f"{dev}: {exc}") from None
        if ant.get("receive_path"):
            profiles += 1
            if profiles > coverage.MAX_PATHS:
                raise SurveyError(f"at most {coverage.MAX_PATHS} receive paths per survey")
        rx = {"device": dev, "job": job, "antenna": ant, "take_over": bool(row.get("take_over"))}
        if job == "all":
            rx["sources"] = source_names(dev, row.get("sources"))
        receivers.append(rx)
    parse_bands(raw.get("noise_bands", ""), bands)
    presets = band_names(raw.get("noise_presets"), bands)
    compare = str(raw.get("compare") or "auto")
    if compare not in ("auto", "none") and not ID_RE.fullmatch(compare):
        raise SurveyError("compare: auto, none or a survey id")
    return {
        "name": str(raw.get("name") or "").strip()[:80],
        "duration_s": duration,
        "receivers": receivers,
        "noise": bool(raw.get("noise", True)),
        "noise_bands": str(raw.get("noise_bands") or "").strip(),
        "noise_presets": presets,
        "terrain": bool(raw.get("terrain", True)),
        "compare": compare,
    }


# ---------------------------------------------------------------- storage


class Folder:
    """Surveys as <id>.json plus the last answers (last-setup.json)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _file(self, sid: str) -> Path:
        if not ID_RE.fullmatch(sid or ""):
            raise SurveyError(f"no survey {sid!r}")
        return self.path / f"{sid}.json"

    def _write(self, path: Path, doc: dict) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, default=str))
        fileio.replace(tmp, path)

    def new_id(self, now: float) -> str:
        base = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        sid, k = base, 1
        while (self.path / f"{sid}.json").exists():
            sid, k = f"{base}-{k}", k + 1
        return sid

    def save(self, run: dict) -> None:
        self._write(self._file(run["id"]), run)

    def load(self, sid: str) -> dict:
        try:
            return json.loads(self._file(sid).read_text())
        except (OSError, ValueError):
            raise SurveyError(f"no survey {sid!r}") from None

    def delete(self, sid: str) -> bool:
        try:
            self._file(sid).unlink()
            return True
        except FileNotFoundError:
            return False

    def all(self) -> list[dict]:
        out = []
        for p in sorted(self.path.glob("*.json"), reverse=True):
            if not ID_RE.fullmatch(p.stem):
                continue
            with contextlib.suppress(OSError, ValueError):
                out.append(json.loads(p.read_text()))
        return out

    def prune(self) -> None:
        for run in self.all()[KEEP:]:
            self.delete(run["id"])

    def last_setup(self) -> dict | None:
        with contextlib.suppress(OSError, ValueError):
            return json.loads((self.path / "last-setup.json").read_text())
        return None

    def remember(self, setup: dict) -> None:
        with contextlib.suppress(OSError):
            self._write(self.path / "last-setup.json", setup)


def summary(run: dict) -> dict:
    res = run.get("result") or {}
    until = run.get("listened_until")
    return {
        "id": run["id"],
        "name": run.get("name") or "",
        "state": run["state"],
        "demo": run.get("demo", False),
        "started": run.get("started"),
        "ends": run.get("ends"),
        "finished": run.get("finished"),
        "duration_s": run["setup"]["duration_s"],
        "listened_s": max(0, round(until - run["started"])) if until is not None else None,
        "radios": [r["device"] for r in run["setup"]["receivers"]],
        "area_km2": (res.get("composite") or {}).get("area_km2"),
        "verdicts": {
            r["device"]: r["verdict"] for r in [*res.get("receivers", []), *res.get("sky", [])]
        },
    }


# ---------------------------------------------------------------- the engine


class Survey:
    def __init__(
        self,
        manager: Any,
        folder: Folder,
        runner=None,
        panel=None,
        clock=time.time,
    ):
        from . import bench
        from .invent import sdrdsp_json

        self.manager = manager
        self.folder = folder
        self.runner = runner or bench.run
        self.panel = panel or sdrdsp_json
        self.clock = clock
        self.run: dict | None = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._abandon = False
        self._thread: threading.Thread | None = None
        self._live: tuple[float, dict] | None = None
        self._rotas: list[surveyturns.Rota] = []  # radios that take turns in this run
        self.adding: set[str] = set()  # finished surveys whose bands are still worked out

    # -- facts ----------------------------------------------------------------
    @property
    def demo(self) -> bool:
        return bool(getattr(getattr(self.manager, "settings", None), "demo", False))

    def home(self) -> tuple[float, float] | None:
        here = getattr(getattr(self.manager, "settings", None), "location", None)
        if here:
            return (float(here[0]), float(here[1]))
        return (46.5, 7.0) if self.demo else None

    def _ground(self) -> float | None:
        conf = getattr(self.manager, "config", None)
        loc = (getattr(conf, "sections", None) or {}).get("location") or {}
        return coverage._num(loc.get("alt")) if isinstance(loc, dict) else None

    def _origin(self, run: dict) -> tuple[float, float]:
        # Older runs did not record the site until analysis.
        home = run.get("home") or self.home()
        if home is None:
            raise SurveyError("Cannot analyse this survey without a box position.")
        return home[0], home[1]

    def store(self):
        return getattr(self.manager, "message_store", None)

    def _kind_of(self, station) -> str | None:
        from .store import DECODER_KIND

        return DECODER_KIND.get(station.decoder or "") if station else None

    def _running_on(self, device: str) -> list[dict]:
        try:
            key = self.manager.device_key(device)
        except Exception:
            return []
        out = []
        for job in self.manager.supervisor.active_on(key):
            st = self.manager.station(job.name)
            out.append({"station": job.name, "kind": self._kind_of(st), "state": job.state})
        return out

    def gps(self):
        return getattr(self.manager, "gps", None)

    def _gps_can(self, device: str) -> dict:
        if self.demo:
            return {"ok": True, "why": ""}
        g = self.gps()
        if g is None:
            return {"ok": False, "why": "the GPS feature is off"}
        from .gps import GpsError

        try:
            g.plan(device, False)
        except GpsError as exc:
            return {"ok": False, "why": str(exc)}
        except Exception as exc:  # an unplugged radio and the like
            return {"ok": False, "why": str(exc)}
        return {"ok": True, "why": ""}

    def radios(self) -> list[dict]:
        """Every configured radio, what runs on it and which survey jobs it can do."""
        from .capabilities import menu

        try:
            entries = menu(self.manager)
        except Exception:
            entries = {}
        out = []
        for name, r in self.manager.resolved.items():
            entry = entries.get(name) or {"driver": "", "features": []}
            feats = {f["id"]: f for f in entry["features"]}
            can = {}
            for job in JOBS:
                f = feats.get(job)
                can[job] = {"ok": bool(f and f["ok"]), "why": (f or {}).get("why", "not available")}
            can["gps"] = self._gps_can(name)
            turns = surveyturns.can(self.manager, name, feats, can["gps"])
            why = "" if any(t["ok"] for t in turns.values()) else "it can take none of them"
            can["all"] = {"ok": not why, "why": why}
            out.append(
                {
                    "device": name,
                    "driver": entry.get("driver") or "",
                    "bias_tee": bool(r.spec.bias_tee),
                    "problem": None if r.device is not None else r.problem,
                    "remote": bool(r.device is not None and r.device.remote),
                    "running": self._running_on(name),
                    "can": can,
                    "turns": turns,
                }
            )
        return out

    # -- start ----------------------------------------------------------------
    def start(self, raw: Any) -> dict:
        setup = parse_setup(raw, list(self.manager.resolved), local_bands(self.manager.config))
        home = self.home()
        if home is None:
            raise SurveyError(
                "the box has no position: set it in the RF map panel (Set the box's position) "
                "or as location: in the stations file; coverage is measured from there"
            )
        if why := moving.under_way(self.manager):
            raise SurveyError(why)
        if self.store() is None and not self.demo:
            raise SurveyError("the message store is off (--no-store): there are no decodes to read")
        with self._lock:
            if self.run and self.run["state"] in ("listening", "analysing"):
                raise SurveyError("a survey is already running: finish or abandon it first")
            now = self.clock()
            run = {
                "id": self.folder.new_id(now),
                "name": setup["name"] or time.strftime("Survey %d %b %H:%M", time.localtime(now)),
                "state": "listening",
                "demo": self.demo,
                # Changing location in the RF map must not move a running survey.
                "home": home,
                "ground_m": self._ground(),
                "setup": setup,
                "created": now,
                "started": now,
                "ends": now + setup["duration_s"],
                "finished": None,
                "stations": {},  # station -> radio, every station whose decodes count
                "started_here": [],  # quick stations this survey started (and stops)
                "replaced": [],  # stations it stopped by taking a radio over
                "noise": {},
                "gps": [],  # radios taking GPS snapshots for the sky view
                "turns": [],  # which station listened to what, from when to when
                "rota": {},  # radios that take every source in turn: their plan
                "notes": [],
                "absent": [],  # radios not plugged in when it started
                "result": None,
            }
            self._wake.clear()
            self._abandon = False
            self._live = None
            self._rotas = []
            try:
                self._start_jobs(run)
                self.folder.save(run)
                self.folder.remember(setup)
                self.run = run
                self._thread = threading.Thread(target=self._main, name="survey", daemon=True)
                self._thread.start()
            except Exception as exc:
                self._stop_jobs(run)
                self._restore(run)
                self.run = None
                self._thread = None
                if isinstance(exc, OSError):
                    raise SurveyError("Could not start the survey. Check survey storage.") from exc
                raise
        return run

    def _start_jobs(self, run: dict) -> None:
        from .capabilities import station_for

        for rx in run["setup"]["receivers"]:
            dev, job = rx["device"], rx["job"]
            resolved = self.manager.resolved.get(dev)
            if resolved is None or resolved.device is None:
                problem = (resolved and resolved.problem) or "not connected"
                run["notes"].append(f"{dev}: {problem}, so it took no part in this survey.")
                run["absent"].append(dev)
                continue
            if job == "noise" and not run["setup"]["noise"]:
                run["notes"].append(
                    f"{dev}: nothing measured, it is here only for the noise check and that "
                    "is switched off. Tick 'noise check'."
                )
            elif job == "noise" and not (
                run["setup"]["noise_presets"] or run["setup"]["noise_bands"].strip()
            ):
                run["notes"].append(
                    f"{dev}: nothing measured, it is here only for the noise check and no band "
                    "is chosen. Pick one under 'Bands for the noise check'."
                )
            running = self._running_on(dev)
            if job == "gps":
                if not self._gps_can(dev)["ok"]:
                    run["notes"].append(f"{dev}: no GPS sky view: {self._gps_can(dev)['why']}")
                    continue
                if running and not rx["take_over"]:
                    run["notes"].append(
                        f"{dev}: no GPS sky view, it is busy with "
                        f"{', '.join(j['station'] for j in running)}. Tick 'take it over' to use it."
                    )
                    continue
                if kept := self.manager.kept(dev):
                    run["notes"].append(f"{dev}: no GPS sky view, it {kept}.")
                    continue
                for j in running:
                    with contextlib.suppress(Exception):
                        self.manager.stop_station(j["station"])
                    if self.manager.config.stations.get(j["station"]):
                        run["replaced"].append(j["station"])
                run["gps"].append(dev)
                continue
            if job in ("running", "noise"):
                of_use = False
                for j in running:
                    if job == "running" and self._listens(run, dev, j["station"]):
                        of_use = True
                    if j["kind"] in JOBS or of_use:
                        run["stations"][j["station"]] = dev
                if job == "running" and not of_use:
                    run["notes"].append(
                        f"{dev}: nothing that tells something about the antenna (ADS-B, AIS, "
                        "APRS, networks, FM, ..) runs on it; it adds no coverage. Pick a job "
                        "for it next time."
                    )
                continue
            same = [j for j in running if j["kind"] == job]
            if same:
                for j in same:
                    run["stations"][j["station"]] = dev
                    self._listens(run, dev, j["station"])
                continue
            if running and not rx["take_over"]:
                run["notes"].append(
                    f"{dev}: left alone, it is busy with {', '.join(j['station'] for j in running)}. "
                    "Tick 'take it over' to use it (that station is started again afterwards)."
                )
                continue
            if kept := self.manager.kept(dev):
                run["notes"].append(f"{dev}: left alone, it {kept}.")
                continue
            if job == "all":
                self._start_turns(run, rx, running)
                continue
            who = origin.current()
            try:
                st = station_for(dev, job, self.manager)
                # "Take it over" is the answer to who else started what runs there.
                with origin.by(
                    who.kind, who.name, where=who.where, account=who.account, radio="take"
                ):
                    self.manager.start_quick(st)
            except Exception as exc:
                run["notes"].append(
                    f"{dev}: could not start {job_labels(self.manager.config)[job]}: {exc}"
                )
                continue
            run["replaced"] += [
                j["station"] for j in running if self.manager.config.stations.get(j["station"])
            ]
            run["started_here"].append(st.name)
            run["stations"][st.name] = dev
            self._listens(run, dev, st.name)

    def _listens(self, run: dict, device: str, station: str) -> bool:
        return surveyturns.began(run, self.manager, device, station, run["started"])

    def _start_turns(self, run: dict, rx: dict, running: list[dict]) -> None:
        """This radio takes every source in turn: make the plan and start the first."""
        dev = rx["device"]
        able = next(r["turns"] for r in self.radios() if r["device"] == dev)
        fm = local_bands(self.manager.config)["fm"][2:]
        plan = surveyturns.plan(
            self.manager, rx, able, run["setup"]["duration_s"], fm, self._known(run)
        )
        for source, why in plan["cannot"].items():
            run["notes"].append(f"{dev}: no turn for {surveyturns.whom([source])}: {why}.")
        if plan["left_out"]:
            run["notes"].append(
                f"{dev}: too little time for {surveyturns.whom(plan['left_out'])}. "
                f"{plan['enough_min']} minutes are enough for all of them."
            )
        if not plan["steps"]:
            return
        for j in running:
            with contextlib.suppress(Exception):
                self.manager.stop_station(j["station"])
            if self.manager.config.stations.get(j["station"]):
                run["replaced"].append(j["station"])
        run["rota"][dev] = {**plan, "next": 0, "now": None, "began": 0.0, "until": None,
                            "gps": False}  # fmt: skip
        if any(step["turn"] == "gps" for step in plan["steps"]):
            run["gps"].append(dev)
        rota = surveyturns.Rota(self, run, dev)
        self._rotas.append(rota)
        rota.step(run["started"])

    def _known(self, run: dict) -> dict[str, list[float]]:
        """Frequencies of the known senders around, by kind, from the registers on the box."""
        engine = getattr(self.manager, "reception", None)
        if run["demo"] or engine is None:
            return {}
        fixed = next((p for p in engine.parts if p.name == "fixed"), None)
        try:
            known = fixed.known(run["home"]) if fixed else []
        except Exception:  # without them the slices are taken in a fixed order
            return {}
        out: dict[str, list[float]] = {}
        for s in known:
            if s["km"] <= NEAR_FM_KM:
                out.setdefault(s["kind"], []).append(s["hz"])
        return out

    # -- the run --------------------------------------------------------------
    def _main(self) -> None:
        run = self.run
        assert run is not None
        state = "failed"
        stopped = False
        try:
            noise_only = [rx for rx in run["setup"]["receivers"] if rx["job"] == "noise"]
            if run["setup"]["noise"] and noise_only:
                self._noise(run, noise_only)
            asked: dict[str, float] = {}
            while True:
                self._ask_gps(run, asked)
                now = self.clock()
                nap = min([5.0, run["ends"] - now, *(r.due(now) for r in self._rotas)])
                if self._wake.wait(max(0.0, nap)):
                    break
                self._take_turns(run)
                gone = moving.trips(self.manager)
                if gone and gone[-1][0] >= run["started"]:
                    run["ends"] = min(run["ends"], gone[-1][0])
                    run["notes"].append("The station drove off: the survey ended there.")
                if self.clock() >= run["ends"]:
                    break
            with self._lock:
                run["state"] = "analysing"
                run["listened_until"] = min(self.clock(), run["ends"])
                surveyturns.ended(run, self.manager, run["listened_until"])
                if not self._abandon:
                    self.folder.save(run)
            self._stop_jobs(run)
            stopped = True
            if self._abandon:
                state = "abandoned"
            else:
                if run["setup"]["noise"]:
                    # Only radios this survey freed: the others still run their stations.
                    freed = {run["stations"][n] for n in run["started_here"]} | set(
                        [*run.get("gps", []), *run["rota"]]
                    )
                    after = [
                        rx
                        for rx in run["setup"]["receivers"]
                        if rx["job"] != "noise" and rx["device"] in freed
                    ]
                    self._noise(run, after)
                run["result"] = self.analyse(run)
                state = "done"
        except Exception as exc:  # report it in the panel rather than die silently
            run["notes"].append(f"survey failed: {exc}")
        finally:
            if not stopped:
                self._stop_jobs(run)
            self._restore(run)
            run["finished"] = self.clock()
            with self._lock:
                # The panel fetches a saved result immediately on seeing "done".
                # Only publish that state after the file is atomically replaced.
                if state == "done":
                    self.adding.add(run["id"])
                try:
                    self.folder.save({**run, "state": state})
                except OSError:
                    state = "failed"
                    run["notes"].append("Could not save the survey. Check survey storage.")
                run["state"] = state
                with contextlib.suppress(OSError):
                    self.folder.prune()
        if state == "done":
            self.add_bands(run)

    def add_bands(self, run: dict) -> None:
        """What every source says about the antennas, added to a survey that is already there:
        the sums take seconds, on a small computer longer, and neither the coverage nor the
        radios nor the next survey wait for them."""
        self.adding.add(run["id"])
        try:
            res = run["result"]
            res["bands"] = self._bands(run, run["listened_until"], res["compare"])
            with self._lock, contextlib.suppress(SurveyError, OSError):
                self.folder.load(run["id"])  # deleted meanwhile: it stays away
                self.folder.save(run)
        finally:
            self.adding.discard(run["id"])

    def _take_turns(self, run: dict) -> None:
        for rota in self._rotas:
            now = self.clock()
            if now < run["ends"] and rota.due(now) <= 0:
                rota.step(now)
                with self._lock, contextlib.suppress(OSError):
                    self.folder.save(run)  # a restart then knows what was listened to

    def _ask_gps(self, run: dict, asked: dict[str, float]) -> None:
        """A snapshot on each sky-view radio every GPS_EVERY_S (the GPS
        feature runs it, one radio at a time)."""
        g = self.gps()
        if run["demo"] or g is None:
            return
        from .gps import GpsError

        for dev in run.get("gps", []):
            if dev in run["rota"]:  # it has turns for that
                continue
            if self.clock() - asked.get(dev, -1e9) < GPS_EVERY_S:
                continue
            asked[dev] = self.clock()
            try:
                g.request(dev, False)
            except GpsError as exc:
                note = f"{dev}: a GPS snapshot was refused: {exc}"
                if note not in run["notes"]:
                    run["notes"].append(note)

    def _gps_snapshots(self, run: dict, dev: str, until: float) -> list[dict]:
        if run["demo"]:
            ant = next(r["antenna"] for r in run["setup"]["receivers"] if r["device"] == dev)
            snaps = coverage.demo_sky(ant, run["started"], max(1.0, until - run["started"]))
            return snaps
        g = self.gps()
        if g is None:
            return []
        out = []
        with contextlib.suppress(OSError):
            for line in Path(g.results).read_text().splitlines():
                with contextlib.suppress(ValueError):
                    e = json.loads(line)
                    if e.get("device") == dev and run["started"] <= e.get("time", 0) <= until + 120:
                        out.append(e)
        return out

    def _stop_jobs(self, run: dict) -> None:
        for rota in self._rotas:
            rota.leave()
        for name in run["started_here"]:
            with contextlib.suppress(Exception):
                self.manager.stop_station(name)
            with contextlib.suppress(Exception):
                self.manager.quick.pop(name, None)

    def _restore(self, run: dict) -> None:
        for name in run.get("replaced", []):
            try:
                self.manager.put_back(name, "an antenna survey")
            except Exception as exc:
                run["notes"].append(f"could not start {name} again: {exc}")
        run["replaced"] = []

    def finish(self) -> dict:
        with self._lock:
            if not self.run or self.run["state"] != "listening":
                raise SurveyError("no survey is listening")
            self._wake.set()
            return self.run

    def abandon(self) -> dict:
        with self._lock:
            if not self.run or self.run["state"] != "listening":
                raise SurveyError("no survey is listening")
            self._abandon = True
            self._wake.set()
            return self.run

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    # -- noise ----------------------------------------------------------------
    def _noise(self, run: dict, rows: list[dict]) -> None:
        from .calibration import _prefix, _radio_settings
        from .capabilities import ranges

        known = local_bands(self.manager.config)
        extra = [known[k][2:] for k in run["setup"].get("noise_presets", [])]
        extra += parse_bands(run["setup"]["noise_bands"], known)
        for rx in rows:
            dev = rx["device"]
            jobs = NOISE_OF.get(rx["job"], (rx["job"],))
            own = [b for j in jobs if (b := job_band(j, self.manager.config))]
            wanted = own + extra
            wanted = list(dict.fromkeys(wanted))
            r = self.manager.resolved.get(dev)
            driver = r.device.driver if r and r.device else ""
            # The noise helper tunes RF directly. It cannot automatically
            # translate an external converter's LO like a station can.
            reach = ranges(driver, dict(r.spec.options)) if r else []
            bands = [
                b for b in wanted if not reach or any(lo <= b[0] and b[1] <= hi for lo, hi in reach)
            ]
            skipped = [b for b in wanted if b not in bands]
            if not bands:
                if skipped:
                    run["noise"][dev] = [_skipped(skipped)]
                continue
            by_gain: dict[float, list] = {}  # a HackRF takes less on the FM band
            for band in bands:
                by_gain.setdefault(noise_gain(driver, *band), []).append(band)
            if run["demo"]:
                target, settings = "simulate", []
            elif r is None or r.device is None:
                run["noise"][dev] = [{"error": r.problem if r else "unknown radio"}]
                continue
            elif r.device.remote:
                run["noise"][dev] = [{"error": "radio on an edge node: run the noise check there"}]
                continue
            elif driver not in NOISE_GAIN:
                run["noise"][dev] = [{"error": "Noise checks are unavailable for this driver."}]
                continue
            else:
                try:
                    # Apply the same explicit DC policy as a calibration sweep.
                    # A previous station can leave a controllable port powered.
                    options = _radio_settings(self.manager.config, r, None)
                except ValueError as exc:
                    run["noise"][dev] = [{"error": str(exc)}]
                    continue
                target = sdrdsp_jobs.target(r.device, r.spec.options)
                settings = [x for k, v in options.items() for x in ("--setting", f"{k}={v}")]
            key = lease = None
            if not run["demo"]:
                try:
                    key = self.manager.device_key(dev)
                    lease = self.manager.leases.acquire(key, OWNER)
                except Exception as exc:
                    run["noise"][dev] = [{"error": f"radio busy: {exc}"}]
                    continue
            try:
                if not run["demo"] and (key != r.device.key or r != self.manager.resolved.get(dev)):
                    run["noise"][dev] = [{"error": "Receiver changed. Start a new survey."}]
                    continue
                said, until = [], time.monotonic() + NOISE_TIMEOUT_S
                for gain, some in by_gain.items():
                    argv = [
                        *_prefix(None, None),
                        "noisemap",
                        target,
                        "--bands",
                        ",".join(f"{a:.0f}:{b:.0f}" for a, b in some),
                        "--gains",
                        f"{gain:g}",
                        "--dwell",
                        "0.1",
                        "--antenna",
                        rx["antenna"]["label"],
                        *settings,
                    ]
                    code, out = self.runner(argv, max(1.0, until - time.monotonic()))
                    said.append(out)
                    if code:
                        break
            finally:
                if key and lease is not None:
                    self.manager.leases.release(key, OWNER, lease)
            if code:
                run["noise"][dev] = [
                    {"error": f"Noise check failed (exit {code}). Check the radio and sample rate."}
                ]
                continue
            got = []
            for line in "\n".join(said).splitlines():
                row = noise_row(line.strip())
                if row is not None:
                    bias = bool(r.spec.bias_tee) if r and not run["demo"] else None
                    got.append({**row, "bias_tee": bias, "driver": driver})
            if not got:
                got = [{"error": "No noise readings returned. Check the sdrdsp installation."}]
            if skipped:
                got.append(_skipped(skipped))
            run["noise"][dev] = got

    # -- analysis -------------------------------------------------------------
    def observations(self, run: dict, until: float, *, live: bool = False) -> list[dict]:
        if run["demo"]:
            rx = {r["device"]: r["antenna"] for r in run["setup"]["receivers"]}
            kinds = {
                r["device"]: (r["job"] if r["job"] in JOBS else "adsb")
                for r in run["setup"]["receivers"]
            }
            seconds = max(0.001, until - run["started"])
            obs = coverage.demo_observations(self._origin(run), rx, kinds, run["started"], seconds)
            return [o for o in obs if o["ts"] <= until]
        store = self.store()
        if store is None:
            return []
        from .store import MAX_MATERIALIZED

        page = store.search(
            kind=",".join(coverage.KINDS), since=run["started"], until=until, limit=MAX_MATERIALIZED
        )
        if not live and page["total"] > len(page["items"]):
            run["notes"].append(_sample_note(page))
        return coverage.observations(page["items"])

    def _station_map(self, run: dict, obs: list[dict]) -> dict[str, str]:
        mapping = dict(run["stations"])
        if run["demo"]:
            for r in run["setup"]["receivers"]:
                job = r["job"] if r["job"] in JOBS else "adsb"
                mapping.setdefault(f"{job}@{r['device']}", r["device"])
        wanted = {r["device"] for r in run["setup"]["receivers"]}
        for name in {o["station"] for o in obs if o.get("station")} - set(mapping):
            st = self.manager.station(name)
            if st is not None and st.device in wanted:
                mapping[name] = st.device
        return mapping

    def _terrain(self, run: dict, home: tuple[float, float]) -> tuple[float, dict | None]:
        ground = run["ground_m"] if "ground_m" in run else self._ground()
        if not run["setup"]["terrain"]:
            run["terrain_status"] = "off"
            return ground or 0.0, None
        if run["demo"]:
            run["terrain_status"] = "demo"
            run["notes"].append("Demo: no terrain (the made-up traffic has no real hills).")
            return ground or 0.0, None
        heights = sorted({float(r["antenna"]["height_m"]) for r in run["setup"]["receivers"]})
        from .invent import PanelError

        try:
            res = self.panel(
                [
                    "horizon",
                    "--lat",
                    f"{home[0]:.9f}",
                    "--lon",
                    f"{home[1]:.9f}",
                    "--agl",
                    ",".join(f"{h:g}" for h in heights),
                    "--step",
                    str(coverage.STEP_DEG),
                ],
                300.0,
            )
        except PanelError as exc:
            run["terrain_status"] = "unavailable"
            run["notes"].append(f"Terrain: {exc} Check 50 km coverage in RF map → Terrain.")
            return ground or 0.0, None
        measured = coverage._num(res.get("ground_m"))
        rows = res.get("skylines")
        if (
            res.get("available_tiles") == 0
            or measured is None
            or not isinstance(rows, dict)
            or not rows
        ):
            run["terrain_status"] = "unavailable"
            run["notes"].append("No skyline available. Check 50 km coverage in RF map → Terrain.")
            return ground or 0.0, None
        # Match the panel's height keys back to the requested heights. Never feed
        # a skyline with gaps (filled as sea level by the model) into range advice.
        sky = {}
        for h in heights:
            row = rows.get(f"{h:g}")
            if isinstance(row, list) and len(row) == 360 // coverage.STEP_DEG:
                angles = [coverage._num(v) for v in row]
                if None not in angles:
                    sky[h] = angles
        if res.get("missing_tiles") or res.get("has_voids") or len(sky) != len(heights):
            run["terrain_status"] = "partial"
            reason = (
                f"Missing tiles: {res['missing_tiles']}."
                if res.get("missing_tiles")
                else "Some elevation samples are missing."
            )
            run["notes"].append(
                f"Partial terrain in the 50 km skyline. {reason} "
                "Using the measured ground height without skyline corrections. "
                "Check coverage in RF map → Terrain."
            )
            return measured, None
        verified = res.get("missing_tiles") == 0 and res.get("has_voids") is False
        run["terrain_status"] = "available" if verified else "unverified"
        return measured, sky

    def analyse(self, run: dict, until: float | None = None, live: bool = False) -> dict:
        home = self._origin(run)
        until = run.get("listened_until") or until or self.clock()
        obs = self.observations(run, until, live=live)
        receivers = {
            r["device"]: r["antenna"]
            for r in run["setup"]["receivers"]
            if r["job"] not in ("noise", "gps") and r["device"] not in run.get("absent", [])
        }
        skies = {
            r["device"]: (r["antenna"], self._gps_snapshots(run, r["device"], until))
            for r in run["setup"]["receivers"]
            if (r["job"] == "gps" or "gps" in r.get("sources", ()))
            and (r["device"] in run.get("gps", []) or (run["demo"] and r["job"] == "gps"))
        }
        mapping = self._station_map(run, obs)
        obs = self._one_kind(run, obs, mapping)
        if live:
            ground, sky = 0.0, None
        else:
            ground, sky = self._terrain(run, home)
            if (
                ground == 0.0
                and run["terrain_status"] in ("off", "demo", "unavailable")
                and run.get("ground_m") is None
            ):
                run["notes"].append(
                    "Ground height unknown (no usable elevation or location: alt:): aircraft "
                    "horizons assume the antenna stands at sea level."
                )
        res = coverage.analyse(
            obs, home, receivers, mapping, coverage.STEP_DEG, ground, sky, skies=skies
        )
        if live:
            return res
        paths = {
            rx["device"]: path
            for rx in run["setup"]["receivers"]
            if (path := rx["antenna"].get("receive_path"))
        }
        if paths:
            res["receive_paths"] = paths  # includes GPS and noise-only receivers
        res["noise_advice"] = coverage.noise_advice(run.get("noise") or {}, paths)
        res["terrain_status"] = run["terrain_status"]
        res["compare"] = self._comparison(run, res)
        res["bands"] = None  # add_bands
        res["id"], res["name"], res["finished"] = run["id"], run["name"], self.clock()
        return res

    @staticmethod
    def _one_kind(run: dict, obs: list[dict], mapping: dict[str, str]) -> list[dict]:
        """A radio that took every source in turn is judged by the one that shows most: how
        far 1090 MHz reaches says nothing about 2 m, and both in one picture say something
        wrong about each. The others are in the result band by band."""
        seen: dict[str, dict[str, set]] = {}
        for o in obs:
            dev = mapping.get(o.get("station") or "")
            if dev in run.get("rota", {}):
                seen.setdefault(dev, {}).setdefault(o["kind"], set()).add(o.get("ident"))
        main = {d: max(sorted(kinds), key=lambda k: len(kinds[k])) for d, kinds in seen.items()}
        return [o for o in obs
                if main.get(mapping.get(o.get("station") or "", ""), o["kind"]) == o["kind"]]  # fmt: skip

    def _bands(self, run: dict, until: float, compared: dict | None) -> dict | None:
        """Every source on every band (surveybands.py)."""
        from . import surveybands

        before = None
        if compared:
            with contextlib.suppress(SurveyError):
                before = self.folder.load(compared["with"])
        try:
            return surveybands.result(self.manager, run, until, before, self.panel)
        except Exception as exc:  # the coverage itself is worth keeping without it
            run["notes"].append(f"No result band by band: {exc}")
            return None

    def _comparison(self, run: dict, result: dict) -> dict | None:
        how = run["setup"]["compare"]
        if how == "none" or not result["receivers"]:
            return None
        if how == "auto":
            candidates = self.folder.all()
        else:
            try:
                candidates = [self.folder.load(how)]
            except SurveyError:
                run["notes"].append("The selected survey is no longer available for comparison.")
                return None
        for old in candidates:
            previous = old.get("result") or {}
            if old["id"] == run["id"] or old.get("state") != "done":
                continue
            if old.get("demo") != run["demo"] or previous.get("home") != result["home"]:
                continue
            if previous.get("step_deg") != result["step_deg"]:
                continue
            comparison = coverage.compare(result, previous)
            if comparison["receivers"]:
                return comparison
        if how != "auto":
            run["notes"].append(
                "No comparable coverage. Choose a survey at the same site in the same mode "
                "with a shared radio, matching traffic types and a previous area above zero."
            )
        return None

    # -- views ----------------------------------------------------------------
    def latest_coverage(self) -> dict | None:
        """A sky-view or noise-only run must not hide the last coverage map."""
        home = self.home()
        if not home:
            return None
        for run in self.folder.all():
            if run["state"] != "done" or run.get("demo") != self.demo:
                continue
            result = run.get("result") or {}
            if result.get("home") != {"lat": home[0], "lon": home[1]}:
                continue
            if any(r["decodes"] for r in result.get("receivers", [])):
                return run
        return None

    def current(self) -> dict | None:
        """The run in progress (or just finished) with a live preview."""
        run = self.run
        if run is None:
            return None
        out = {k: v for k, v in run.items() if k != "result"}
        out["now"] = self.clock()
        out["spent"] = surveyturns.seconds_of(run, min(out["now"], run["ends"]))
        if run["state"] == "listening":
            if not self._live or self.clock() - self._live[0] >= LIVE_EVERY_S:
                try:
                    self._live = (self.clock(), self.analyse(run, self.clock(), live=True))
                except Exception as exc:
                    self._live = (self.clock(), {"error": str(exc)})
            out["preview"] = self._live[1]
        return out

    def recover(self) -> None:
        """A survey left listening by a restart of sdrbox: analyse what it heard."""
        for run in self.folder.all():
            if run.get("state") not in ("listening", "analysing"):
                continue
            run["notes"].append(
                "sdrbox restarted during the survey: analysed what was heard until then."
            )
            run["listened_until"] = min(
                run.get("ends") or 0, os.path.getmtime(self.folder._file(run["id"]))
            )
            run["replaced"] = []
            surveyturns.ended({"turns": [], **run}, self.manager, run["listened_until"])
            try:
                run["result"] = self.analyse(run)
                run["state"] = "done"
            except Exception as exc:
                run["state"] = "failed"
                run["notes"].append(f"survey failed: {exc}")
            run["finished"] = self.clock()
            self.folder.save(run)
            if run["state"] == "done":
                self.add_bands(run)


# ---------------------------------------------------------------- dashboard


def default_dir(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    d = DEFAULT_DIR
    probe = d
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if os.access(d if d.exists() else probe, os.W_OK):
        return d
    return Path.home() / ".local/share/sdrbox/survey"


def make_extension(args, config, manager):
    from .extensions import Extension

    folder = Folder(default_dir(getattr(args, "survey_dir", None)))

    class SurveyPanel(Extension):
        name = "survey"
        script = "survey.js"
        page = "spectrum"

        def __init__(self):
            self.engine = Survey(manager, folder)

        def attach(self, manager) -> None:
            # The 3D reception map reads the antenna answers and past surveys.
            manager.antenna_survey = self.engine

        def start(self) -> None:
            with contextlib.suppress(Exception):
                self.engine.recover()

        def stop(self) -> None:
            eng = self.engine
            if eng.run and eng.run["state"] == "listening":
                eng.abandon()
                eng.join(10)

        def status(self):
            run = self.engine.run
            if run and run["state"] in ("listening", "analysing"):
                return {"state": run["state"], "ends": run["ends"], "name": run["name"]}
            return None

        def overview(self) -> dict:
            eng = self.engine
            return {
                "demo": eng.demo,
                "home": eng.home(),
                "store": eng.store() is not None,
                "radios": eng.radios(),
                "last_setup": folder.last_setup(),
                "current": eng.current(),
                "surveys": [summary(r) for r in folder.all()],
                "jobs": job_labels(eng.manager.config),
                "sources": {
                    k: {"label": surveyturns.LABELS[k], "usual": k in surveyturns.USUAL}
                    for k in surveyturns.CHOICES
                },
                "antenna_types": {
                    k: {"pattern": v[0], "beamwidth": v[1], "label": v[2]}
                    for k, v in coverage.ANTENNA_TYPES.items()
                },
                "places": coverage.PLACES,
                "receive_inputs": {
                    "airspyhf": ["Airspy HF+ Discovery"],
                    "sdrplay": ["RSPdx-R2 A (SMA)", "RSPdx-R2 B (SMA)", "RSPdx-R2 C (BNC)"],
                },
                "durations": DURATIONS,
                "noise_bands": {
                    k: {"group": v[0], "label": v[1], "start": v[2], "stop": v[3]}
                    for k, v in local_bands(eng.manager.config).items()
                },
                "status_colours": coverage.STATUS_COLOURS,
            }

        def routes(self, app):
            import asyncio

            from fastapi import HTTPException, Request, Response

            eng = self.engine

            @app.get("/api/survey")
            async def overview():
                return await asyncio.to_thread(self.overview)

            async def start(request: Request):
                try:
                    body = await request.json()
                except ValueError:
                    raise HTTPException(400, "body must be JSON") from None
                try:
                    run = await asyncio.to_thread(eng.start, body)
                except SurveyError as exc:
                    raise HTTPException(422, str(exc)) from None
                return summary(run) | {"notes": run["notes"]}

            # `from __future__ import annotations`: FastAPI needs the real class.
            start.__annotations__["request"] = Request
            app.post("/api/survey/start")(start)

            @app.post("/api/survey/finish")
            def finish():
                try:
                    return summary(eng.finish())
                except SurveyError as exc:
                    raise HTTPException(409, str(exc)) from None

            @app.post("/api/survey/abandon")
            def abandon():
                try:
                    return summary(eng.abandon())
                except SurveyError as exc:
                    raise HTTPException(409, str(exc)) from None

            @app.get("/api/survey/layer")
            def layer(id: str | None = None):
                try:
                    run = folder.load(id) if id else eng.latest_coverage()
                except SurveyError as exc:
                    raise HTTPException(404, str(exc)) from None
                if not run or not run.get("result"):
                    if id:
                        raise HTTPException(404, f"survey {id} has no result")
                    # Nothing yet is a normal answer for maps that ask (no console error).
                    return Response(status_code=204)
                return coverage.layer(run["result"])

            @app.get("/api/survey/{sid}")
            def one(sid: str):
                due = sid in eng.adding  # asked first: true once too often does no harm
                try:
                    return folder.load(sid) | {"bands_due": due}
                except SurveyError as exc:
                    raise HTTPException(404, str(exc)) from None

            @app.delete("/api/survey/{sid}")
            def delete(sid: str):
                if (
                    eng.run
                    and eng.run["id"] == sid
                    and eng.run["state"] in ("listening", "analysing")
                ):
                    raise HTTPException(409, "that survey is running: abandon it first")
                try:
                    with eng._lock:  # not between two steps of add_bands
                        gone = folder.delete(sid)
                except SurveyError as exc:
                    raise HTTPException(404, str(exc)) from None
                if not gone:
                    raise HTTPException(404, f"no survey {sid!r}")
                if eng.run and eng.run["id"] == sid:
                    eng.run = None
                return {"deleted": sid}

    return SurveyPanel()


def add_serve_args(parser) -> None:
    parser.add_argument("--survey-dir", help=f"antenna surveys (default {DEFAULT_DIR})")


# ---------------------------------------------------------------- CLI


def _sample_note(page: dict) -> str:
    return (
        f"Coverage uses the latest {len(page['items']):,} of {page['total']:,} messages. "
        "Shorten the listening window for complete coverage of stored traffic."
    )


def _print(res: dict, out) -> None:
    if res.get("sample_note"):
        out.write(res["sample_note"] + "\n")
    for device, path in res.get("receive_paths", {}).items():
        fields = ", ".join(f"{k}={v}" for k, v in path.items())
        out.write(f"{device} receive path (manual): {fields}\n")
    for row in (res.get("compare") or {}).get("receivers", []):
        if changed := row.get("path_changed"):
            out.write(f"{row['device']} receive path changed: {', '.join(changed)}\n")
    for r in res["receivers"]:
        ant = r["antenna"]
        out.write(
            f"{r['device']}: {r['verdict']}, {r['decodes']} decodes, {r['targets']} targets, "
            f"furthest {r['furthest_km'] or 0:.0f} km, {r['area_km2']:,} km² "
            f"({ant['label']}, {ant['height_m']:g} m)\n"
        )
        for g in r["gaps"]:
            out.write(f"  gap {g['label']} ({g['toward']}): {g['status']}\n")
        for tip in r["advice"]:
            out.write(f"  - {tip}\n")
    for r in res.get("sky", []):
        out.write(
            f"{r['device']} (GPS sky view): {r['verdict']}, {r['heard']} of {r['sightings']} "
            f"satellite sightings heard in {r['snapshots']} snapshots\n"
        )
        for tip in r["advice"]:
            out.write(f"  - {tip}\n")
    comp = res.get("composite")
    if comp:
        out.write(f"All radios together: {comp['area_km2']:,} km²\n")
    for tip in (comp["advice"] if comp else []) + res.get("noise_advice", []):
        out.write(f"- {tip}\n")
    if res.get("bands"):
        from .reachbands import lines

        out.write("Band by band:\n")
        out.writelines(f"{line}\n" for line in lines(res["bands"]))


def cmd_survey(args, out) -> int:
    folder = Folder(default_dir(args.survey_dir))
    if args.action == "bands":
        from .bandcheck import report

        return report(args, folder, out)
    if any(getattr(args, key, None) is not None for key in ("radio", "against", "other_radio")):
        out.write("error: --radio, --against and --other-radio require survey bands\n")
        return 2
    if args.action == "list":
        runs = folder.all()
        if not runs:
            out.write("No surveys yet (dashboard: Antenna survey).\n")
            return 1
        for r in runs:
            s = summary(r)
            area = f"{s['area_km2']:,} km²" if s["area_km2"] is not None else "-"
            out.write(
                f"{s['id']}  {s['state']:<9} {area:>14}  {s['name']}  [{', '.join(s['radios'])}]\n"
            )
        return 0
    if args.action == "show":
        if not args.id:
            out.write("error: which survey? (sdrbox survey list)\n")
            return 2
        try:
            run = folder.load(args.id)
        except SurveyError as exc:
            out.write(f"error: {exc}\n")
            return 1
        if args.json:
            out.write(json.dumps(run) + "\n")
        elif run.get("result"):
            out.write(f"{run['name']} ({run['state']})\n")
            _print(run["result"], out)
        else:
            out.write(f"{run['name']}: {run['state']}, no result\n")
        return 0
    # analyse: the stored decodes of the last hours, no wizard: one antenna per
    # radio from the last answers, else an all-round one at 5 m.
    from . import config as cfg
    from .commands import location_of
    from .store import MAX_MATERIALIZED, _open_for_cli

    conf = cfg.load(args.config)
    home = location_of(conf.sections)
    if home is None:
        out.write("error: no location: in the stations file\n")
        return 2
    store = _open_for_cli(args)
    if store is None:
        out.write("No message database yet (sdrbox serve creates it).\n")
        return 1
    since = time.time() - args.hours * 3600
    page = store.search(kind=",".join(coverage.KINDS), since=since, limit=MAX_MATERIALIZED)
    obs = coverage.observations(page["items"])
    mapping = {n: st.device for n, st in conf.stations.items()}
    for o in obs:  # quick stations are named <feature>@<device>
        name = o.get("station") or ""
        if name not in mapping and "@" in name and name.split("@", 1)[1] in conf.devices:
            mapping[name] = name.split("@", 1)[1]
    last = {
        r.get("device"): r.get("antenna")
        for r in (folder.last_setup() or {}).get("receivers", [])
        if isinstance(r, dict)
    }
    receivers = {}
    for dev in sorted({mapping[o["station"]] for o in obs if o.get("station") in mapping}):
        try:
            receivers[dev] = coverage.antenna(last.get(dev))
        except ValueError:
            receivers[dev] = coverage.antenna(None)
    if not receivers:
        out.write(f"No decodes with a position in the last {args.hours:g} h.\n")
        return 1
    loc = conf.sections.get("location") or {}
    res = coverage.analyse(
        obs, home, receivers, mapping, ground_m=coverage._num(loc.get("alt")) or 0.0
    )
    if page["total"] > len(page["items"]):
        res["sample_note"] = _sample_note(page)
    if args.json:
        out.write(json.dumps(res) + "\n")
    else:
        _print(res, out)
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("survey", help="antenna coverage surveys (run them from the dashboard)")
    p.add_argument(
        "action",
        choices=("list", "show", "analyse", "bands"),
        help="list, show ID, analyse the last hours or compare band checks",
    )
    p.add_argument("id", nargs="?", help="survey ID (show, bands) or Survey JSON file (bands)")
    p.add_argument("--radio", help="with bands: receiver in the first survey")
    p.add_argument("--against", help="with bands: second survey ID or Survey JSON file")
    p.add_argument("--other-radio", help="with bands: receiver in the second survey")
    p.add_argument("--hours", type=float, default=24.0, help="with analyse: how far back")
    p.add_argument("--json", action="store_true")
    p.add_argument("--db", help="message database (analyse)")
    p.add_argument("--survey-dir", help=f"surveys folder (default {DEFAULT_DIR})")
    p.set_defaults(func=cmd_survey)
