"""Offline HAM directory and independent callsign and survey matches for the station."""

from __future__ import annotations

import csv
import heapq
import io
import json
import math
import os
import re
import sqlite3
from pathlib import Path

from .callsigns import HAM
from .fileio import FileBoundaryError, read_regular_bytes_rooted
from .positions import bearing_deg, distance_km

RADIUS_KM = 100
# A VHF beacon is worth listening for far beyond a repeater's range.
BEACON_KM = 500
MAX_SITES = 64
# A listing and a national list's own row for it can be this far apart.
COPY_KM = 20
MAX_HZ = 6_000_000_000
MAX_BEACON_HZ = 250_000_000_000
SOURCES = {"HearHam": "hearham", "ÖVSV": "oevsv", "OpenStreetMap": "osm"}
TONE = re.compile(r"[0-9]{2,3}\.[0-9]|1750|D[0-7]{3}[NI]")
MAX_APRS = 512
DAY = 86400
# RF Map stores JSON after merging multiple CSV files. Keep the same row caps
# as its importer, with separate byte limits on the serialized snapshots.
MAX_DIRECTORY = 10_000
MAX_HEARHAM = 50_000
MAX_POINTS = 20_000
MAX_AREAS = 50
MAX_DIRECTORY_BYTES = 8 << 20
MAX_POINT_BYTES = 16 << 20


def rfmap_folder(args) -> Path:
    """Share the RF Map worker's store even when it uses another interpreter."""
    explicit = getattr(args, "rfmap_dir", None)
    context = os.environ.get("SDRDSP_CONTEXT")
    if explicit and Path(explicit).is_absolute():
        return Path(explicit)
    if not explicit and context and Path(context).is_absolute():
        return Path(context) / "rfmap"

    from sdrdsp.context.store import default_dir

    folder = Path(explicit) if explicit else default_dir() / "rfmap"
    if not folder.is_absolute():
        # sdrdsp_json starts the panel in its own working directory.
        from .sdrdsp_jobs import default_repo_dir

        return default_repo_dir() / folder
    return folder


def _rows(folder, filename, maximum, count):
    try:
        data = read_regular_bytes_rooted(folder, folder / filename, maximum).data
    except FileBoundaryError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            raise FileNotFoundError(filename) from exc
        raise
    rows = json.loads(data.decode("utf-8"))
    if not isinstance(rows, list) or len(rows) > count:
        raise ValueError("invalid RF Map snapshot")
    return (row for row in rows if isinstance(row, dict))


def _between(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _valid(lat, lon):
    return _between(lat, -90, 90) and _between(lon, -180, 180)


def _listings(folder, notes):
    # In order of precedence. OpenStreetMap adds what no directory lists.
    loaded = False
    try:
        areas = sorted(p.name for p in (folder / "areas").glob("*.repeaters.json"))[:MAX_AREAS]
    except OSError:
        areas = []
    for source, filename, limit in (
        ("CSV", "repeaters.json", MAX_DIRECTORY),
        ("ÖVSV", "oevsv.json", MAX_HEARHAM),
        ("HearHam", "hearham.json", MAX_HEARHAM),
        *(("OpenStreetMap", f"areas/{name}", MAX_DIRECTORY) for name in areas),
    ):
        try:
            rows = _rows(folder, filename, MAX_DIRECTORY_BYTES, limit)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RecursionError):
            notes.append(f"Could not read the {source} directory.")
            continue
        loaded = loaded or source != "OpenStreetMap"
        for row in rows:
            yield source, row
    if not loaded and not notes:
        notes.append("Enable HearHam or choose Import repeater CSV in RF Map.")


def _details(row):
    """Input, tones and colour code (see sdrdsp.rfmap.repeaters), checked again."""
    out = {}
    listens = row.get("input")
    if type(listens) is int and 9000 <= listens <= MAX_HZ and listens != row["freq"]:
        out["input"] = listens
        out["shift"] = listens - row["freq"]
    for key in ("tone", "tone_out"):
        value = row.get(key)
        if isinstance(value, str) and TONE.fullmatch(value):
            out[key] = value
    if type(row.get("cc")) is int and 0 <= row["cc"] <= 15:
        out["cc"] = row["cc"]
    return out


def _directory(folder, home, notes):
    """The nearest repeaters and the nearest beacons, each with how many there are."""
    found = {False: {}, True: {}}
    listed: dict[tuple, list] = {}
    for source, row in _listings(folder, notes):
        point = row.get("lat"), row.get("lon")
        name, freq, mode = row.get("name"), row.get("freq"), row.get("mode", "")
        beacon = row.get("kind") == "beacon"
        reach = BEACON_KM if beacon else RADIUS_KM
        if (
            not _valid(*point)
            # One degree of latitude spans at least 110 km, including near the poles.
            or abs(point[0] - home[0]) * 110 > reach
            or type(freq) is not int
            or not 9000 <= freq <= (MAX_BEACON_HZ if beacon else MAX_HZ)
            or not isinstance(name, str)
            or not 1 <= len(name) <= 64
            or not name.strip()
            or not isinstance(mode, str)
            or len(mode) > 24
            or not (name + mode).isprintable()
        ):
            continue
        km = distance_km(home, point)
        if km > reach:
            continue
        name = name.strip()
        channel = name.casefold(), freq
        if source in ("HearHam", "OpenStreetMap") and any(
            distance_km(point, p) < COPY_KM
            for before, p in listed.get(channel, ())
            if before != source and (before, source) != ("CSV", "HearHam")
        ):
            continue  # the same transmitter, from a list with less about it
        listed.setdefault(channel, []).append((source, point))
        # Match RF Map's directory key. The manual entry comes first.
        key = *channel, round(point[0], 5), round(point[1], 5)
        found[beacon].setdefault(key, (km, name, freq, mode, point, source, _details(row)))
    out = []
    for matches in (found[False], found[True]):
        sites = []
        nearest = heapq.nsmallest(MAX_SITES, matches.values(), key=lambda m: m[:6])
        for km, name, freq, mode, point, source, details in nearest:
            site = dict(
                name=name,
                freq=freq,
                mode=mode,
                km=round(km, 2),
                bearing=round(bearing_deg(home, point), 1) % 360,
                **({"heard": []} if matches is found[False] else {}),
                **details,
            )
            if source != "CSV":
                site["source"] = SOURCES[source]
            sites.append(site)
        out += [sites, len(matches)]
    return out


# CHIRP's generic CSV (chirpmyradio.com/projects/chirp/wiki/CSV_HowTo). It refuses
# a tone or code outside its own lists, so those go into the comment instead.
CHIRP_COLUMNS = (
    "Location", "Name", "Frequency", "Duplex", "Offset", "Tone", "rToneFreq", "cToneFreq",
    "DtcsCode", "DtcsPolarity", "CrossMode", "Mode", "TStep", "Skip", "Comment",
)  # fmt: skip
CHIRP_TONES = (
    "67.0 69.3 71.9 74.4 77.0 79.7 82.5 85.4 88.5 91.5 94.8 97.4 100.0 103.5 107.2 110.9 114.8"
    " 118.8 123.0 127.3 131.8 136.5 141.3 146.2 151.4 156.7 159.8 162.2 165.5 167.9 171.3 173.8"
    " 177.3 179.9 183.5 186.2 189.9 192.8 196.6 199.5 203.5 206.5 210.7 218.1 225.7 229.1 233.6"
    " 241.8 250.3 254.1"
)
CHIRP_DCS = (
    "023 025 026 031 032 036 043 047 051 053 054 065 071 072 073 074 114 115 116 122 125 131 132"
    " 134 143 145 152 155 156 162 165 172 174 205 212 223 225 226 243 244 245 246 251 252 255 261"
    " 263 265 266 271 274 306 311 315 325 331 332 343 346 351 356 364 365 371 411 412 413 423 431"
    " 432 445 446 452 454 455 462 464 465 466 503 506 516 523 526 532 546 565 606 612 624 627 631"
    " 632 654 662 664 703 712 723 731 732 734 743 754"
)
CREDITS = {
    "hearham": "HearHam", "oevsv": "OeVSV CC BY 4.0", "osm": "OpenStreetMap contributors ODbL",
}  # fmt: skip
CHIRP_MODES = {
    "FM": "FM", "NFM": "NFM", "DMR": "DMR", "D-STAR": "DV", "DSTAR": "DV",
    "C4FM": "DN", "YSF": "DN", "FUSION": "DN", "P25": "P25",
}  # fmt: skip


def _cell(text: str) -> str:
    """Listed text comes from outside: keep spreadsheets from running it as a formula."""
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


def chirp_csv(sites: list[dict]) -> str:
    """The repeaters as memories for CHIRP, or to read into another program.

    Only what opens a repeater is set. Its own tone stays a comment, so that a
    wrong listing cannot silence the channel. Without a known input the memory
    must not transmit ("off"). CHIRP makes that a simplex memory for a radio that
    has no such setting, so the comment says it too. Modes that CHIRP has no name
    for are left out.
    """
    out = io.StringIO()
    table = csv.DictWriter(out, CHIRP_COLUMNS, lineterminator="\r\n")
    table.writeheader()
    number = 1  # CHIRP's import drops a memory 0 for the many radios that begin at 1
    for site in sites:
        # Without a mode FM is the likely one, and the comment says it is a guess.
        modes = [CHIRP_MODES.get(m.strip().upper()) for m in (site["mode"] or "FM").split("/")]
        mode = "FM" if "FM" in modes else next(filter(None, modes), None)
        if not mode:
            continue
        shift, tone = site.get("shift"), site.get("tone", "")
        dcs = tone[1:4] if tone.startswith("D") and tone[1:4] in CHIRP_DCS.split() else ""
        said = [
            "input not listed" if shift is None else "",
            site["mode"] or "mode not listed",
            f"CC{site['cc']}" if "cc" in site else "",
            f"access {tone}" if tone and not dcs and tone not in CHIRP_TONES.split() else "",
            f"sends {site['tone_out']}" if "tone_out" in site else "",
            f"{site['km']:g} km {site['bearing']:g} deg",
            CREDITS.get(site.get("source"), "own list"),
        ]
        table.writerow(
            {
                "Location": number,
                "Name": _cell(site["name"]),
                "Frequency": f"{site['freq'] / 1e6:.6f}",
                "Duplex": "off" if shift is None else "+" if shift > 0 else "-",
                "Offset": f"{abs(shift or 0) / 1e6:.6f}",
                "Tone": "Cross" if dcs else "Tone" if tone in CHIRP_TONES.split() else "",
                "rToneFreq": tone if tone in CHIRP_TONES.split() else "88.5",
                "cToneFreq": "88.5",
                "DtcsCode": dcs or "023",
                "DtcsPolarity": "RN" if dcs and tone.endswith("I") else "NN",
                "CrossMode": "DTCS->" if dcs else "Tone->Tone",
                "Mode": mode,
                "TStep": "5.00",
                "Skip": "",
                "Comment": _cell(", ".join(filter(None, said))),
            }
        )
        number += 1
    return out.getvalue()


def _aprs(store, now, notes):
    # Raw Dire Wolf text doesn't establish receipt time. Use the timestamped
    # message store, excluding workbench recordings and simulator output.
    if store is None:
        return set()
    result = store.search(
        kind="aprs", since=now - DAY, until=math.nextafter(now, math.inf), limit=MAX_APRS
    )
    if result["total"] > MAX_APRS:
        notes.append(f"APRS matches use the latest {MAX_APRS} packets.")
    calls = set()
    for item in result["items"]:
        call, data = item.get("ident"), item.get("data")
        if (
            not isinstance(call, str)
            or len(call) > 24
            or item.get("run") is not None
            or not isinstance(data, dict)
            or data.get("simulated")
            or data.get("demo")
        ):
            continue
        # Only APRS SSIDs 0..15 are removed. Never collapse /P, /M or prefixes.
        calls.add(re.sub(r"-(?:[0-9]|1[0-5])$", "", call.strip().upper()))
    return calls


def _survey(folder, home, now, frequencies):
    latest = {}
    for row in _rows(folder, "measurements.json", MAX_POINT_BYTES, MAX_POINTS):
        freq, stamp, floor = row.get("freq"), row.get("time"), row.get("floor_db")
        point = row.get("lat"), row.get("lon")
        if (
            not _between(freq, 9000, 6e9)
            or freq not in frequencies
            or not _between(stamp, 0, now)
            or stamp <= 0
            or not _between(floor, -250, 50)
            or row.get("simulated")
            or row.get("source") not in ("box", "gps", "device", "picked")
            or not _valid(*point)
            or distance_km(home, point) > RADIUS_KM
        ):
            continue
        if freq not in latest or stamp > latest[freq]["time"]:
            latest[freq] = {"time": stamp, "floor_db": floor}
    return latest


def nearby(args, manager, now: float, *, wspr_calls=frozenset()) -> dict:
    """Nearest locally stored output frequencies. wspr_calls is the 24 h set from Ham info."""
    settings = getattr(manager, "settings", None)
    home = getattr(settings, "location", None)
    if not isinstance(home, (tuple, list)) or len(home) < 2 or not _valid(*home[:2]):
        return {
            "sites": [],
            "total": 0,
            "note": "Set the station position to find nearby repeaters.",
        }
    try:
        folder = rfmap_folder(args)
    except ImportError:
        return {
            "sites": [],
            "total": 0,
            "note": "Install sdrdsp or give --rfmap-dir an absolute path.",
        }
    notes = []
    sites, total, beacons, beacon_total = _directory(folder, home, notes)
    if not sites:
        if not notes:
            notes.append("No valid directory entries within 100 km.")
    elif getattr(settings, "demo", False) or getattr(args, "simulate", None) is not None:
        notes.append("Simulation. Local reception and survey matches are disabled.")
    else:
        try:
            aprs = _aprs(getattr(manager, "message_store", None), now, notes)
        except (sqlite3.Error, ValueError, OSError, RecursionError, OverflowError):
            aprs = set()
            notes.append("APRS log unavailable.")
        try:
            survey = _survey(folder, home, now, {s["freq"] for s in sites})
        except FileNotFoundError:
            survey = {}
        except (ValueError, OSError, RecursionError):
            survey = {}
            notes.append("RF Map survey unavailable.")
        for s in sites:
            call = s["name"].upper()
            if HAM.fullmatch(call):
                s["heard"] = [
                    label
                    for label, group in (("APRS", aprs), ("WSPR", wspr_calls))
                    if call in group
                ]
            if s["freq"] in survey:
                s["survey"] = survey[s["freq"]]
    return {
        "sites": sites,
        "total": total,
        "beacons": beacons,
        "beacon_total": beacon_total,
        "note": " ".join(notes),
    }


def hf_beacons(home, now: float) -> dict | None:
    """The NCDXF/IARU beacons seen from here. None when sdrdsp is not installed."""
    try:
        from sdrdsp import beacons
    except ImportError:
        return None
    return beacons.view(tuple(home[:2]) if home else None, now)
