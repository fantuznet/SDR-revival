"""Read-only clients for public radio and space-weather data.

Each source has a `url(**params)` (pure, tested), a `parse(payload)` that
turns the platform's JSON into records (pure, tested) and is fetched with
`fetch(name, **params)`. Hosts can be overridden (`base=`) for mirrors and
tests. Requests carry a generic User-Agent and nothing about you, except
where a platform needs a key you configured (aprs.fi) or a filter you chose.

Source        What                                         Why here
------------  -------------------------------------------  ------------------------------
swpc-xray     GOES X-ray flux, last day (NOAA SWPC)        check the `sid` flare detector
swpc-kp       planetary K index (NOAA SWPC)                explain HF and aurora openings
wspr          WSPR spots for a callsign (wspr.live)         the `wspr` panel's archive half
opensky       aircraft states in a box (OpenSky Network)   compare with your own ADS-B
satnogs       transmitters of a satellite (SatNOGS DB)     frequencies for `doppler-pass`
sondehub      radiosondes near a point (SondeHub)          temperatures aloft vs airliners
aprs-fi       last position of callsigns (aprs.fi, key)    APRS history
aprs-is       live APRS packets near a point (read-only)   more stations than RF hears
"""

from __future__ import annotations

import json
import re
import socket
import urllib.parse
import urllib.request
from datetime import datetime

from .. import __version__

UA = f"sdrbox/{__version__} (+https://github.com/fantuznet/sdr-revival)"
CALL = re.compile(r"^[A-Z0-9/-]{3,12}$")


def _ts(text) -> float | None:
    if text is None:
        return None
    if isinstance(text, int | float):
        return float(text)
    s = str(text)
    if s.replace(".", "", 1).isdigit():
        return float(s)
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _call(c: str) -> str:
    c = c.upper().strip()
    if not CALL.match(c):
        raise ValueError(f"not a callsign: {c!r}")
    return c


# ------------------------------------------------------------------ the sources


class Source:
    name = ""
    base = ""
    help = ""

    def url(self, **p) -> str:
        raise NotImplementedError

    def parse(self, payload: str) -> list[dict]:
        raise NotImplementedError


class SwpcXray(Source):
    name, base = "swpc-xray", "https://services.swpc.noaa.gov"
    help = "GOES X-ray flux, last 24 h"

    def url(self, **p):
        return f"{p.get('base', self.base)}/json/goes/primary/xrays-1-day.json"

    def parse(self, payload):
        out = []
        for r in json.loads(payload):
            if r.get("energy") != "0.1-0.8nm":
                continue
            flux = _num(r.get("flux"))
            out.append({"source": self.name, "kind": "space-weather", "time": _ts(r["time_tag"]), "id": f"GOES-{r.get('satellite', '')}", "xray_flux_wm2": flux, "flare_class": flare_class(flux)})  # fmt: skip
        return out


def flare_class(flux: float | None) -> str | None:
    if not flux or flux <= 0:
        return None
    for letter, lo in (("X", 1e-4), ("M", 1e-5), ("C", 1e-6), ("B", 1e-7), ("A", 1e-8)):
        if flux >= lo:
            return f"{letter}{flux / lo:.1f}"
    return "A0"


class SwpcKp(Source):
    name, base = "swpc-kp", "https://services.swpc.noaa.gov"
    help = "Planetary K index (geomagnetic activity)"

    def url(self, **p):
        return f"{p.get('base', self.base)}/products/noaa-planetary-k-index.json"

    def parse(self, payload):
        data = json.loads(payload)
        rows = data
        if data and isinstance(data[0], list):  # header row, then rows
            head = data[0]
            rows = [dict(zip(head, r, strict=False)) for r in data[1:]]
        return [
            {"source": self.name, "kind": "space-weather", "time": _ts(r["time_tag"]), "id": "Kp", "kp": _num(r.get("Kp") or r.get("kp_index"))}
            for r in rows
        ]  # fmt: skip


class WsprLive(Source):
    name, base = "wspr", "https://db1.wspr.live"
    help = "WSPR spots sent or heard by a callsign (call=..., hours=24, limit=1000)"

    def url(self, **p):
        call = _call(str(p["call"]))
        hours, limit = int(p.get("hours", 24)), int(p.get("limit", 1000))
        q = (
            "SELECT time, band, rx_sign, rx_loc, tx_sign, tx_loc, distance, frequency, power, snr "
            f"FROM wspr.rx WHERE (tx_sign = '{call}' OR rx_sign = '{call}') "
            f"AND time > subtractHours(now(), {hours}) ORDER BY time DESC LIMIT {limit} FORMAT JSONEachRow"
        )
        return f"{p.get('base', self.base)}/?" + urllib.parse.urlencode({"query": q})

    def parse(self, payload):
        from ..inventions.wspr import parse_archive_row
        from .records import from_wspr

        spots = [
            s
            for s in (
                parse_archive_row(json.loads(ln)) for ln in payload.splitlines() if ln.strip()
            )
            if s
        ]
        return from_wspr(spots, source=self.name)


class OpenSky(Source):
    name, base = "opensky", "https://opensky-network.org"
    help = "Aircraft in a box (box=lat_min,lon_min,lat_max,lon_max)"

    def url(self, **p):
        lamin, lomin, lamax, lomax = (float(x) for x in str(p["box"]).split(","))
        q = urllib.parse.urlencode({"lamin": lamin, "lomin": lomin, "lamax": lamax, "lomax": lomax})
        return f"{p.get('base', self.base)}/api/states/all?{q}"

    def parse(self, payload):
        data = json.loads(payload)
        out = []
        for s in data.get("states") or []:
            if s[5] is None or s[6] is None:
                continue
            out.append(
                {
                    "source": self.name, "kind": "aircraft", "time": s[3] or data.get("time"),
                    "id": s[0], "callsign": (s[1] or "").strip(), "lat": s[6], "lon": s[5],
                    "alt_m": s[7], "speed_ms": s[9], "track_deg": s[10], "on_ground": s[8],
                }
            )  # fmt: skip
        return out


class SatnogsTransmitters(Source):
    name, base = "satnogs", "https://db.satnogs.org"
    help = "Transmitters of a satellite (norad=25544)"

    def url(self, **p):
        return f"{p.get('base', self.base)}/api/transmitters/?satellite__norad_cat_id={int(p['norad'])}&format=json"

    def parse(self, payload):
        return [
            {
                "source": self.name, "kind": "satellite", "id": str(t.get("norad_cat_id", "")),
                "freq_hz": t.get("downlink_low"), "text": t.get("description"), "mode": t.get("mode"),
                "alive": t.get("alive"), "status": t.get("status"),
            }
            for t in json.loads(payload)
        ]  # fmt: skip


class SondeHub(Source):
    name, base = "sondehub", "https://api.v2.sondehub.org"
    help = "Radiosondes near a point (near=lat:lon, km=300)"

    def url(self, **p):
        lat, lon = (float(x) for x in str(p["near"]).split(":"))
        km = float(p.get("km", 300))
        return f"{p.get('base', self.base)}/sondes?" + urllib.parse.urlencode(
            {"lat": lat, "lon": lon, "distance": int(km * 1000)}
        )

    def parse(self, payload):
        data = json.loads(payload)
        out = []
        for serial, t in data.items() if isinstance(data, dict) else []:
            out.append(
                {
                    "source": self.name, "kind": "radiosonde", "time": _ts(t.get("datetime")), "id": serial,
                    "lat": _num(t.get("lat")), "lon": _num(t.get("lon")), "alt_m": _num(t.get("alt")),
                    "temp_c": _num(t.get("temp")), "humidity": _num(t.get("humidity")),
                    "freq_hz": (_num(t.get("frequency")) or 0) * 1e6 or None, "text": t.get("type"),
                }
            )  # fmt: skip
        return out


class AprsFi(Source):
    name, base = "aprs-fi", "https://api.aprs.fi"
    help = "Last positions of callsigns (calls=A,B; needs aprs_fi.api_key in the sharing config)"

    def url(self, **p):
        calls = ",".join(_call(c) for c in str(p["calls"]).split(","))
        q = urllib.parse.urlencode(
            {"name": calls, "what": "loc", "apikey": p["key"], "format": "json"}
        )
        return f"{p.get('base', self.base)}/api/get?{q}"

    def parse(self, payload):
        data = json.loads(payload)
        if data.get("result") != "ok":
            raise RuntimeError(f"aprs.fi: {data.get('description', 'error')}")
        return [
            {"source": self.name, "kind": "position", "time": _ts(e.get("time")), "id": e.get("name"), "lat": _num(e.get("lat")), "lon": _num(e.get("lng")), "alt_m": _num(e.get("altitude")), "text": e.get("comment")}
            for e in data.get("entries", [])
        ]  # fmt: skip


SOURCES = {
    s.name: s
    for s in (
        SwpcXray(),
        SwpcKp(),
        WsprLive(),
        OpenSky(),
        SatnogsTransmitters(),
        SondeHub(),
        AprsFi(),
    )
}


def get(url: str, timeout: float = 20.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def fetch(name: str, **params) -> list[dict]:
    src = SOURCES[name]
    return src.parse(get(src.url(**params)))


# ------------------------------------------------------- APRS-IS, read-only


def aprs_is_lines(
    server: str,
    near: str,
    km: float = 50,
    count: int = 50,
    timeout: float = 30.0,
    call: str = "N0CALL",
) -> list[str]:
    """Receive `count` live packets around `near` (lat:lon). Passcode -1 = listen only."""
    host, _, port = server.partition(":")
    lat, lon = (float(x) for x in near.split(":"))
    login = (
        f"user {call} pass -1 vers sdrbox {__version__} filter r/{lat:.2f}/{lon:.2f}/{int(km)}\r\n"
    )
    out: list[str] = []
    with socket.create_connection((host, int(port or 14580)), timeout=timeout) as s:
        s.sendall(login.encode())
        f = s.makefile("r", encoding="latin-1", newline="\n")
        for line in f:
            line = line.rstrip("\r\n")
            if not line or line.startswith("#"):
                continue
            out.append(line)
            if len(out) >= count:
                break
    return out
