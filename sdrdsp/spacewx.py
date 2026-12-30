"""Space weather and operating conditions for radio amateurs, cached for offline use.

One place that answers "what is the Sun doing, and what does it mean for the
bands right now", for `sdrdsp spacewx` and the sdrbox dashboard's Ham info
panel:

    solar flux (SFI), sunspot number, Kp, A index      NOAA SWPC
    X-ray flux, flare class, recent flares              GOES primary
    >=10 MeV protons and the S level                    GOES primary
    NOAA R/S/G scales now and for the next 3 days       noaa-scales.json
    alerts, warnings, watches (last 72 h)               alerts.json
    3-day forecast (Kp per 3 h, S1 and R1-R2/R3 odds)   3-day-forecast.txt
    nearest ionosonde foF2 / MUF                        prop.kc2g.com
    Dst, solar wind Bz / Bt / speed / density at L1     NOAA SWPC (kyoto-dst, RTSW)
    Hp30 (half-hourly planetary index)                  GFZ Potsdam
    nearest magnetic observatory: H, local K estimate   INTERMAGNET via BGS GIN
    declination, inclination, field strength            WMM2025, built in (sdrdsp.geomag)
    local weather now / 24 h / 3 days, radio hints      Open-Meteo (sdrdsp.localwx)
    HF / VHF band outlook, MUF and LUF                  propagation.windows / hf
    sunrise, sunset, twilight, grey line, aurora odds   computed here

Every source is fetched with a timeout into a small cache folder, one file per
source with the time it was fetched. A source that fails keeps its last good
copy, so the summary still works offline and says how old each part is.
Nothing here transmits or needs a radio.

    python3 -m sdrdsp spacewx                    # summary at the station's location
    python3 -m sdrdsp spacewx --offline --json   # from the cache only, as JSON
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import sys
import time
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import geomag, localwx
from .boxpaths import native
from .context import sources as ctx

USER_AGENT = "sdrdsp-spacewx/1 (+https://github.com/fantuznet/sdr-revival)"
SWPC = "https://services.swpc.noaa.gov"

# name -> (url, "json" | "text", refresh after seconds). The refresh times
# follow how often SWPC updates each product; nothing is fetched more often.
SOURCES: dict[str, tuple[str, str, int]] = {
    "scales": (SWPC + "/products/noaa-scales.json", "json", 600),
    "alerts": (SWPC + "/products/alerts.json", "json", 600),
    "kp": (ctx.URL_KP, "json", 900),
    "kp_forecast": (ctx.URL_KP_FORECAST, "json", 3600),
    "f107": (ctx.URL_F107, "json", 3 * 3600),
    "xray": (SWPC + "/json/goes/primary/xrays-6-hour.json", "json", 300),
    "flares": (SWPC + "/json/goes/primary/xray-flares-7-day.json", "json", 900),
    "protons": (SWPC + "/json/goes/primary/integral-protons-6-hour.json", "json", 600),
    "solar": (SWPC + "/text/daily-solar-indices.txt", "text", 3 * 3600),
    "geomag": (SWPC + "/text/daily-geomagnetic-indices.txt", "text", 3 * 3600),
    "forecast": (SWPC + "/text/3-day-forecast.txt", "text", 3600),
    "ionosonde": (ctx.URL_KC2G, "json", 900),
    "dst": (SWPC + "/products/kyoto-dst.json", "json", 1800),
    "sw_mag": (SWPC + "/json/rtsw/rtsw_mag_1m.json", "json", 300),
    "sw_wind": (SWPC + "/json/rtsw/rtsw_wind_1m.json", "json", 300),
}


def _url_hp30(lat, lon, now, obs):
    return geomag.url_hp30(now), ""


def _url_magobs(lat, lon, now, obs):
    code = geomag.nearest_observatory(lat, lon, obs)["code"]
    return geomag.url_observatory(code, now), code


COARSE = 0.0  # degrees: what the place in the question about the weather is rounded to


def _url_weather(lat, lon, now, obs):
    if COARSE:  # a station that moves: its questions of a day must not be a track
        lat, lon = round(lat / COARSE) * COARSE, round(lon / COARSE) * COARSE
    return localwx.url(lat, lon), f"{lat:.2f},{lon:.2f}"


# Sources whose address depends on the place or the time:
# name -> (url builder (lat, lon, now, observatory) -> (url, key), kind,
# refresh after seconds, URL prefix for saved responses). A cached copy for
# another key (another place or observatory) is not used.
LOCAL_SOURCES: dict[str, tuple[Callable, str, int, str]] = {
    "hp30": (_url_hp30, "json", 1800, geomag.GFZ),
    "magobs": (_url_magobs, "text", 900, geomag.GIN),
    "weather": (_url_weather, "json", 1800, localwx.URL),
}
# May fail without the run counting as broken (late, embargoed or quiet feeds).
SOFT = {"ionosonde", "magobs", "hp30"}
DEFAULT_CACHE = native("/var/lib/sdrbox/spacewx")
TIMEOUT_S = 20.0

# Geomagnetic north pole of the centred dipole (IGRF, epoch 2025). Good to a
# degree or two for the aurora rule of thumb below; not for navigation.
DIPOLE_POLE = (80.8, -72.8)


# ------------------------------------------------------------------ cache


def _now() -> float:
    return time.time()


def _http_get(url: str, timeout: float = TIMEOUT_S) -> str:  # pragma: no cover - network
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


class Cache:
    """One JSON file per source: {"fetched": unix time, "body": text, "error": ...}."""

    def __init__(self, folder: Path | str | None = None):
        self.folder = Path(folder) if folder else DEFAULT_CACHE

    def path(self, name: str) -> Path:
        return self.folder / f"{name}.json"

    def read(self, name: str) -> dict | None:
        try:
            return json.loads(self.path(name).read_text())
        except (OSError, ValueError):
            return None

    def write(self, name: str, entry: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.path(name).with_suffix(".tmp")
        tmp.write_text(json.dumps(entry))
        tmp.replace(self.path(name))


def targets(
    lat: float | None, lon: float | None, now: float, observatory: str | None = None
) -> dict[str, tuple[str, str, int, str | None]]:
    """{name: (url, kind, refresh_s, key)} for every source; the local ones
    only when the place is known."""
    out: dict[str, tuple[str, str, int, str | None]] = {
        n: (u, k, r, None) for n, (u, k, r) in SOURCES.items()
    }
    if lat is not None and lon is not None:
        when = datetime.fromtimestamp(now, UTC)
        for n, (build_url, kind, every, _) in LOCAL_SOURCES.items():
            try:
                url, key = build_url(lat, lon, when, observatory)
            except ValueError:
                continue
            out[n] = (url, kind, every, key)
    return out


def refresh(
    cache: Cache,
    names: list[str] | None = None,
    get: Callable[[str], str] | None = None,
    force: bool = False,
    now: float | None = None,
    lat: float | None = None,
    lon: float | None = None,
    observatory: str | None = None,
) -> dict[str, dict]:
    """Fetch the sources that are due (in parallel, each with a timeout).

    Returns {name: {"fetched", "tried", "error"}} for every source. A failure
    keeps the previous body and records the error and the time of the try.
    A local source is due at once when the place (its key) changed.
    """
    now = _now() if now is None else now
    get = get or _http_get
    plan = targets(lat, lon, now, observatory)
    names = [n for n in (names or plan) if n in plan]
    due = []
    out = {}
    for n in names:
        old = cache.read(n) or {}
        tried = old.get("tried") or old.get("fetched") or 0
        moved = plan[n][3] is not None and old.get("key") != plan[n][3]
        if force or moved or now - float(tried) >= plan[n][2]:
            due.append(n)
        same = not moved
        out[n] = {
            "fetched": old.get("fetched") if same else None,
            "tried": tried,
            "error": old.get("error") if same else None,
        }

    def one(n: str) -> tuple[str, str | None, str | None]:
        url, kind, _, _ = plan[n]
        try:
            body = get(url)
            if kind == "json":
                json.loads(body)  # a proxy's HTML error page is not data
            return n, body, None
        except Exception as exc:  # report and keep the old copy
            return n, None, f"{type(exc).__name__}: {exc}"[:300]

    if due:
        with ThreadPoolExecutor(max_workers=min(6, len(due))) as pool:
            for n, body, err in pool.map(one, due):
                old = cache.read(n) or {}
                key = plan[n][3]
                if body is None and key is not None and old.get("key") != key:
                    old = {}  # the old copy is for another place: do not show it here
                entry = {
                    "url": plan[n][0],
                    "fetched": now if body is not None else old.get("fetched"),
                    "tried": now,
                    "error": err,
                    "body": body if body is not None else old.get("body"),
                    "key": key if body is not None else old.get("key"),
                }
                try:
                    cache.write(n, entry)
                except OSError as exc:
                    entry["error"] = f"cannot write cache: {exc}"
                out[n] = {k: entry[k] for k in ("fetched", "tried", "error")}
    return out


def load(
    cache: Cache,
    lat: float | None = None,
    lon: float | None = None,
    observatory: str | None = None,
) -> dict[str, tuple[object, float | None]]:
    """{name: (parsed body, fetched time)} for every source with a cached body
    (local sources only for this place)."""
    out = {}
    plan = targets(lat, lon, _now(), observatory)
    for n, (_, kind, _, key) in plan.items():
        e = cache.read(n)
        if not e or e.get("body") is None:
            continue
        if key is not None and e.get("key") != key:
            continue
        try:
            body = json.loads(e["body"]) if kind == "json" else e["body"]
        except ValueError:
            continue
        out[n] = (body, e.get("fetched"))
    return out


# ------------------------------------------------------------------ parsers


def _t(v) -> datetime:
    return ctx.parse_time(v)


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def parse_scales(data) -> dict:
    """noaa-scales.json: R/S/G now ("0") and the next three days ("1".."3")."""

    def scale(block, key="Scale"):
        v = (block or {}).get(key)
        return int(v) if v not in (None, "") and str(v).isdigit() else None

    out: dict = {"now": None, "days": []}
    if not isinstance(data, dict):
        return out
    cur = data.get("0") or {}
    if cur:
        out["now"] = {
            "time": f"{cur.get('DateStamp', '')}T{cur.get('TimeStamp', '')}Z",
            "R": scale(cur.get("R")),
            "S": scale(cur.get("S")),
            "G": scale(cur.get("G")),
        }
    for k in ("1", "2", "3"):
        d = data.get(k)
        if not d:
            continue
        r, s, g = d.get("R") or {}, d.get("S") or {}, d.get("G") or {}
        out["days"].append(
            {
                "date": d.get("DateStamp"),
                "r_minor_pct": _num(r.get("MinorProb")),
                "r_major_pct": _num(r.get("MajorProb")),
                "s_pct": _num(s.get("Prob")),
                "G": scale(g),
            }
        )
    return out


_ALERT_HEAD = re.compile(
    r"^(ALERT|WARNING|WATCH|SUMMARY|EXTENDED WARNING|CONTINUED ALERT|CANCEL \w+):\s*(.+)$", re.M
)


def parse_alerts(data, now: datetime, hours: float = 72, limit: int = 12) -> list[dict]:
    """SWPC alerts, warnings, watches and summaries of the last `hours`, newest first."""
    out = []
    for r in data if isinstance(data, list) else []:
        if not isinstance(r, dict) or not r.get("issue_datetime"):
            continue
        try:
            issued = _t(r["issue_datetime"])
        except (ValueError, TypeError):
            continue
        if (now - issued).total_seconds() > hours * 3600:
            continue
        msg = str(r.get("message") or "").replace("\r", "")
        m = _ALERT_HEAD.search(msg)
        kind = m.group(1).split()[0].lower() if m else "message"
        title = m.group(2).strip() if m else (msg.strip().splitlines() or [""])[0]
        scale = re.search(r"NOAA Scale:\s*([GSR]\d)", msg)
        out.append(
            {
                "id": r.get("product_id"),
                "issued": issued.isoformat(),
                "kind": "cancel" if kind == "cancel" else kind,
                "title": title[:160],
                "scale": scale.group(1) if scale else None,
                "text": msg.strip()[:1500],
            }
        )
    out.sort(key=lambda a: a["issued"], reverse=True)
    return out[:limit]


def parse_daily_solar(text: str) -> list[dict]:
    """daily-solar-indices.txt: one row per day (10.7 cm flux, SESC sunspot number, flares)."""
    rows = []
    for ln in str(text).splitlines():
        p = ln.split()
        if len(p) < 7 or not (p[0].isdigit() and len(p[0]) == 4):
            continue
        try:
            day = datetime(int(p[0]), int(p[1]), int(p[2]), tzinfo=UTC).date().isoformat()
        except ValueError:
            continue
        row = {"date": day, "sfi": _num(p[3]), "ssn": _num(p[4]), "area": _num(p[5])}
        row["new_regions"] = _num(p[6])
        # The last seven columns are the flare counts: C M X (X-ray), S 1 2 3 (optical).
        tail = p[-7:]
        if len(p) >= 14 and all(x.lstrip("-").isdigit() for x in tail[:3]):
            row["flares"] = {"C": int(tail[0]), "M": int(tail[1]), "X": int(tail[2])}
        rows.append(row)
    return rows


def parse_daily_geomag(text: str) -> list[dict]:
    """daily-geomagnetic-indices.txt: Fredericksburg and planetary A per day (-1 = not yet)."""
    rows = []
    for ln in str(text).splitlines():
        if not re.match(r"^\d{4} \d\d \d\d", ln):
            continue
        # K digits run together when one is -1 ("2 2-1-1"), so split them apart.
        p = re.findall(r"-?\d+(?:\.\d+)?", ln[10:])
        if len(p) < 27:
            continue
        nums = [float(x) for x in p]
        a_fred, a_plan = nums[0], nums[18]
        kp = [v for v in nums[19:27] if v >= 0]
        rows.append(
            {
                "date": f"{ln[0:4]}-{ln[5:7]}-{ln[8:10]}",
                "a_fredericksburg": a_fred if a_fred >= 0 else None,
                "a_planetary": a_plan if a_plan >= 0 else None,
                "kp_max": max(kp) if kp else None,
            }
        )
    return rows


def parse_forecast(text: str) -> dict:
    """3-day-forecast.txt: issue time, Kp per 3 h per day, S1 and R odds, the rationale."""
    text = str(text).replace("\r", "")
    out: dict = {"issued": None, "days": [], "kp": [], "kp_max": [], "s1_pct": [], "r12_pct": []}
    out["r3_pct"] = []
    m = re.search(r":Issued:\s*(\d{4}) (\w{3}) (\d{1,2}) (\d{2})(\d{2}) UTC", text)
    if m:
        with contextlib.suppress(ValueError):
            out["issued"] = (
                datetime.strptime(" ".join(m.groups()), "%Y %b %d %H %M")
                .replace(tzinfo=UTC)
                .isoformat()
            )
    head = re.search(r"NOAA Kp index breakdown[^\n]*\n\s*\n?\s*((?:\w{3} \d{1,2}\s*){3})", text)
    if head:
        out["days"] = re.findall(r"\w{3} \d{1,2}", head.group(1))
    for slot, vals in re.findall(r"^(\d\d-\d\dUT)\s+(.+)$", text, re.M):
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?(?=\s|\(|$)", vals)]
        out["kp"].append({"slot": slot, "values": nums[:3]})
    if out["kp"]:
        cols = max(len(r["values"]) for r in out["kp"])
        out["kp_max"] = [
            max((r["values"][i] for r in out["kp"] if i < len(r["values"])), default=None)
            for i in range(cols)
        ]

    def pct_row(label: str) -> list[float]:
        mm = re.search(rf"^{re.escape(label)}\s+(.+)$", text, re.M)
        return [float(x) for x in re.findall(r"(\d+)%", mm.group(1))] if mm else []

    out["s1_pct"] = pct_row("S1 or greater")
    out["r12_pct"] = pct_row("R1-R2")
    out["r3_pct"] = pct_row("R3 or greater")
    out["rationale"] = [
        " ".join(r.split()) for r in re.findall(r"Rationale:(.+?)(?:\n\s*\n|$)", text, re.S)
    ]
    return out


def proton_level(pfu: float | None) -> int:
    """NOAA S scale from the >=10 MeV integral proton flux (pfu)."""
    if pfu is None:
        return 0
    return sum(pfu >= t for t in (10, 1e2, 1e3, 1e4, 1e5))


def parse_protons(data) -> dict:
    """Latest and peak >=10 MeV proton flux from integral-protons-*.json."""
    pts = []
    for r in data if isinstance(data, list) else []:
        if isinstance(r, dict) and r.get("energy") == ">=10 MeV":
            f = _num(r.get("flux"))
            if f is not None and r.get("time_tag"):
                pts.append((_t(r["time_tag"]), f))
    pts.sort()
    if not pts:
        return {}
    peak = max(pts, key=lambda p: p[1])
    return {
        "time": pts[-1][0].isoformat(),
        "pfu": pts[-1][1],
        "S": proton_level(pts[-1][1]),
        "peak_pfu": peak[1],
        "peak_time": peak[0].isoformat(),
    }


def parse_xray_now(data) -> dict:
    """Latest and peak long-channel (0.1-0.8 nm) X-ray flux and their flare classes."""
    pts = []
    for r in data if isinstance(data, list) else []:
        if isinstance(r, dict) and r.get("energy") == "0.1-0.8nm":
            f = _num(r.get("flux"))
            if f is not None and f > 0 and r.get("time_tag"):
                pts.append((_t(r["time_tag"]), f))
    pts.sort()
    if not pts:
        return {}
    peak = max(pts, key=lambda p: p[1])
    # One point per 10 minutes is plenty for a sparkline.
    spark: dict[str, float] = {}
    for t, f in pts:
        k = t.replace(minute=t.minute - t.minute % 10, second=0, microsecond=0).isoformat()
        spark[k] = max(spark.get(k, 0.0), f)
    return {
        "time": pts[-1][0].isoformat(),
        "flux": pts[-1][1],
        "class": ctx.flare_class(pts[-1][1]),
        "peak_flux": peak[1],
        "peak_class": ctx.flare_class(peak[1]),
        "peak_time": peak[0].isoformat(),
        "series": [[k, v] for k, v in sorted(spark.items())],
    }


def _class_flux(cls: str | None) -> float:
    if not cls:
        return 0.0
    base = {"A": 1e-8, "B": 1e-7, "C": 1e-6, "M": 1e-5, "X": 1e-4}.get(cls[:1].upper())
    try:
        return base * float(cls[1:] or 1) if base else 0.0
    except ValueError:
        return base or 0.0


def parse_flares(data, now: datetime, min_class: str = "C1.0") -> dict:
    """GOES flare list: C-class and bigger of the last 7 days, biggest of 24 h / 7 days."""
    lo = _class_flux(min_class)
    events = []
    for r in data if isinstance(data, list) else []:
        if not isinstance(r, dict) or not r.get("max_class"):
            continue
        flux = _num(r.get("max_xrlong")) or _class_flux(r["max_class"])
        if flux < lo:
            continue
        try:
            peak = _t(r.get("max_time") or r.get("begin_time"))
        except (ValueError, TypeError):
            continue
        events.append(
            {
                "class": r["max_class"],
                "flux": flux,
                "begin": r.get("begin_time"),
                "peak": peak.isoformat(),
                "end": r.get("end_time"),
                "ongoing": not r.get("end_time"),
                "age_h": round((now - peak).total_seconds() / 3600, 1),
            }
        )
    events.sort(key=lambda e: e["peak"], reverse=True)
    day = [e for e in events if e["age_h"] <= 24]
    return {
        "events": events[:20],
        "count_24h": len(day),
        "biggest_24h": max(day, key=lambda e: e["flux"])["class"] if day else None,
        "biggest_7d": max(events, key=lambda e: e["flux"])["class"] if events else None,
    }


# ------------------------------------------------------------------ sun and aurora


def sun_elevation(lat: float, lon: float, when: datetime) -> float:
    from .propagation import hf

    cz = max(-1.0, min(1.0, hf.solar_cos_zenith(lat, lon, when)))
    return 90.0 - math.degrees(math.acos(cz))


def _crossings(lat, lon, start, end, level, step_s=120) -> list[tuple[datetime, str]]:
    """Times the Sun crosses `level` degrees, rising ("up") or setting ("down")."""
    out = []
    t, prev = start, sun_elevation(lat, lon, start) - level
    dt = timedelta(seconds=step_s)
    while t < end:
        nxt = t + dt
        cur = sun_elevation(lat, lon, nxt) - level
        if (prev < 0) != (cur < 0):
            a, b, fa = t, nxt, prev
            for _ in range(20):
                m = a + (b - a) / 2
                fm = sun_elevation(lat, lon, m) - level
                if (fa < 0) == (fm < 0):
                    a, fa = m, fm
                else:
                    b = m
            out.append((a + (b - a) / 2, "up" if cur > prev else "down"))
        t, prev = nxt, cur
    return out


def sun_times(lat: float, lon: float, now: datetime, hours: float = 36) -> dict:
    """Sunrise/sunset (-0.833 deg), civil twilight (-6 deg) and grey-line windows.

    The grey line here is the band where the Sun is between 6 deg below and
    6 deg above the horizon: low-band DX along the terminator peaks in it.
    """
    start = now - timedelta(hours=12)
    end = now + timedelta(hours=hours)
    iso = lambda t: t.replace(microsecond=0).isoformat()  # noqa: E731
    rise_set = _crossings(lat, lon, start, end, -0.833)
    civil = _crossings(lat, lon, start, end, -6.0)
    high = _crossings(lat, lon, start, end, 6.0)
    events = sorted(
        [(t, "sunrise" if d == "up" else "sunset") for t, d in rise_set]
        + [(t, "dawn" if d == "up" else "dusk") for t, d in civil]
    )
    # Grey-line windows: from -6 deg to +6 deg rising, and +6 deg to -6 deg setting.
    grey = []
    for t, d in civil:
        if d == "up":
            nxt = next((x for x, dd in high if x > t and dd == "up"), None)
            if nxt:
                grey.append({"from": iso(t), "to": iso(nxt), "kind": "morning"})
        else:
            prv = [x for x, dd in high if x < t and dd == "down"]
            if prv:
                grey.append({"from": iso(prv[-1]), "to": iso(t), "kind": "evening"})
    grey = [g for g in grey if g["to"] >= iso(now)][:4]
    el = sun_elevation(lat, lon, now)
    noon = max(
        (now.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=10 * i)
         for i in range(0, 6 * 24)),
        key=lambda t: sun_elevation(lat, lon, t),
    )  # fmt: skip
    next_ev = [{"time": iso(t), "event": e} for t, e in events if t >= now][:6]
    today = [{"time": iso(t), "event": e} for t, e in events if t.date() == now.date()]
    rise = [t for t, e in events if e == "sunrise" and t.date() == now.date()]
    sett = [t for t, e in events if e == "sunset" and t.date() == now.date()]
    return {
        "elevation": round(el, 1),
        "state": "day" if el > 6 else "night" if el < -6 else "grey line",
        "next": next_ev,
        "today": today,
        "day_length_h": round((sett[0] - rise[0]).total_seconds() / 3600, 2)
        if rise and sett and sett[0] > rise[0]
        else None,
        "solar_noon": iso(noon),
        "noon_elevation": round(sun_elevation(lat, lon, noon), 1),
        "grey_line": grey,
        "subsolar": subsolar_point(now),
    }


def subsolar_point(when: datetime) -> dict:
    """Where the Sun is overhead (for drawing the day/night terminator)."""
    from .propagation import hf

    # Declination: latitude with cos-zenith 1 at the subsolar longitude. Find
    # the longitude of local solar noon, then the latitude by a short search.
    best_lon = max(range(-180, 180), key=lambda lo: hf.solar_cos_zenith(0.0, lo, when))
    lon = max(
        (best_lon + d / 10 for d in range(-10, 11)),
        key=lambda lo: hf.solar_cos_zenith(0.0, lo, when),
    )
    lat = max((x / 10 for x in range(-240, 241)), key=lambda la: hf.solar_cos_zenith(la, lon, when))
    return {"lat": round(lat, 1), "lon": round((lon + 180) % 360 - 180, 1)}


def geomagnetic_latitude(lat: float, lon: float) -> float:
    plat, plon = map(math.radians, DIPOLE_POLE)
    la, lo = math.radians(lat), math.radians(lon)
    s = math.sin(la) * math.sin(plat) + math.cos(la) * math.cos(plat) * math.cos(lo - plon)
    return math.degrees(math.asin(max(-1.0, min(1.0, s))))


def aurora(lat: float, lon: float, kp_now: float | None, kp_max_3d: float | None) -> dict:
    """Rule of thumb for the Kp at which aurora reaches the site.

    Aurora shows low on the poleward horizon down to about 66 - 2 Kp degrees
    geomagnetic latitude (Kp 5 at 56 deg ... Kp 9 at 48 deg, the usual Kp map
    lines). VHF auroral scatter reaches about 6 deg further (~700 km), so it
    works a couple of Kp steps earlier than the eye. Approximate only.
    """
    mlat = abs(geomagnetic_latitude(lat, lon))
    visible = (66.0 - mlat) / 2
    radio = (66.0 - 6.0 - mlat) / 2

    def odds(kp):
        if kp is None:
            return "unknown"
        if kp >= visible + 1:
            return "likely, possibly high in the sky"
        if kp >= visible:
            return "possible low on the poleward horizon"
        if kp >= radio:
            return "radio aurora possible: try 6 m / 2 m auroral scatter (CW/SSB)"
        if kp >= radio - 1:
            return "unlikely (close to radio-aurora level)"
        return "unlikely"

    clamp = lambda v: round(max(0.0, v), 1)  # noqa: E731
    return {
        "geomagnetic_lat": round(mlat, 1),
        "kp_radio": clamp(radio),
        "kp_visible": clamp(visible),
        "beyond_scale": visible > 9,
        "now": odds(kp_now),
        "next_3_days": odds(kp_max_3d),
    }


# ------------------------------------------------------------------ the summary


def _kp_series(raw: dict) -> list[tuple[datetime, float, str]]:
    out = []
    for name, fc in (("kp", False), ("kp_forecast", True)):
        if name in raw:
            for r in ctx.parse_kp(raw[name][0], fc):
                out.append((_t(r["t"]), r["value"], r["kind"]))
    # Observed wins over forecast for the same slot.
    best: dict[datetime, tuple[float, str]] = {}
    for t, v, k in sorted(out, key=lambda x: x[2] != "kp"):
        best.setdefault(t, (v, k))
    return sorted((t, v, k) for t, (v, k) in best.items())


def kp_level(kp: float | None) -> str:
    if kp is None:
        return "unknown"
    if kp >= 5:
        return f"storm G{min(5, int(kp) - 4)}"
    return "active" if kp >= 4 else "unsettled" if kp >= 3 else "quiet"


def summary(
    raw: dict,
    lat: float,
    lon: float,
    now: datetime,
    status: dict | None = None,
    observatory: str | None = None,
    country: str | None = None,
) -> dict:
    """Everything the panel shows, from parsed cached bodies `raw` (see load()).

    country: whose bands the outlook covers (windows.country_bands)."""
    from .propagation import hf, windows

    status = status or {}
    fetched = {n: f for n, (_, f) in raw.items()}
    out: dict = {"time": now.isoformat(), "lat": lat, "lon": lon, "sources": {}}
    for n, (url, _, every, _) in targets(lat, lon, now.timestamp(), observatory).items():
        st = status.get(n) or {}
        out["sources"][n] = {
            "url": url,
            "fetched": st.get("fetched", fetched.get(n)),
            "error": st.get("error"),
            "refresh_s": every,
        }

    # Indices.
    solar = parse_daily_solar(raw["solar"][0]) if "solar" in raw else []
    geomag = parse_daily_geomag(raw["geomag"][0]) if "geomag" in raw else []
    f107 = ctx.parse_f107(raw["f107"][0]) if "f107" in raw else []
    kp = _kp_series(raw)
    observed = [(t, v) for t, v, k in kp if k == "kp" and t <= now]
    ahead = [(t, v) for t, v, k in kp if t > now - timedelta(hours=3)]
    sfi = f107[-1]["value"] if f107 else (solar[-1]["sfi"] if solar else None)
    a_days = [g for g in geomag if g["a_planetary"] is not None]
    kp_rows = ctx._rows(raw["kp"][0]) if "kp" in raw else []
    a_running = _num(kp_rows[-1].get("a_running")) if kp_rows else None
    xray = parse_xray_now(raw["xray"][0]) if "xray" in raw else {}
    protons = parse_protons(raw["protons"][0]) if "protons" in raw else {}
    scales = parse_scales(raw["scales"][0]) if "scales" in raw else {"now": None, "days": []}
    kp_now = observed[-1][1] if observed else None
    out["indices"] = {
        "sfi": sfi,
        "sfi_time": f107[-1]["t"] if f107 else (solar[-1]["date"] if solar else None),
        "ssn": solar[-1]["ssn"] if solar else None,
        "ssn_date": solar[-1]["date"] if solar else None,
        "kp": kp_now,
        "kp_time": observed[-1][0].isoformat() if observed else None,
        "kp_level": kp_level(kp_now),
        "kp_max_24h": max((v for t, v in observed if now - t <= timedelta(hours=24)), default=None),
        "a_index": a_days[-1]["a_planetary"] if a_days else None,
        "a_date": a_days[-1]["date"] if a_days else None,
        "a_running": a_running,
        "xray": xray,
        "protons": protons,
        "scales": scales,
    }
    out["history"] = {
        "solar": solar[-30:],
        "geomag": geomag[-30:],
        "kp": [[t.isoformat(), v, k] for t, v, k in kp if now - t <= timedelta(days=3)],
    }

    # Alerts and flares.
    out["alerts"] = parse_alerts(raw["alerts"][0], now) if "alerts" in raw else []
    out["flares"] = parse_flares(raw["flares"][0], now) if "flares" in raw else {}
    out["forecast"] = parse_forecast(raw["forecast"][0]) if "forecast" in raw else {}

    # Ionosonde nearby (measured foF2 beats the model).
    iono = []
    if "ionosonde" in raw:
        iono = ctx.parse_kc2g(raw["ionosonde"][0], lat, lon, max_km=1500)
    fresh = [
        r
        for r in iono
        if r.get("t") and now - _t(r["t"]) <= timedelta(hours=2) and r.get("distance_km", 0) <= 1000
    ]
    out["ionosonde"] = iono[:3]
    measured = fresh[0]["fof2"] if fresh else None

    # HF/VHF outlook for the next 24 h, as the TX-window planner sees it.
    cond = windows.Conditions(
        f107=sfi or 120.0,
        kp=[(t, v) for t, v, _ in kp],
        xray=[(_t(t), f) for t, f in xray.get("series", [])],
        fof2=measured,
    )
    here = windows.country_bands(country)
    plan = windows.plan(lat, lon, now, 24, cond, here.bands)
    bands = list(dict.fromkeys(w.band for w in plan))
    hours = sorted({w.time for w in plan})
    grid = {b: [None] * len(hours) for b in bands}
    reasons = {}
    for w in plan:
        grid[w.band][hours.index(w.time)] = w.score
        if w.time == hours[0]:
            reasons[w.band] = {"modes": w.modes, "why": w.reasons}
    by_name = {b.name: b for b in here.bands}
    kp_cur = kp_now if kp_now is not None else 2.0
    xr_cur = xray.get("flux") or 1e-7
    muf = []
    for d in (500, 1500, 3000):
        io = hf.path_ionosphere(lat, lon, d, now, sfi or 120.0, kp_cur, xr_cur, measured)
        muf.append(
            {
                "km": d,
                "muf_mhz": round(io.muf_mhz, 1),
                "luf_mhz": round(io.luf_mhz, 1),
                "hops": io.hops,
            }
        )
    out["bands"] = {
        "hours": [h.isoformat() for h in hours],
        "rows": [
            {"band": b, "kind": by_name[b].kind, "scores": grid[b], "edges": _edges(by_name[b])}
            for b in bands
        ],
        **here.as_dict(),
        "now": reasons,
        "muf": muf,
        "fof2_mhz": round(measured, 2)
        if measured
        else round(hf.fof2(lat, lon, now, hf.ssn_from_flux(sfi or 120.0), kp_cur), 2),
        "fof2_source": "ionosonde" if measured else "model",
        "best": windows.best(plan, 0.6)[:8],
        "sun": [round(sun_elevation(lat, lon, h), 1) for h in hours],
    }
    out["sun"] = sun_times(lat, lon, now)
    kp_max_3d = max((v for t, v in ahead), default=None)
    if out["forecast"].get("kp_max"):
        kp_max_3d = max([kp_max_3d or 0.0, *out["forecast"]["kp_max"]])
    out["aurora"] = aurora(lat, lon, kp_now, kp_max_3d)
    out["weather"] = localwx.summary(raw["weather"][0], now) if "weather" in raw else {}
    alt = (out["weather"] or {}).get("elevation_m") or 0.0
    out["geomag"] = geomag_summary(raw, lat, lon, now, observatory, alt)
    out["warnings"] = _warnings(out, now)
    return out


def _edges(band) -> str:
    """Such as "7-7.2 MHz", or every piece of a band that a country opens in pieces."""
    return ", ".join(f"{lo:.7g}-{hi:.7g}" for lo, hi in band.edges_mhz) + " MHz"


def geomag_summary(
    raw: dict, lat: float, lon: float, now: datetime, observatory: str | None, alt_m: float = 0.0
) -> dict:
    """The magnetic field here: model, nearest observatory, Hp30, Dst, solar wind."""
    out: dict = {"field": geomag.field(lat, lon, alt_m, now)}
    try:
        obs = geomag.nearest_observatory(lat, lon, observatory)
    except ValueError as exc:
        obs = {"error": str(exc)}
    if "magobs" in raw and "code" in obs:
        try:
            out["observatory"] = geomag.observatory_summary(
                geomag.parse_iaga2002(str(raw["magobs"][0])), obs, now
            )
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            out["observatory"] = {**obs, "error": f"cannot read the observatory data: {exc}"}
    else:
        out["observatory"] = {**obs, "error": obs.get("error") or "no data yet"}
    out["hp30"] = geomag.parse_hp30(raw["hp30"][0], now) if "hp30" in raw else {}
    out["dst"] = geomag.parse_dst(raw["dst"][0], now) if "dst" in raw else {}
    out["solar_wind"] = geomag.parse_solar_wind(
        raw["sw_mag"][0] if "sw_mag" in raw else None,
        raw["sw_wind"][0] if "sw_wind" in raw else None,
        now,
    )
    return out


def _warnings(s: dict, now: datetime) -> list[dict]:
    """The short list the panel shows in a banner: what affects operating now."""
    w = []
    ind = s["indices"]
    sc = (ind.get("scales") or {}).get("now") or {}
    if (sc.get("R") or 0) >= 1:
        w.append({"level": "warn" if sc["R"] < 3 else "fail",
                  "text": f"Radio blackout R{sc['R']}: HF fade-out on the sunlit side"})  # fmt: skip
    if (sc.get("S") or 0) >= 1:
        w.append({"level": "warn" if sc["S"] < 3 else "fail",
                  "text": f"Solar radiation storm S{sc['S']}: polar HF paths absorbed (PCA)"})  # fmt: skip
    if (sc.get("G") or 0) >= 1:
        w.append({"level": "warn" if sc["G"] < 3 else "fail",
                  "text": f"Geomagnetic storm G{sc['G']}: noisy, fading HF; aurora possible"})  # fmt: skip
    xr = ind.get("xray") or {}
    if (xr.get("flux") or 0) >= 1e-5:
        w.append({"level": "warn" if xr["flux"] < 1e-4 else "fail",
                  "text": f"X-ray flux at {xr['class']} now: expect HF absorption on the day side"})  # fmt: skip
    pr = ind.get("protons") or {}
    if pr.get("S", 0) >= 1 and not (sc.get("S") or 0):
        w.append({"level": "warn", "text": f">=10 MeV protons at {pr['pfu']:.0f} pfu (S{pr['S']})"})
    kp = ind.get("kp")
    if kp is not None and kp >= 5 and not (sc.get("G") or 0):
        w.append({"level": "warn", "text": f"Kp {kp:.1f}: geomagnetic storm level"})
    fl = s.get("flares") or {}
    big = [e for e in fl.get("events", []) if e["age_h"] <= 6 and e["flux"] >= 1e-5]
    if big:
        w.append({"level": "info",
                  "text": f"{big[0]['class']} flare {big[0]['age_h']:.0f} h ago; watch for CME / proton news"})  # fmt: skip
    gm = s.get("geomag") or {}
    sw = gm.get("solar_wind") or {}
    bz = sw.get("bz_mean_1h")
    if bz is not None and bz <= -10:
        w.append({"level": "warn",
                  "text": f"Solar wind Bz {bz:.0f} nT (south) at {sw.get('speed') or 0:.0f} km/s: "
                          "geomagnetic storm building"})  # fmt: skip
    dst = (gm.get("dst") or {}).get("dst")
    if dst is not None and dst <= -50:
        w.append(
            {
                "level": "warn" if dst > -100 else "fail",
                "text": f"Dst {dst:.0f} nT: ring current storm",
            }
        )
    ob = gm.get("observatory") or {}
    if (ob.get("k_now") or 0) >= 5 and not ob.get("error"):
        w.append({"level": "warn",
                  "text": f"Local K about {ob['k_now']} at {ob['name']}: disturbed field here"})  # fmt: skip
    for a in s.get("alerts", []):
        if a["kind"] in ("warning", "watch") and a["scale"]:
            age = (now - _t(a["issued"])).total_seconds() / 3600
            if age <= 24:
                w.append({"level": "info", "text": f"SWPC {a['kind']}: {a['title']}"})
    return w[:8]


def fixture_getter(folder: Path | str) -> Callable[[str], str]:
    """A getter that answers each source's URL from <folder>/<name>.json or .txt (tests, demos)."""
    folder = Path(folder)
    by_url = {}
    for n, (url, kind, _) in SOURCES.items():
        by_url[url] = folder / f"{n}.{'json' if kind == 'json' else 'txt'}"
    by_prefix = {
        prefix: folder / f"{n}.{'json' if kind == 'json' else 'txt'}"
        for n, (_, kind, _, prefix) in LOCAL_SOURCES.items()
    }

    def get(url: str) -> str:
        path = by_url.get(url)
        if path is None:
            path = next((p for pre, p in by_prefix.items() if url.startswith(pre)), None)
        if path is None or not path.is_file():
            raise FileNotFoundError(f"no saved response for {url}")
        return path.read_text()

    return get


def build(
    lat: float,
    lon: float,
    cache_dir: Path | str | None = None,
    offline: bool = False,
    force: bool = False,
    get: Callable[[str], str] | None = None,
    now: datetime | None = None,
    observatory: str | None = None,
    country: str | None = None,
) -> dict:
    cache = Cache(cache_dir)
    now = now or datetime.now(UTC)
    status = {}
    if not offline:
        status = refresh(
            cache, get=get, force=force, now=now.timestamp(), lat=lat, lon=lon,
            observatory=observatory,
        )  # fmt: skip
    else:
        for n, (_, _, _, key) in targets(lat, lon, now.timestamp(), observatory).items():
            e = cache.read(n) or {}
            if key is not None and e.get("key") != key:
                e = {}
            status[n] = {"fetched": e.get("fetched"), "error": e.get("error")}
    out = summary(load(cache, lat, lon, observatory), lat, lon, now, status, observatory, country)
    out["offline"] = offline
    out["cache"] = str(cache.folder)
    return out


def tidy(obj, digits: int = 4):
    """JSON-friendly copy with floats cut to `digits` significant figures.

    Significant figures, not decimals: X-ray and proton fluxes are 1e-7 W/m^2
    and 0.2 pfu, which fixed decimals would turn into 0.
    """
    if isinstance(obj, dict):
        return {k: tidy(v, digits) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [tidy(v, digits) for v in obj]
    if isinstance(obj, float):
        if not math.isfinite(obj):
            return None
        if abs(obj) >= 10**digits:  # times and big counts keep every digit
            return round(obj, 3)
        return float(f"{obj:.{digits}g}")
    return obj


# ------------------------------------------------------------------ text output


def text_report(s: dict) -> str:
    i = s["indices"]
    xr, pr = i.get("xray") or {}, i.get("protons") or {}
    sc = (i.get("scales") or {}).get("now") or {}

    def f(v, fmt="{:.0f}"):
        return "—" if v is None else fmt.format(v)

    lines = [
        f"Space weather at {s['time'][:16]}Z for {s['lat']:.2f}, {s['lon']:.2f}",
        f"  SFI {f(i['sfi'])}  SSN {f(i['ssn'])}  Kp {f(i['kp'], '{:.1f}')} ({i['kp_level']})"
        f"  A {f(i['a_index'])}  X-ray {xr.get('class', '—')}  protons {f(pr.get('pfu'), '{:.2g}')} pfu",
        f"  NOAA scales now: R{f(sc.get('R'))} S{f(sc.get('S'))} G{f(sc.get('G'))}",
    ]
    for w in s.get("warnings", []):
        lines.append(f"  ! {w['text']}")
    b = s["bands"]
    lines.append(
        "  MUF "
        + ", ".join(f"{m['km']} km {m['muf_mhz']} MHz" for m in b["muf"])
        + f"; foF2 {b['fof2_mhz']} MHz ({b['fof2_source']})"
    )
    now_row = "  Bands now: " + ", ".join(
        f"{r['band']} {r['scores'][0]:.1f}"
        for r in b["rows"]
        if r["scores"] and r["scores"][0] is not None
    )
    lines.append(now_row)
    if b.get("country"):
        lines.append(f"  Bands as in {b['rules']}, {b['classes']}")
        lines += [f"  ~ {note}" for note in b["notes"]]
    sun = s["sun"]
    lines.append(
        f"  Sun {sun['elevation']}° ({sun['state']}); next: "
        + ", ".join(f"{e['event']} {e['time'][11:16]}Z" for e in sun["next"][:4])
    )
    a = s["aurora"]
    lines.append(
        f"  Aurora: geomagnetic latitude {a['geomagnetic_lat']}°, radio aurora from Kp {a['kp_radio']},"
        f" visible from Kp {a['kp_visible']};"
        f" now {a['now']}"
    )
    fc = s.get("forecast") or {}
    if fc.get("kp_max"):
        lines.append(
            "  3-day Kp max: "
            + ", ".join(
                f"{d} {v:.2f}" for d, v in zip(fc.get("days", []), fc["kp_max"], strict=False)
            )
        )
    gm = s.get("geomag") or {}
    fld = gm.get("field") or {}
    if fld:
        lines.append(
            f"  Magnetic field ({fld['model']}): declination {fld['compass']}, inclination"
            f" {fld['inclination']:.1f}°, H {fld['h_nt']:.0f} nT, F {fld['f_nt']:.0f} nT"
        )
    ob = gm.get("observatory") or {}
    if ob.get("code"):
        if ob.get("error"):
            lines.append(
                f"  Observatory {ob['code']} ({ob['name']}, {ob['distance_km']} km): {ob['error']}"
            )
        else:
            lines.append(
                f"  Observatory {ob['code']} ({ob['name']}, {ob['distance_km']} km): local K ~{ob['k_now']}"
                f" (24 h max {ob['k_max_24h']}), H {ob['h_dev_nt']:+.0f} nT from median,"
                f" {f(ob.get('rate_nt_min'), '{:.1f}')} nT/min max in the last hour, data {ob['age_min']} min old"
            )
    sw = gm.get("solar_wind") or {}
    hp, dst = gm.get("hp30") or {}, gm.get("dst") or {}
    if sw or hp or dst:
        lines.append(
            f"  Hp30 {f(hp.get('hp30'), '{:.2f}')}  Dst {f(dst.get('dst'))} nT"
            f"  solar wind Bz {f(sw.get('bz'), '{:.1f}')} nT, Bt {f(sw.get('bt'), '{:.1f}')} nT,"
            f" {f(sw.get('speed'))} km/s, {f(sw.get('density'), '{:.1f}')} p/cm³"
            + (f": {sw['outlook']}" if sw.get("outlook") else "")
        )
    wx = s.get("weather") or {}
    if wx.get("now"):
        n = wx["now"]
        lines.append(
            f"  Weather: {n['text']}, {f(n['temp_c'], '{:.1f}')} °C (dew {f(n['dew_c'], '{:.1f}')}),"
            f" {f(n['rh_pct'])} %, {f(n['pressure_hpa'], '{:.1f}')} hPa {n['tendency']},"
            f" wind {n['wind_from']} {f(n['wind_kmh'])} km/h gusts {f(n['gust_kmh'])}"
        )
        for h in wx.get("hints", []):
            lines.append(f"  ~ {h['text']}")
    stale = [n for n, v in s["sources"].items() if v.get("error")]
    if stale:
        lines.append("  Not updated (using the cached copy): " + ", ".join(stale))
    return "\n".join(lines)


def add_parser(sub) -> None:
    from . import site

    p = sub.add_parser(
        "spacewx",
        help="space weather, band outlook, sun times and aurora odds for hams",
        description=__doc__,
        formatter_class=__import__("argparse").RawDescriptionHelpFormatter,
    )
    site.add_arguments(p)
    p.add_argument("--cache", help=f"cache folder (default {DEFAULT_CACHE} or $SDRDSP_SPACEWX)")
    p.add_argument("--offline", action="store_true", help="use the cache only, fetch nothing")
    p.add_argument("--force", action="store_true", help="fetch every source now")
    p.add_argument("--json", action="store_true", help="print the whole summary as JSON")
    p.add_argument("--from-dir", help="answer from saved responses in this folder (no network)")
    p.add_argument(
        "--observatory",
        help="INTERMAGNET observatory code for the local magnetometer (default: nearest,"
        " or $SDRDSP_MAGOBS)",
    )
    p.add_argument("--country", metavar="CODE", help=site.COUNTRY_HELP)
    p.set_defaults(fn=run_cli)


def default_cache(explicit: str | None = None) -> Path:
    import os

    return Path(explicit or os.environ.get("SDRDSP_SPACEWX") or DEFAULT_CACHE)


def default_observatory(explicit: str | None = None) -> str | None:
    import os

    return explicit or os.environ.get("SDRDSP_MAGOBS") or None


def run_cli(args) -> int:
    from . import site
    from .propagation import countrybands, windows

    lat, lon = site.resolve(args.lat, args.lon)
    get = fixture_getter(args.from_dir) if args.from_dir else None
    country = args.country or countrybands.planning(site.licence(), lat, lon)
    try:
        if args.country:
            countrybands.check(args.country)
        windows.country_bands(country)
    except ValueError as exc:
        print(f"--country: {exc}", file=sys.stderr)
        return 2
    s = build(
        lat, lon, default_cache(args.cache), args.offline, args.force, get,
        observatory=default_observatory(args.observatory), country=country,
    )  # fmt: skip
    if args.json:
        print(json.dumps(tidy(s), indent=2, ensure_ascii=False))
    else:
        print(text_report(s))
    return 0
