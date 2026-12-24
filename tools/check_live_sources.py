"""Call every live data source once and check that its parser still understands it.

Run by .github/workflows/live-data.yml (weekly, on demand, and on pull
requests that touch the fetchers). Uses the project's made-up example point,
writes a Markdown summary to $GITHUB_STEP_SUMMARY when set, and exits 1 if
a source that should always return data returned nothing or failed.

    python3 tools/check_live_sources.py [--skip-dem] [--skip-overpass]
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import json
import os
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sdrbox" / "src"))

from sdrbox.hamdownlinks import Catalogue
from sdrbox.processio import bounded_run

from sdrdsp import spacewx
from sdrdsp.context import sources
from sdrdsp.panel import STRIP
from sdrdsp.propagation import dem, loss, terrain, tropo, windows
from sdrdsp.rfmap import cli as rfcli
from sdrdsp.rfmap import hearham, registers
from sdrdsp.rfmap import model as rfmodel
from sdrdsp.rfmap import sources as rf

LAT, LON = 46.5, 7.0  # the project's made-up example point
MUST_HAVE = {"kp", "f107", "xray", "weather"}  # quakes and ionosondes may be quiet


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
                raw_weather = sources.get_json(sources.url_weather(LAT, LON, 3))
                got = sources.parse_weather(raw_weather)
            else:
                got = sources.fetch(src, LAT, LON, days=7, radius_km=1500)
            recs[src] = got
            ok = bool(got) or src not in MUST_HAVE
            rows.append((src, len(got), f"{time.monotonic() - t:.1f} s", "ok" if ok else "EMPTY"))
            failed += not ok
        except Exception as exc:  # report every source, then fail
            rows.append((src, 0, f"{time.monotonic() - t:.1f} s", f"FAILED: {exc}"))
            failed += src in MUST_HAVE
    if raw_weather:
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
    # Ham info panel: every SWPC product sdrdsp spacewx reads, parsed into the summary.
    t = time.monotonic()
    with tempfile.TemporaryDirectory() as d:
        status = spacewx.refresh(spacewx.Cache(d), force=True, lat=LAT, lon=LON)
        try:
            s = spacewx.summary(
                spacewx.load(spacewx.Cache(d), LAT, LON), LAT, LON, datetime.now(UTC), status
            )
        except Exception as exc:
            s = None
            rows.append(("spacewx summary", 0, f"{time.monotonic() - t:.1f} s", f"FAILED: {exc}"))
            failed += 1
    for name, st in status.items():
        rows.append((f"spacewx {name}", int(st["error"] is None), "", st["error"] or "ok"))
        failed += bool(st["error"]) and name not in spacewx.SOFT
    if s is not None:
        i = s["indices"]
        sane = (
            i["sfi"] and 50 < i["sfi"] < 400 and i["kp"] is not None and s["forecast"].get("kp_max")
        )
        rows.append(("spacewx summary", 1, f"{time.monotonic() - t:.1f} s",
                     f"SFI {i['sfi']}, SSN {i['ssn']}, Kp {i['kp']}, X-ray {i['xray'].get('class')},"
                     f" forecast Kp {s['forecast'].get('kp_max')}" + ("" if sane else " INCOMPLETE")))  # fmt: skip
        failed += not sane
        g, w = s.get("geomag") or {}, s.get("weather") or {}
        ob, sw = g.get("observatory") or {}, g.get("solar_wind") or {}
        rows.append(("spacewx magnetic field", 1, "",
                     f"WMM D {g['field']['compass']}; {ob.get('code')} K~{ob.get('k_now')}"
                     f" age {ob.get('age_min')} min {ob.get('error') or ''}; Hp30 {(g.get('hp30') or {}).get('hp30')};"
                     f" Dst {(g.get('dst') or {}).get('dst')}; Bz {sw.get('bz')} speed {sw.get('speed')}"))  # fmt: skip
        wn = w.get("now") or {}
        rows.append(("spacewx weather", int(bool(wn)), "",
                     f"{wn.get('text')} {wn.get('temp_c')} °C {wn.get('pressure_hpa')} hPa {wn.get('tendency')};"
                     f" hints {len(w.get('hints') or [])}; tropo {(w.get('tropo') or {}).get('best')}"))  # fmt: skip
        failed += not wn or sw.get("speed") is None or g.get("dst") == {}
    # The ISS is a public catalogue example. A temporary outage should
    # not prevent other source checks. An empty filtered list merits review.
    t = time.monotonic()
    try:
        channels = Catalogue().lookup(25544)["downlinks"]
        rows.append(
            (
                "SatNOGS ISS",
                len(channels),
                f"{time.monotonic() - t:.1f} s",
                "ok" if channels else "EMPTY",
            )
        )
        failed += not channels
    except LookupError as exc:
        rows.append(("SatNOGS ISS", 0, f"{time.monotonic() - t:.1f} s", str(exc)))
    # Match the dashboard worker's limits. Do not publish the directory or
    # any station position in the log, just the accepted listing count.
    t = time.monotonic()
    feed = bounded_run(
        [sys.executable, "-m", "sdrdsp.panel", "rfmap-hearham"],
        timeout=45,
        stdout_limit=8 << 20,
        stderr_limit=4096,
        cwd=str(Path(__file__).resolve().parent.parent),
    )
    if feed.timed_out or feed.error or feed.returncode:
        # Only report fixed diagnostics. The worker may have seen untrusted text.
        detail = "worker or response validation failed"
        if feed.timed_out:
            detail = "45 s worker deadline exceeded"
        else:
            with contextlib.suppress(ValueError):
                if json.loads(feed.stdout) == {"error": hearham.DOWNLOAD_ERROR}:
                    detail = "connection or transfer failed"
        rows.append(("HearHam", 0, f"{time.monotonic() - t:.1f} s", detail))
        failed += 1
    else:
        count = len(json.loads(feed.stdout)["sites"])
        rows.append(("HearHam", count, f"{time.monotonic() - t:.1f} s", "public outputs"))
        failed += not count
    # Each register whole, as the dashboard gets it: does the format still hold,
    # and what does it weigh?
    with tempfile.TemporaryDirectory() as d:
        for ident in registers.REGISTERS:
            t = time.monotonic()
            try:
                got = registers.fetch(Path(d), ident)
                kept = (Path(d) / f"register_{ident}.json").stat().st_size
                kinds = collections.Counter(e["kind"] for e in registers.emitters(Path(d)))
                rows.append((f"register {ident}", got["sites"], f"{time.monotonic() - t:.1f} s",
                             f"{got['emitters']} transmitters, {kept / 1e6:.1f} MB kept; so far {dict(kinds)}"))  # fmt: skip
            except Exception as exc:
                rows.append(
                    (f"register {ident}", 0, f"{time.monotonic() - t:.1f} s", f"FAILED: {exc}")
                )
                failed += 1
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
                parsed = rf.parse_overpass(data)
                rows.append((name, len(data.get("elements", [])), f"{time.monotonic() - t:.1f} s",
                             ", ".join(f"{k} {len(v)}" for k, v in parsed.items())))  # fmt: skip
            except Exception as exc:
                # The public servers are often busy (502/504) even after
                # retries; report it without failing the run.
                rows.append((name, 0, f"{time.monotonic() - t:.1f} s", f"busy or down: {exc}"))
        os.environ.pop("SDRDSP_OVERPASS")
    if not args.skip_dem:
        t = time.monotonic()
        try:
            with tempfile.TemporaryDirectory() as d:
                model = dem.DEM(d, fetch=True, res=90)
                h = model.height([LAT, LAT + 0.2], [LON, LON + 0.3])
                p = terrain.profile(model, (LAT, LON, 10), (LAT + 0.2, LON + 0.3, 10), 90)
                pl = loss.path_loss(p, 145e6)
            sane = bool(all(100 < x < 4900 for x in h))
            rows.append(("copernicus GLO-90", 1, f"{time.monotonic() - t:.1f} s",
                         f"heights {h[0]:.0f} m, {h[1]:.0f} m; 2 m path {pl.total_db:.0f} dB ({pl.mode})"
                         + ("" if sane else " IMPLAUSIBLE")))  # fmt: skip
            failed += not sane
        except Exception as exc:
            rows.append(("copernicus GLO-90", 0, f"{time.monotonic() - t:.1f} s", f"FAILED: {exc}"))
            failed += 1
    table = ["| Source | Records | Time | Result |", "| --- | --- | --- | --- |"]
    table += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
    text = "\n".join(table)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write("## Live data sources\n\n" + text + "\n")
    if recs.get("kp"):
        print(json.dumps(recs["kp"][-1]))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
