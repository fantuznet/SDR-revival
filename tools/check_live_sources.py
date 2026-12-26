"""Call every live data source once and check that its parser still understands it.

Run by .github/workflows/live-data.yml (weekly, on demand, and on pull
requests that touch the fetchers). Uses the project's made-up example point,
writes a Markdown summary to $GITHUB_STEP_SUMMARY when set, and exits 1 if
a response is unreadable or required data is missing. Temporary provider
outages are warnings.

    python3 tools/check_live_sources.py [--skip-dem] [--skip-overpass]
"""

from __future__ import annotations

import argparse
import collections
import errno
import http.client
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sdrbox" / "src"))

from sdrbox.processio import bounded_run

from sdrbox import hamdownlinks
from sdrdsp import spacewx
from sdrdsp.context import sources
from sdrdsp.panel import STRIP
from sdrdsp.propagation import dem, loss, terrain, tropo, windows
from sdrdsp.rfmap import cli as rfcli
from sdrdsp.rfmap import hearham, places, registers
from sdrdsp.rfmap import model as rfmodel
from sdrdsp.rfmap import sources as rf

LAT, LON = 46.5, 7.0  # the project's made-up example point
MUST_HAVE = {"kp", "f107", "xray", "weather"}  # quakes and ionosondes may be quiet
# AGCOM's register of Italian transmitters answers people only, so its reader is
# checked on the city of Milan's extract of it (CC BY 4.0, dati.comune.milano.it).
MILAN = (
    "https://dati.comune.milano.it/dataset/7fae4996-02e1-4a80-8794-9ec22454041b/resource/"
    "b8a26f32-bb57-407d-8e5f-eb68f53ec586/download/impianti_agcom_160924.csv"
)

# Sites that turn some networks away. The register can then still come by hand.
MAY_REFUSE = {"register au-broadcast"}


def _temporary(code: int) -> bool:
    return code in (408, 429) or 500 <= code < 600


def _outage(name: str, exc: Exception) -> str | None:
    """Use only transport evidence. Local file errors and bad data must still fail."""
    if isinstance(exc, urllib.error.HTTPError):  # also a URLError and OSError
        exc.close()
        if exc.code == 403 and (name in spacewx.SOFT or name in MAY_REFUSE):
            return "HTTP 403, access restricted"
        return f"HTTP {exc.code}" if _temporary(exc.code) else None
    if isinstance(exc, TimeoutError):
        return "deadline exceeded"
    transport = (
        ConnectionError,
        urllib.error.URLError,
        socket.gaierror,
        ssl.SSLError,
        http.client.IncompleteRead,
    )
    network_errors = (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.ENETRESET)
    if isinstance(exc, transport) or (isinstance(exc, OSError) and exc.errno in network_errors):
        return "connection or transfer failed"
    return None


def _cause(exc: Exception) -> Exception:
    """The transport's own error where a fetcher wraps it as text for the dashboard."""
    transport = (urllib.error.URLError, http.client.IncompleteRead, ConnectionError, TimeoutError)
    wrapped = isinstance(exc, ValueError) and isinstance(exc.__context__, transport)
    return exc.__context__ if wrapped else exc


def _problem(rows, name, start, exc) -> int:
    # Neither exception messages nor remote response bodies belong in the job log.
    reason = _outage(name, exc)
    detail = f"WARN: unavailable ({reason})" if reason else f"FAILED: {type(exc).__name__}"
    if isinstance(exc, registers.OtherFormat):
        # The one exception: the names of a public table's columns, letters and digits only.
        detail += ". It holds " + re.sub("[^A-Za-z0-9,]+", " ", exc.holds)
    rows.append((name, 0, f"{time.monotonic() - start:.1f} s", detail))
    return int(reason is None)


def _quiet_feed(name: str) -> list[dict]:
    # The dashboard parsers tolerate missing fields. Check the outer shape
    # first so an error object cannot masquerade as a quiet day.
    if name == "ionosonde":
        stations = sources.get_json(sources.URL_KC2G)
        if not isinstance(stations, list):
            raise ValueError
        return sources.parse_kc2g(stations, LAT, LON)
    url, parse = {
        "usgs": (sources.url_usgs, sources.parse_usgs),
        "emsc": (sources.url_emsc, sources.parse_emsc),
    }[name]
    now = datetime.now(UTC)
    data = sources.get_json(url(LAT, LON, now - timedelta(days=7), now, 1500))
    if not isinstance(data, dict) or not isinstance(data.get("features"), list):
        raise ValueError
    return parse(data)


def _directory(source: str, name: str) -> list[dict]:
    # Keep the dashboard worker's time and pipe limits. Only its fixed failure
    # replies can identify an outage. A crash or output overflow still fails.
    feed = bounded_run(
        [sys.executable, "-m", "sdrdsp.panel", f"rfmap-{source}"],
        timeout=45,
        stdout_limit=8 << 20,
        stderr_limit=4096,
        cwd=str(Path(__file__).resolve().parent.parent),
    )
    if feed.timed_out:
        raise TimeoutError
    if feed.error:
        raise ValueError
    data = json.loads(feed.stdout)
    if feed.returncode == 1 and isinstance(data, dict) and set(data) == {"error"}:
        if data["error"] == hearham.DOWNLOAD_ERROR.replace("HearHam", name):
            raise ConnectionError
        match = re.fullmatch(name + r" returned HTTP ([0-9]{3})", str(data["error"]))
        if match and _temporary(int(match[1])):
            raise ConnectionError
    if feed.returncode or not isinstance(data, dict) or set(data) != {"sites"}:
        raise ValueError
    sites = data["sites"]
    if (
        not isinstance(sites, list)
        or len(sites) > hearham.MAX_ROWS
        or not all(isinstance(site, dict) for site in sites)
    ):
        raise ValueError
    return sites


def _italian_count() -> int:
    request = urllib.request.Request(MILAN, headers={"User-Agent": rf.USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as reply, tempfile.TemporaryDirectory() as d:
        return registers.import_file(Path(d), "agcom", reply.read(4 << 20))["added"]


def _spacewx(rows) -> int:
    # refresh() turns exceptions into strings. Tag outages at the HTTP boundary
    # before JSON validation, using the same target URLs as the refresh.
    start = time.monotonic()
    now = time.time()
    names = {url: name for name, (url, *_) in spacewx.targets(LAT, LON, now).items()}
    outages = {}

    def get(url):
        try:
            return spacewx._http_get(url)
        except Exception as exc:
            name = names[url]
            reason = _outage(name, exc)
            if reason:
                outages[name] = reason
            raise

    failed = 0
    with tempfile.TemporaryDirectory() as d:
        cache = spacewx.Cache(d)
        status = spacewx.refresh(cache, get=get, force=True, now=now, lat=LAT, lon=LON)
        raw = spacewx.load(cache, LAT, LON)
        for name, st in status.items():
            detail = "ok"
            if st["error"] is not None:
                if name in outages:
                    detail = f"WARN: unavailable ({outages[name]})"
                else:
                    detail = "FAILED: response or cache error"
                    failed += 1
            elif name == "ionosonde" and not isinstance(raw.get(name, (None,))[0], list):
                detail = "FAILED: expected a station list"
                failed += 1
            rows.append((f"spacewx {name}", int(detail == "ok"), "", detail))
        try:
            s = spacewx.summary(raw, LAT, LON, datetime.now(UTC), status)
        except Exception as exc:
            return failed + _problem(rows, "spacewx summary", start, exc)

    i, g, w = s["indices"], s["geomag"], s["weather"]
    ob, sw, wn = g["observatory"], g["solar_wind"], w.get("now") or {}
    # Skip only the checks that actually need an unavailable feed. SFI has
    # a fallback in the daily solar indices. Still validate it when present.
    checks = {
        "kp": i["kp"] is not None,
        "forecast": bool(s["forecast"].get("kp_max")),
        "weather": bool(wn),
        "sw_wind": sw.get("speed") is not None,
        "dst": bool(g["dst"]),
    }
    if i["sfi"] is not None or not {"f107", "solar"} <= outages.keys():
        checks["sfi"] = i["sfi"] is not None and 50 < i["sfi"] < 400
    invalid = [key for key, valid in checks.items() if not valid and key not in outages]
    detail = (
        f"SFI {i['sfi']}, SSN {i['ssn']}, Kp {i['kp']}, forecast Kp {s['forecast'].get('kp_max')}"
    )
    if invalid:
        detail += " FAILED: incomplete " + ", ".join(invalid)
    elif outages:
        detail += " (partial)"
    rows.append(("spacewx summary", 1, f"{time.monotonic() - start:.1f} s", detail))
    rows.append(("spacewx magnetic field", 1, "",
                 f"WMM D {g['field']['compass']}; {ob.get('code')} K~{ob.get('k_now')}"
                 f" age {ob.get('age_min')} min; Hp30 {g['hp30'].get('hp30')};"
                 f" Dst {g['dst'].get('dst')}; Bz {sw.get('bz')} speed {sw.get('speed')}"))  # fmt: skip
    rows.append(("spacewx weather", int(bool(wn)), "",
                 f"{wn.get('temp_c')} °C {wn.get('pressure_hpa')} hPa;"
                 f" hints {len(w.get('hints') or [])}; tropo {(w.get('tropo') or {}).get('best')}"))  # fmt: skip
    return failed + bool(invalid)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-dem", action="store_true")
    ap.add_argument("--skip-overpass", action="store_true")
    args = ap.parse_args()
    rows, failed = [], 0
    raw_weather = None
    recs: dict[str, list[dict]] = {}
    for src in sources.SOURCES:
        t = time.monotonic()
        try:
            if src == "weather":
                weather = sources.get_json(sources.url_weather(LAT, LON, 3))
                got = sources.parse_weather(weather)
                if got:
                    raw_weather = weather
            elif src in ("usgs", "emsc", "ionosonde"):
                got = _quiet_feed(src)
            else:
                got = sources.fetch(src, LAT, LON, days=7, radius_km=1500)
            recs[src] = got
            ok = bool(got) or src not in MUST_HAVE
            rows.append((src, len(got), f"{time.monotonic() - t:.1f} s", "ok" if ok else "EMPTY"))
            failed += not ok
        except Exception as exc:
            failed += _problem(rows, src, t, exc)
    if raw_weather:
        t = time.monotonic()
        try:
            tr = tropo.from_open_meteo(raw_weather)
            states = sorted({r["state"] for r in tr})
            rows.append(("tropo analysis", len(tr), "", ", ".join(states) or "EMPTY"))
            failed += not tr
            cond = windows.Conditions(
                f107=next((r["value"] for r in reversed(recs.get("f107", []))), 120.0),
                kp=sorted((windows._parse_time(r["t"]), r["value"]) for r in recs.get("kp", [])),
                tropo=tr,
            )
            best = windows.best(windows.plan(LAT, LON, datetime.now(UTC), 24, cond), 0.6)[:8]
            rows.append(
                (
                    "TX windows (next 24 h)",
                    len(best),
                    "",
                    "; ".join(f"{b['band']} {'+'.join(b['modes'])}" for b in best),
                )
            )
        except Exception as exc:
            failed += _problem(rows, "weather analysis", t, exc)
    failed += _spacewx(rows)

    # Use the same bounded worker and parser as the catalogue, before its
    # user-facing LookupError combines outages and invalid replies.
    t = time.monotonic()
    try:
        channels = hamdownlinks._parse(25544, hamdownlinks._fetch(25544))["downlinks"]
        rows.append(
            (
                "SatNOGS ISS",
                len(channels),
                f"{time.monotonic() - t:.1f} s",
                "ok" if channels else "EMPTY",
            )
        )
        failed += not channels
    except Exception as exc:
        failed += _problem(rows, "SatNOGS ISS", t, exc)

    # A renamed field would only lose shifts and tones, so count them too.
    for source, name in (("hearham", "HearHam"), ("oevsv", "ÖVSV")):
        t = time.monotonic()
        try:
            sites = _directory(source, name)
            beacons = sum(site.get("kind") == "beacon" for site in sites)
            shifts, tones, codes = (
                sum(key in site for site in sites) for key in ("input", "tone", "cc")
            )
            detail = (
                f"public outputs: {beacons} beacons, {shifts} with an input,"
                f" {tones} with a tone, {codes} with a colour code"
            )
            rows.append(
                (name, len(sites), f"{time.monotonic() - t:.1f} s", detail if sites else "EMPTY")
            )
            failed += not sites
        except Exception as exc:
            failed += _problem(rows, name, t, exc)

    # The place search behind the spot picker, with one question.
    t = time.monotonic()
    try:
        found = places.search("Bern")
        near = [p for p in found if abs(p["lat"] - 46.95) < 0.1 and abs(p["lon"] - 7.45) < 0.1]
        rows.append(("place search", len(found), f"{time.monotonic() - t:.1f} s",
                     near[0]["name"] if near else "BERN NOT FOUND"))  # fmt: skip
        failed += not near
    except Exception as exc:
        failed += _problem(rows, "place search", t, _cause(exc))

    t = time.monotonic()
    try:
        count = _italian_count()
        rows.append(("AGCOM extract of Milan", count, f"{time.monotonic() - t:.1f} s", "ok"))
    except Exception as exc:
        failed += _problem(rows, "AGCOM extract of Milan", t, exc)

    # Each register whole, as the dashboard gets it: does the format still hold,
    # and what does it weigh?
    with tempfile.TemporaryDirectory() as d:
        for ident in (n for n, r in registers.REGISTERS.items() if "url" in r):
            t = time.monotonic()
            try:
                got = registers.fetch(Path(d), ident)
                kept = (Path(d) / f"register_{ident}.json").stat().st_size
                took = f"{time.monotonic() - t:.1f} s"
                own = registers.emitters(Path(d))
                own = [e for e in own if e["source"] == ident]
                kinds = dict(collections.Counter(e["kind"] for e in own))
                levels = sorted(e["eirp_dbm"] for e in own)
                shown = "; ".join(
                    next(f"{e['name']} {e['info'][:40]}" for e in own if e["kind"] == k)
                    for k in kinds
                )
                rows.append((f"register {ident}", got["sites"], took,
                             f"{got['emitters']} transmitters {kinds}, {levels[0]:g} to {levels[-1]:g} dBm, "
                             f"{kept / 1e6:.1f} MB kept, e.g. {shown}"))  # fmt: skip
            except Exception as exc:
                failed += _problem(rows, f"register {ident}", t, _cause(exc))
        # How many of them the map of a town, Bern, has to work out, and whether
        # their terrain shadows still fit the map's budget.
        scene = rfcli.load_scene(Path(d), dict(south=46.8, north=47.1, west=7.2, east=7.6))
        bands = tuple(hz for _, hz in STRIP)
        for radius in (15_000, 25_000, 40_000):
            t = time.monotonic()
            m = rfmodel.build(scene, 46.95, 7.44, 145e6, radius, 61)
            took = f"{time.monotonic() - t:.1f} s"
            try:
                grids = [(61, (145e6,)), (21, bands)]
                paths = rfmodel.check_visibility(scene, 46.95, 7.44, radius, grids)
                shadows = f"terrain {paths / 1e6:.0f} M samples"
            except rfmodel.VisibilityLimit:
                shadows = "terrain is over the budget"
            near = rfmodel.relevant(scene, 46.95, 7.44, radius, 145e6)
            rows.append((f"RF map of Bern, {radius // 1000} km", len(near), took,
                         f"{len(scene.emitters)} loaded; {shadows}; "
                         f"total power up to {m.overload_dbm.max():.0f} dBm"))  # fmt: skip
    if not args.skip_overpass:
        for server in rf.OVERPASS_SERVERS:
            name = server.split("/")[2]
            os.environ["SDRDSP_OVERPASS"] = server
            t = time.monotonic()
            try:
                data = rf.fetch_overpass((LAT - 0.03, LON - 0.04, LAT + 0.03, LON + 0.04), tries=2)
                if rf.overpass_problem(data):
                    if isinstance(data, dict) and isinstance(data.get("elements"), list):
                        # Overpass returns partial elements and a resource error under HTTP 200.
                        raise TimeoutError
                    raise ValueError
                parsed = rf.parse_overpass(data)
                rows.append((name, len(data.get("elements", [])), f"{time.monotonic() - t:.1f} s",
                             ", ".join(f"{k} {len(v)}" for k, v in parsed.items())))  # fmt: skip
            except Exception as exc:
                failed += _problem(rows, name, t, exc)
        os.environ.pop("SDRDSP_OVERPASS")
    if not args.skip_dem:
        t = time.monotonic()
        try:
            with tempfile.TemporaryDirectory() as d:
                # Both points lie in this single land tile. Automatic fetching
                # treats network errors as absent sea tiles with zero height.
                model = dem.DEM(d, res=90)
                model.download(int(LAT), int(LON))
                h = model.height([LAT, LAT + 0.2], [LON, LON + 0.3])
                p = terrain.profile(model, (LAT, LON, 10), (LAT + 0.2, LON + 0.3, 10), 90)
                pl = loss.path_loss(p, 145e6)
            sane = bool(all(100 < x < 4900 for x in h))
            rows.append(("copernicus GLO-90", 1, f"{time.monotonic() - t:.1f} s",
                         f"heights {h[0]:.0f} m, {h[1]:.0f} m; 2 m path {pl.total_db:.0f} dB ({pl.mode})"
                         + ("" if sane else " IMPLAUSIBLE")))  # fmt: skip
            failed += not sane
        except Exception as exc:
            failed += _problem(rows, "copernicus GLO-90", t, exc)
    table = ["| Source | Records | Time | Result |", "| --- | --- | --- | --- |"]
    table += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
    text = "\n".join(table)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write("## Live data sources\n\n" + text + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
