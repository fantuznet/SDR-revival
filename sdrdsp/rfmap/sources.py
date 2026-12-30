"""Open data about what makes radio noise, normalised to emitters, lines and areas.

    emitter  {"kind", "lat", "lon", "name", "eirp_dbm"?, "bands": [[lo_hz, hi_hz], ...], "source"}
    line     {"kind": "power_line" | "railway", "points": [[lat, lon], ...], "kv"?, "source"}
             or a plant or substation: its middle as the only point, and "outline" (rfmap.outlines)
             or "point_only" where the data has no outline of a large one
    area     {"kind": "industrial" | "commercial" | "residential" | ..., "ring": [[lat, lon], ...]}

Sources and their terms:

    OpenStreetMap via Overpass   masts and towers (with their communication tags),
                                 the frequencies mapped on them, airports,
                                 navaids and radars, power lines,
                                 electrified railways, trams and trolleybus wires,
                                 wind turbines, solar plants, land use. ODbL: credit
                                 "(c) OpenStreetMap contributors"; keep queries small.
    Official registers           transmitters and base stations of a country, from
                                 its regulator (rfmap.registers)
    OpenCelliD CSV export        mobile cells (CC BY-SA 4.0; download with your token)
    Transmitter list CSV         name,lat,lon,freq_mhz,erp_kw,kind,station,pi: your own list
    WiGLE                        WiFi density only. Your own WiGLE export, or the
                                 API with your account (non-commercial). Only counts
                                 per map cell are kept: no MAC addresses, no names
                                 (rfmap.wifi).
"""

from __future__ import annotations

import base64
import csv
import io
import json
import math
import re
import urllib.parse
import urllib.request
from collections.abc import Callable
from decimal import Decimal

from .. import broadcastbands
from . import outlines, repeaters, wifi

USER_AGENT = "sdrdsp-rfmap/1 (+https://github.com/fantuznet/sdr-revival)"
# Public servers with the whole planet, asked in turn when one is busy or down.
OVERPASS_SERVERS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
MAX_OVERPASS_BYTES = 128 << 20
# The dashboard stops the worker after 300 s. Leave it time to save the answer.
OVERPASS_BUDGET_S = 270.0
OVERPASS_TRY_S = 120.0
WIGLE_BUDGET_S = 240.0

MHZ = 1e6
OSM_REPEATER = "communication:amateur_radio:repeater"
OSM_BEACON = "communication:amateur_radio:beacon"
MAX_OSM_OUTPUTS = 8
MAX_OSM_CHANNELS = 32
MAX_OSM_LISTINGS = 10_000
MAX_STATION = 64  # characters of a station's name in your own list
_OUTPUT_UNITS = {"hz": 1, "khz": 1000, "mhz": 1_000_000, "ghz": 1_000_000_000}
# Where the country does not matter, and what a Swiss or a French mast sends on.
BANDS = {
    "fm": [list(broadcastbands.fm_band("CH"))],
    "dab": [[174 * MHZ, 240 * MHZ]],
    "tv": broadcastbands.tv("CH")[0],
    "mobile": broadcastbands.mobile("CH"),
    "airport": [[108 * MHZ, 137 * MHZ], [960 * MHZ, 1215 * MHZ]],
    "navaid": [[108 * MHZ, 118 * MHZ], [960 * MHZ, 1215 * MHZ]],
    "radar": [[1215 * MHZ, 1400 * MHZ], [2700 * MHZ, 2900 * MHZ], [5600 * MHZ, 5650 * MHZ]],
    "paging": [[146 * MHZ, 174 * MHZ]],
    "wifi": [[2400 * MHZ, 2500 * MHZ], [5150 * MHZ, 5850 * MHZ]],
    "comms": [[30 * MHZ, 1000 * MHZ]],  # unknown communication mast: assume wide
}
# What imports of older versions say outside Europe: the bands of Europe or of the USA.
OLD_BANDS = {
    "tv": (BANDS["tv"], broadcastbands.tv("US")[0]),
    "mobile": (BANDS["mobile"], broadcastbands.mobile("US")),
    "fm": (BANDS["fm"],),
}
# Typical EIRP (dBm) when the data does not say: big broadcast sites are
# tens of kW ERP; a mobile sector a few hundred W; an unknown mast ~100 W.
EIRP_DBM = {
    "fm": 70.0, "dab": 67.0, "tv": 70.0, "mobile": 53.0, "airport": 60.0, "navaid": 50.0,
    "radar": 90.0, "paging": 50.0, "wifi": 20.0, "comms": 50.0,
}  # fmt: skip


# Half of what a channel takes, for a broadcaster whose frequency is mapped. TV: by country.
CHANNEL_HALF_HZ = {"fm": 0.15 * MHZ, "dab": 0.768 * MHZ, "tv": 4 * MHZ}
UNKNOWN_BANDS = "bands not known here"

MASTS = {"mast", "tower", "antenna", "communications_tower"}
RAILWAYS = {"rail", "narrow_gauge", "light_rail", "tram", "subway"}
ELECTRIFIED = {"contact_line", "rail", "yes"}
SWITCHERS = {("generator", "wind"): "wind_turbine", ("plant", "solar"): "solar_plant"}


def bands_at(kind: str, lat: float, lon: float) -> list[list[float]]:
    """The usual bands of a kind of transmitter, where it stands (sdrdsp.broadcastbands).

    None at all where nobody knows them: better a mast without bands than on wrong ones.
    """
    if kind not in ("fm", "tv", "mobile"):
        return BANDS[kind]
    country = broadcastbands.here((lat, lon))
    if kind == "fm":
        return [list(broadcastbands.fm_band(country))]
    return broadcastbands.tv(country)[0] if kind == "tv" else broadcastbands.mobile(country)


def _usual(kind: str, lat: float, lon: float) -> dict:
    bands = bands_at(kind, lat, lon)
    return {"bands": bands} if bands else {"bands": [], "info": UNKNOWN_BANDS}


def with_todays_bands(e: dict) -> dict:
    """An emitter imported by an older version, which took the European bands everywhere."""
    if e.get("bands") not in OLD_BANDS.get(e.get("kind"), ()):
        return e
    return e | _usual(e["kind"], e["lat"], e["lon"])


def overpass_query(south: float, west: float, north: float, east: float) -> str:
    # "out tags" leaves out the members of a relation, and with them the outline
    # of a large plant or substation.
    b = f"({south:.5f},{west:.5f},{north:.5f},{east:.5f})"
    return f"""[out:json][timeout:90];
(
  nwr["man_made"~"^(mast|tower|antenna|communications_tower)$"]{b};
  nwr["tower:type"="communication"]{b};
  nwr["communication:amateur_radio"~"^(yes|repeater)$"]{b};
  nwr["amateur_radio"="repeater"]{b};
  nwr["{OSM_REPEATER}"]{b};
  nwr["{OSM_REPEATER}:frequency_out"]{b};
  nwr["{OSM_BEACON}"]{b};
  nwr["aeroway"~"^(aerodrome|heliport)$"]{b};
  nwr["navigationaid"]{b};
  nwr["airmark"="beacon"]{b};
  nwr["man_made"="monitoring_station"]["monitoring:radar"]{b};
  way["power"~"^(line|minor_line|cable)$"]{b};
  nwr["power"="substation"]{b};
  way["railway"~"^({"|".join(sorted(RAILWAYS))})$"]["electrified"~"^(contact_line|rail|yes)$"]["tunnel"!="yes"]{b};
  way["trolley_wire"="yes"]{b};
  nwr["power"="generator"]["generator:source"="wind"]{b};
  nwr["power"="plant"]["plant:source"="solar"]{b};
  way["landuse"~"^(industrial|commercial|retail|residential)$"]{b};
)->.all;
relation.all["power"]->.plants;
(.all; - .plants;);
out tags geom;
.plants out body geom;"""


def _kv(tags: dict) -> float | None:
    v = str(tags.get("voltage", "")).split(";")[0]
    try:
        return float(v) / 1000
    except ValueError:
        return None


def _centre(el: dict) -> tuple[float, float] | None:
    if "lat" in el:
        return float(el["lat"]), float(el["lon"])
    if "center" in el:
        return float(el["center"]["lat"]), float(el["center"]["lon"])
    g = el.get("geometry")
    if g:
        g = g[:-1] if len(g) > 1 and g[0] == g[-1] else g  # a ring names its start twice
        return sum(p["lat"] for p in g) / len(g), sum(p["lon"] for p in g) / len(g)
    b = el.get("bounds")
    if b:
        return (b["minlat"] + b["maxlat"]) / 2, (b["minlon"] + b["maxlon"]) / 2
    return None


def _ground(el: dict) -> dict:
    """What is known of the ground that a plant or a substation covers."""
    if ring := outlines.outline(el):
        return {"outline": ring}
    return {"point_only": True} if outlines.only_a_point(el) else {}


def _says_yes(tags: dict, *names: str) -> bool:
    """communication:NAME with any value but "no" ("yes", "dvb-t2", "gsm;lte")."""
    return any(tags.get(f"communication:{n}", "no") != "no" for n in names)


def _mast_kind(tags: dict) -> str | None:
    """What a mast or tower most likely radiates; None: it carries no antennas."""
    if tags.get("communication:radio") == "dab" or _says_yes(tags, "dab", "radio:dab"):
        return "dab"
    if _says_yes(tags, "radio", "radio:fm"):
        return "fm"
    if _says_yes(tags, "television"):
        return "tv"
    if _says_yes(
        tags, "mobile_phone", "gsm", "umts", "lte", "5g", "nr", "gsm-r"
    ) or "mobile" in tags.get("communication", ""):
        return "mobile"
    if _says_yes(tags, "paging"):
        return "paging"
    use = tags.get("tower:type")
    if use == "communication" or _says_yes(tags, "microwave", "amateur_radio"):
        return "comms"
    # Towers of churches, castles and floodlights are no transmitters, and most
    # towers say what they are. A mast or antenna that does not is one for radio.
    return "comms" if use is None and tags.get("man_made") != "tower" else None


def _osm_channels(kind: str, tags: dict, lat: float, lon: float) -> dict:
    """The exact channels of a broadcast mast, where mappers wrote them (frequency=88.5 MHz).

    Its other channels, if they left some out, are then not on the map.
    """
    whole = _usual(kind, lat, lon)
    usual = whole["bands"]
    if kind not in CHANNEL_HALF_HZ:
        return whole
    found = _osm_outputs(tags.get("frequency", ""), MAX_OSM_CHANNELS)
    found = sorted(hz for hz in found if any(lo <= hz <= hi for lo, hi in usual))
    if not found:
        return whole
    half = CHANNEL_HALF_HZ[kind]
    if kind == "tv":
        half = broadcastbands.tv(broadcastbands.here((lat, lon)))[1] / 2
    return {
        "bands": [[hz - half, hz + half] for hz in found],
        "info": ", ".join(f"{hz / MHZ:g}" for hz in found) + " MHz",
    }


def _osm_outputs(raw: str, most: int = MAX_OSM_OUTPUTS) -> list[int]:
    """OSM frequencies default to Hz. Never guess units for bare decimals."""
    if not isinstance(raw, str) or len(raw) > 255 or raw.count(";") >= most:
        return []
    outputs = []
    for item in raw.split(";"):
        value = item.strip().lower()
        if re.fullmatch(r"[0-9]{7,10}", value):
            hz = int(value)
        else:
            match = re.fullmatch(r"([0-9]{1,10}(?:[.,][0-9]{1,9})?) *([kmg]?hz)", value)
            if not match:
                continue
            amount, unit = match.groups()
            exact = Decimal(amount.replace(",", ".")) * _OUTPUT_UNITS[unit]
            hz = int(exact)
            if hz != exact:
                continue
        if 9000 <= hz <= 6_000_000_000 and hz not in outputs:
            outputs.append(hz)
    return outputs


def _osm_shift(raw) -> int | None:
    """Hz to the repeater's input, e.g. -600000 or "-7.6 MHz"."""
    if not isinstance(raw, str):
        return None
    size = raw.strip().removeprefix("+")
    down = size.startswith("-")
    size = size.removeprefix("-").strip()
    # Below 1 MHz the value has six digits, one less than an output frequency.
    hz = [int(size)] if re.fullmatch(r"[0-9]{5,6}", size) else _osm_outputs(size)
    return (-hz[0] if down else hz[0]) if len(hz) == 1 else None


def _osm_details(tags: dict, output: int) -> dict:
    def tag(name):
        return tags.get(f"{OSM_REPEATER}:{name}")

    dcs = tag("dcs")
    return repeaters.details(
        output,
        shift=_osm_shift(tag("shift")),
        # The wiki writes DCS as three bare digits, which elsewhere are Hz.
        tone=tag("ctcss") or (f"D{dcs}" if dcs else tag("toneburst")),
    )


def _osm_amateur_sites(tags: dict, lat: float, lon: float) -> list[dict]:
    amateur = tags.get("communication:amateur_radio")
    repeater = tags.get(OSM_REPEATER)
    beacon = tags.get(OSM_BEACON, "no") != "no"
    if amateur == "no" or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return []
    # Generic mast frequencies and repeater input frequencies are unrelated
    # to a receiver's tuning. Only the dedicated output key is unambiguous.
    raw = tags.get(f"{OSM_REPEATER}:frequency_out")
    outputs = _osm_outputs(raw) if raw and repeater != "no" else []
    if not (
        amateur in ("yes", "repeater")
        or tags.get("amateur_radio") == "repeater"
        or (isinstance(repeater, str) and repeater and repeater != "no")
        or beacon
        or outputs
    ):
        return []
    label = "Amateur radio site"
    for value in (
        tags.get("communication:amateur_radio:callsign"),
        repeater,
        tags.get("ref"),
        tags.get("name"),
    ):
        if (
            isinstance(value, str)
            and len(value) <= 255
            and value.strip().lower() not in ("", "yes", "no")
            and value.isprintable()
        ):
            label = value.strip()[:64]
            break
    site = {"name": label, "lat": lat, "lon": lon, "source": "osm"}
    if not outputs:
        # OpenStreetMap documents no frequency for a beacon: only its place is sure.
        return [{**site, "kind": "beacon"} if beacon and not repeater else site]
    mode = tags.get(f"{OSM_REPEATER}:modulation")
    if isinstance(mode, str) and 0 < len(mode) <= 24 and mode.isprintable() and len(outputs) == 1:
        site["mode"] = mode
    if len(outputs) > 1:  # one set of tags cannot say which output it is about
        return [{**site, "freq": hz} for hz in outputs]
    return [{**site, "freq": outputs[0], **_osm_details(tags, outputs[0])}]


def parse_overpass(data: dict) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {"emitters": [], "lines": [], "areas": []}
    sites = []
    for el in data.get("elements", []):
        tags = el.get("tags", {})
        name = tags.get("name", "")
        if tags.get("power") in ("line", "minor_line", "cable") and el.get("geometry"):
            if tags.get("power") == "cable":
                continue  # underground: no corona noise
            out["lines"].append(
                {"kind": "power_line", "kv": _kv(tags) or (20.0 if tags["power"] == "minor_line" else 110.0),
                 "points": [[p["lat"], p["lon"]] for p in el["geometry"]], "source": "osm"}
            )  # fmt: skip
            continue
        rail = tags.get("railway") in RAILWAYS and tags.get("electrified") in ELECTRIFIED
        if (rail or tags.get("trolley_wire") == "yes") and el.get("geometry"):
            if tags.get("tunnel") == "yes":
                continue
            out["lines"].append(
                {"kind": "railway", "kv": _kv(tags) or (15.0 if rail else 0.6),
                 "points": [[p["lat"], p["lon"]] for p in el["geometry"]], "source": "osm"}
            )  # fmt: skip
            continue
        if tags.get("landuse") and el.get("geometry"):
            out["areas"].append(
                {
                    "kind": tags["landuse"],
                    "ring": [[p["lat"], p["lon"]] for p in el["geometry"]],
                    "source": "osm",
                }
            )
            continue
        c = _centre(el)
        if c is None:
            continue
        if len(sites) < MAX_OSM_LISTINGS:
            sites.extend(_osm_amateur_sites(tags, *c)[: MAX_OSM_LISTINGS - len(sites)])
        if tags.get("aeroway") in ("aerodrome", "heliport"):
            kind = "airport"
        elif tags.get("navigationaid") or tags.get("airmark") == "beacon":
            kind = "navaid"
        elif tags.get("monitoring:radar", "no") != "no":
            kind = "radar"
        elif switcher := SWITCHERS.get(
            (tags.get("power"), tags.get("generator:source") or tags.get("plant:source"))
        ):
            site = {"kind": switcher, "points": [list(c)], "source": "osm"}
            out["lines"].append(site | (_ground(el) if switcher == "solar_plant" else {}))
            continue
        elif tags.get("power") == "substation":
            small = tags.get("substation") == "minor_distribution"
            out["lines"].append(
                {
                    "kind": "substation",
                    # Without a voltage: the transformer kiosk of a street, or a big one.
                    "kv": _kv(tags) or (20.0 if small else 110.0),
                    "points": [list(c)],
                    "source": "osm",
                    **({} if small else _ground(el)),
                }
            )
            continue
        elif tags.get("man_made") in MASTS or tags.get("tower:type") == "communication":
            kind = _mast_kind(tags)
            if kind is None:
                continue
        else:
            continue  # nothing that radiates
        out["emitters"].append(
            {"kind": kind, "lat": c[0], "lon": c[1], "name": name, "eirp_dbm": EIRP_DBM[kind],
             **_osm_channels(kind, tags, *c), "source": "osm"}
        )  # fmt: skip
    if sites:
        out["repeaters"] = sites
    return out


def fm_stations(e: dict) -> list[list]:
    """What an emitter says for the station finder: [[Hz, station, RDS code or None], ...].

    A row of your own list without the column `station` is called by its name.
    """
    if "stations" in e or e.get("source") != "list":
        return e.get("stations", [])
    bands = e.get("bands") or []
    if e.get("kind") not in ("fm", "comms") or len(bands) != 1:
        return []
    low, high = bands[0]
    hz = (low + high) / 2
    exact = abs(high - low - 2 * CHANNEL_HALF_HZ["fm"]) < 1
    if not exact or not broadcastbands.FM_ANYWHERE[0] <= hz / MHZ <= broadcastbands.FM_ANYWHERE[1]:
        return []  # a whole band, or another one
    return [[round(hz), str(e.get("name") or ""), None]]


def _own_station(row: dict, hz: float) -> dict:
    """The columns `station` and `pi`, which only the station finder uses."""
    name, code = ((row.get(k) or "").strip() for k in ("station", "pi"))
    code = code.upper() if re.fullmatch(r"[0-9A-Fa-f]{4}", code) else None
    if not (name or code):
        return {}
    return {"stations": [[round(hz), name[:MAX_STATION] or row.get("name", ""), code]]}


def parse_transmitters(text: str) -> list[dict]:
    """CSV with a header: name,lat,lon,freq_mhz,erp_kw,kind, for FM also station,pi
    and for DAB+ tii, main-sub (extra columns ignored)."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            lat, lon = float(row["lat"]), float(row["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        kind = (row.get("kind") or "comms").strip().lower()
        kind = kind if kind in BANDS else "comms"
        try:
            f = float(row.get("freq_mhz") or "nan") * MHZ
        except ValueError:
            f = math.nan
        if math.isfinite(f):
            half = CHANNEL_HALF_HZ["fm"]
            code = re.fullmatch(r"\s*(\d{1,2})-(\d{1,2})\s*", row.get("tii") or "")
            more = {"bands": [[f - half, f + half]], **_own_station(row, f)}
            if kind == "dab" and code:
                more["tii"] = f"{int(code[1])}-{int(code[2])}"
        else:
            more = _usual(kind, lat, lon)
        try:
            # ERP (kW, dipole) to EIRP (dBm): +2.15 dB.
            eirp = 10 * math.log10(float(row["erp_kw"]) * 1e6) + 2.15
        except (KeyError, TypeError, ValueError):
            eirp = EIRP_DBM[kind]
        out.append({"kind": kind, "lat": lat, "lon": lon, "name": row.get("name", ""), "eirp_dbm": eirp,
                    **more, "source": "list"})  # fmt: skip
    return out


def parse_opencellid(text: str) -> list[dict]:
    """OpenCelliD CSV export (radio,mcc,net,area,cell,unit,lon,lat,range,...); one emitter per site."""
    sites: dict[tuple[float, float], dict] = {}
    for row in csv.reader(io.StringIO(text)):
        if not row or row[0] == "radio":
            continue
        try:
            lon, lat = float(row[6]), float(row[7])
        except (IndexError, ValueError):
            continue
        key = (round(lat, 4), round(lon, 4))  # cells of one site share a mast
        if key not in sites:
            sites[key] = {"kind": "mobile", "lat": lat, "lon": lon, "name": "", "cells": 0,
                          "eirp_dbm": EIRP_DBM["mobile"], **_usual("mobile", lat, lon),
                          "source": "opencellid"}  # fmt: skip
        sites[key]["cells"] += 1
    return list(sites.values())


def parse_wigle_csv(text: str) -> list[tuple[float, float]]:
    """One position (lat, lon) per WiFi network in a WiGLE export; identities are dropped."""
    # Only the CSV reader knows where a row ends: a network's name may hold
    # any character, such as the ones that str.splitlines takes for a new line.
    rows = io.StringIO(text, newline="")
    if not rows.readline().startswith("WigleWifi"):
        rows.seek(0)
    return wifi.positions(rows)


class WigleError(Exception):
    """WiGLE stopped answering; tiles holds what it had counted by then."""

    def __init__(self, message: str, tiles: list[dict]):
        super().__init__(message)
        self.tiles = tiles


def _wigle_problem(code: int | None = None, message: str = "") -> str:
    if code == 401:
        return "WiGLE did not accept this API name or token (wigle.net > Account > API Token)"
    if code == 429 or "too many" in message.lower():
        return "your WiGLE account has reached its limit of questions for now: go on tomorrow"
    if code is not None:
        return f"WiGLE refused the question (HTTP {code})"
    return "WiGLE refused the question"


def _wigle_total(req, opener: Callable | None) -> int:
    """totalResults of one search. Raises ValueError with what to tell the user."""
    import urllib.error

    try:
        with (opener or urllib.request.urlopen)(req, timeout=30) as r:
            reply = json.loads(r.read(1 << 20).decode())
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ValueError(_wigle_problem(exc.code)) from None
    except OSError:
        raise ValueError("could not reach WiGLE: is the box online?") from None
    except ValueError:
        raise ValueError("WiGLE sent an unexpected answer") from None
    if not isinstance(reply, dict):
        raise ValueError("WiGLE sent an unexpected answer")
    if reply.get("success") is False:
        raise ValueError(_wigle_problem(message=str(reply.get("message", ""))))
    total = reply.get("totalResults")
    # No number is not "no networks".
    if type(total) is not int or total < 0:
        raise ValueError("WiGLE sent an unexpected answer")
    return total


def wigle_tiles(bbox: tuple[float, float, float, float], tiles: int) -> list[tuple]:
    """(south, west, north, east) of tiles x tiles boxes, the middle ones first:
    a limit reached half way then leaves out the edges, not the place itself."""
    south, west, north, east = bbox
    dlat, dlon = (north - south) / tiles, (east - west) / tiles
    order = sorted(
        ((i, j) for i in range(tiles) for j in range(tiles)),
        key=lambda t: (t[0] - (tiles - 1) / 2) ** 2 + (t[1] - (tiles - 1) / 2) ** 2,
    )
    return [
        (south + dlat * i, west + dlon * j, south + dlat * (i + 1), west + dlon * (j + 1))
        for i, j in order
    ]


def wigle_tile(box: tuple, count: int = 0) -> dict:
    s, w, n, e = box
    km2 = (n - s) * 111.2 * (e - w) * 111.2 * math.cos(math.radians((s + n) / 2))
    return {"lat": (s + n) / 2, "lon": (w + e) / 2, "count": count, "area_km2": km2}


def wigle_counts(bbox: tuple[float, float, float, float], tiles: int, name: str, token: str,
                 opener: Callable | None = None, skip: Callable | None = None,
                 clock: Callable | None = None) -> list[dict]:  # fmt: skip
    """Network counts per tile from the WiGLE API (totalResults only; no records kept).

    skip(tile) is true for a tile counted lately. Raises WigleError with the
    tiles counted so far when WiGLE refuses, is slow or cannot be reached.
    """
    import time

    clock = clock or time.monotonic
    end = clock() + WIGLE_BUDGET_S
    auth = base64.b64encode(f"{name}:{token}".encode()).decode()
    out: list[dict] = []
    for box in wigle_tiles(bbox, tiles):
        if skip and skip(wigle_tile(box)):
            continue
        if clock() > end:
            raise WigleError("WiGLE answers slowly: run it again for the other tiles", out)
        s, w, n, e = box
        q = urllib.parse.urlencode({"latrange1": s, "latrange2": n, "longrange1": w, "longrange2": e,
                                    "resultsPerPage": 1})  # fmt: skip
        req = urllib.request.Request(
            "https://api.wigle.net/api/v2/network/search?" + q,
            headers={"Authorization": f"Basic {auth}", "User-Agent": USER_AGENT},
        )
        try:
            out.append(wigle_tile(box, _wigle_total(req, opener)))
        except ValueError as exc:
            raise WigleError(str(exc), out) from None
    return out


class OverpassAnswer(dict):
    """The JSON answer, and which server gave it."""

    server = ""


def overpass_problem(data) -> str | None:
    """Why an answer is no map data. Overpass reports running out of time or
    memory as HTTP 200 with the elements it had so far and a remark."""
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        return "Overpass answered something that is not map data"
    if "error" in str(data.get("remark", "")).lower():
        return "Overpass ran out of time or memory for this area: choose a smaller radius"
    return None


def _ask_overpass(url: str, body: bytes, opener: Callable, timeout: float) -> OverpassAnswer:
    req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT})
    with opener(req, timeout=timeout) as r:
        data = r.read(MAX_OVERPASS_BYTES + 1)
    if len(data) > MAX_OVERPASS_BYTES:
        raise ValueError("the open data for this area is too big: choose a smaller radius")
    answer = OverpassAnswer(json.loads(data.decode("utf-8")))
    answer.server = url.split("://", 1)[-1].split("/", 1)[0]
    return answer


def fetch_overpass(bbox: tuple[float, float, float, float], opener: Callable | None = None,
                   tries: int = 4, pause: float = 10.0, clock: Callable | None = None,
                   sleep: Callable | None = None) -> OverpassAnswer:  # fmt: skip
    """POST the query to the public servers in turn until one has an answer.

    They answer 429/502/504 when busy, or not at all: the next try goes to the
    other server, after a pause once each was asked. When none can even be
    connected to, the box is offline and there is no point in waiting.
    $SDRDSP_OVERPASS names another instance (your own, or a mirror), which is
    then the only one asked.
    """
    import os
    import time
    import urllib.error

    clock, sleep = clock or time.monotonic, sleep or time.sleep
    own = os.environ.get("SDRDSP_OVERPASS")
    servers = (own,) if own else OVERPASS_SERVERS
    body = urllib.parse.urlencode({"data": overpass_query(*bbox)}).encode()
    end = clock() + OVERPASS_BUDGET_S
    problem: Exception | None = None
    unreachable = 0
    for attempt in range(tries):
        if unreachable == len(servers):
            break
        if attempt and attempt % len(servers) == 0:
            sleep(min(pause * attempt, max(0.0, end - clock())))
        left = end - clock()
        if problem and left < 5:
            break
        try:
            answer = _ask_overpass(
                servers[attempt % len(servers)],
                body,
                opener or urllib.request.urlopen,
                min(OVERPASS_TRY_S, left),
            )
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 502, 503, 504):
                raise
            problem, unreachable = exc, 0
        except OSError as exc:
            late = isinstance(getattr(exc, "reason", exc), TimeoutError)
            problem, unreachable = exc, 0 if late else unreachable + 1
        else:
            unreachable = 0
            if attempt == tries - 1 or not overpass_problem(answer):
                return answer
            problem = ValueError(overpass_problem(answer))
    raise problem or RuntimeError("unreachable")
