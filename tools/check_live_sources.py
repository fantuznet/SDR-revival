"""Call every live data source once and check that its parser still understands it.

Run by .github/workflows/live-data.yml (weekly, on demand, and on pull
requests that touch the fetchers). Uses the project's made-up example point,
writes a Markdown summary to $GITHUB_STEP_SUMMARY when set, and exits 1 if

- a source answered with something its parser cannot read, or without the data
  it always has, or with "not found" (its address has moved), or
- no source at all could be reached, because then nothing was checked.

A provider that cannot be reached, is busy (HTTP 429) or broken (HTTP 5xx) says
nothing about the parsers here: it is listed as DOWN with a warning.

    python3 tools/check_live_sources.py [--skip-dem] [--skip-overpass]
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import http.client
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
from datetime import UTC, datetime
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
from sdrdsp.rfmap import hearham, registers
from sdrdsp.rfmap import model as rfmodel
from sdrdsp.rfmap import sources as rf

LAT, LON = 46.5, 7.0  # the project's made-up example point
MUST_HAVE = {"kp", "f107", "xray", "weather"}  # quakes and ionosondes may be quiet
BUSY_CODES = {408, 425, 429}


def outage(exc: BaseException | None) -> bool:
    """The provider could not be reached or could not answer; not a format change."""
    while exc is not None:
        if isinstance(exc, urllib.error.HTTPError):
            return exc.code >= 500 or exc.code in BUSY_CODES
        if isinstance(exc, (urllib.error.URLError, http.client.HTTPException, OSError, EOFError)):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def http_outage(text: str) -> bool:
    """The same for a fetcher that only passes on "... HTTP 503"."""
    code = re.search(r"\bHTTP (\d{3})$", text)
    return bool(code) and (int(code[1]) >= 500 or int(code[1]) in BUSY_CODES)


class Report:
    """One row per source, and what the run's result is."""

    def __init__(self) -> None:
        self.rows: list[tuple] = []
        self.failed: list[str] = []
        self.down: list[str] = []
        self.read = 0

    def add(self, name: str, records: int, took: str, result: str, ok: bool = True) -> None:
        self.rows.append((name, records, took, result))
        if ok:
            self.read += 1
        else:
            self.failed.append(name)

    def derived(self, name: str, records: int, took: str, result: str, ok: bool) -> None:
        """Worked out from other sources: shown, but not a source that was read."""
        self.rows.append((name, records, took, result))
        if not ok:
            self.failed.append(name)

    def error(self, name: str, took: str, detail: object, is_outage: bool) -> None:
        self.rows.append((name, 0, took, f"{'DOWN' if is_outage else 'FAILED'}: {detail}"))
        (self.down if is_outage else self.failed).append(name)

    def code(self) -> int:
        return 1 if self.failed or not self.read else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-dem", action="store_true")
    ap.add_argument("--skip-overpass", action="store_true")
    args = ap.parse_args()
    rep = Report()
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
            rep.add(src, len(got), f"{time.monotonic() - t:.1f} s", "ok" if ok else "EMPTY", ok)
        except Exception as exc:  # report every source, then fail
            rep.error(src, f"{time.monotonic() - t:.1f} s", exc, outage(exc))
    if raw_weather:
        tr = tropo.from_open_meteo(raw_weather)
        states = sorted({r["state"] for r in tr})
        rep.derived("tropo analysis", len(tr), "", ", ".join(states) or "EMPTY", bool(tr))
        cond = windows.Conditions(
            f107=next((r["value"] for r in reversed(recs.get("f107", []))), 120.0),
            kp=sorted((windows._parse_time(r["t"]), r["value"]) for r in recs.get("kp", [])),
            tropo=tr,
        )
        best = windows.best(windows.plan(LAT, LON, datetime.now(UTC), 24, cond), 0.6)[:8]
        listed = "; ".join(f"{b['band']} {'+'.join(b['modes'])}" for b in best)
        rep.derived("TX windows (next 24 h)", len(best), "", listed, True)
    # Ham info panel: every SWPC product sdrdsp spacewx reads, parsed into the summary.
    t = time.monotonic()
    outages: set[str] = set()

    def get(url: str) -> str:
        try:
            return spacewx._http_get(url)
        except Exception as exc:
            if outage(exc):
                outages.add(f"{type(exc).__name__}: {exc}"[:300])  # as refresh() words it
            raise

    with tempfile.TemporaryDirectory() as d:
        status = spacewx.refresh(spacewx.Cache(d), get=get, force=True, lat=LAT, lon=LON)
        try:
            s = spacewx.summary(
                spacewx.load(spacewx.Cache(d), LAT, LON), LAT, LON, datetime.now(UTC), status
            )
        except Exception as exc:
            s = None
            rep.error("spacewx summary", f"{time.monotonic() - t:.1f} s", exc, False)
    missing = False  # what an unreachable product leaves out of the summary is not a fault
    for name, st in status.items():
        error = st["error"]
        if error is None:
            rep.add(f"spacewx {name}", 1, "", "ok")
        elif name in spacewx.SOFT and error not in outages:
            rep.rows.append((f"spacewx {name}", 0, "", error))  # late, embargoed or quiet
        else:
            rep.error(f"spacewx {name}", "", error, error in outages)
            missing |= error in outages
    if s is not None:
        i = s["indices"]
        sane = (
            i["sfi"] and 50 < i["sfi"] < 400 and i["kp"] is not None and s["forecast"].get("kp_max")
        )
        rep.derived("spacewx summary", 1, f"{time.monotonic() - t:.1f} s",
                f"SFI {i['sfi']}, SSN {i['ssn']}, Kp {i['kp']}, X-ray {i['xray'].get('class')},"
                f" forecast Kp {s['forecast'].get('kp_max')}" + ("" if sane else " INCOMPLETE"),
                bool(sane) or missing)  # fmt: skip
        g, w = s.get("geomag") or {}, s.get("weather") or {}
        ob, sw = g.get("observatory") or {}, g.get("solar_wind") or {}
        rep.derived("spacewx magnetic field", 1, "",
                f"WMM D {g['field']['compass']}; {ob.get('code')} K~{ob.get('k_now')}"
                f" age {ob.get('age_min')} min {ob.get('error') or ''}; Hp30 {(g.get('hp30') or {}).get('hp30')};"
                f" Dst {(g.get('dst') or {}).get('dst')}; Bz {sw.get('bz')} speed {sw.get('speed')}",
                missing or (sw.get("speed") is not None and g.get("dst") != {}))  # fmt: skip
        wn = w.get("now") or {}
        rep.derived("spacewx weather", int(bool(wn)), "",
                f"{wn.get('text')} {wn.get('temp_c')} °C {wn.get('pressure_hpa')} hPa {wn.get('tendency')};"
                f" hints {len(w.get('hints') or [])}; tropo {(w.get('tropo') or {}).get('best')}",
                missing or bool(wn))  # fmt: skip
    # The ISS is a public catalogue example with several active downlinks.
    t = time.monotonic()
    try:
        raw = hamdownlinks._fetch(25544)
    except Exception:  # the worker reports no reason
        rep.error("SatNOGS ISS", f"{time.monotonic() - t:.1f} s", "no answer", True)
    else:
        try:
            channels = hamdownlinks._parse(25544, raw)["downlinks"]
            rep.add("SatNOGS ISS", len(channels), f"{time.monotonic() - t:.1f} s",
                    "ok" if channels else "EMPTY", bool(channels))  # fmt: skip
        except (ValueError, RecursionError):
            rep.error("SatNOGS ISS", f"{time.monotonic() - t:.1f} s", "invalid data", False)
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
        detail, is_outage = "worker or response validation failed", False
        if feed.timed_out:
            detail, is_outage = "45 s worker deadline exceeded", True
        else:
            with contextlib.suppress(ValueError, AttributeError):
                error = str(json.loads(feed.stdout).get("error"))
                if error == hearham.DOWNLOAD_ERROR:
                    detail, is_outage = "connection or transfer failed", True
                elif re.fullmatch(r"HearHam returned HTTP \d{3}", error):
                    detail, is_outage = error, http_outage(error)
        rep.error("HearHam", f"{time.monotonic() - t:.1f} s", detail, is_outage)
    else:
        count = len(json.loads(feed.stdout)["sites"])
        rep.add("HearHam", count, f"{time.monotonic() - t:.1f} s", "public outputs", bool(count))
    # Each register whole, as the dashboard gets it: does the format still hold,
    # and what does it weigh?
    with tempfile.TemporaryDirectory() as d:
        for ident in registers.REGISTERS:
            t = time.monotonic()
            try:
                got = registers.fetch(Path(d), ident)
                kept = (Path(d) / f"register_{ident}.json").stat().st_size
                kinds = collections.Counter(e["kind"] for e in registers.emitters(Path(d)))
                rep.add(f"register {ident}", got["sites"], f"{time.monotonic() - t:.1f} s",
                        f"{got['emitters']} transmitters, {kept / 1e6:.1f} MB kept; so far {dict(kinds)}")  # fmt: skip
            except Exception as exc:
                rep.error(f"register {ident}", f"{time.monotonic() - t:.1f} s", exc, outage(exc))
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
            rep.rows.append((f"RF map of Bern, {radius // 1000} km", len(near), took,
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
                rep.add(name, len(data.get("elements", [])), f"{time.monotonic() - t:.1f} s",
                        ", ".join(f"{k} {len(v)}" for k, v in parsed.items()))  # fmt: skip
            except Exception as exc:
                # The public servers are often busy (502/504) even after retries.
                rep.error(name, f"{time.monotonic() - t:.1f} s", exc, outage(exc))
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
            rep.add("copernicus GLO-90", 1, f"{time.monotonic() - t:.1f} s",
                    f"heights {h[0]:.0f} m, {h[1]:.0f} m; 2 m path {pl.total_db:.0f} dB ({pl.mode})"
                    + ("" if sane else " IMPLAUSIBLE"), sane)  # fmt: skip
        except Exception as exc:
            rep.error("copernicus GLO-90", f"{time.monotonic() - t:.1f} s", exc, outage(exc))
    table = ["| Source | Records | Time | Result |", "| --- | --- | --- | --- |"]
    table += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rep.rows]
    text = "\n".join(table)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write("## Live data sources\n\n" + text + "\n")
    if recs.get("kp"):
        print(json.dumps(recs["kp"][-1]))
    if os.environ.get("GITHUB_ACTIONS"):
        for name in rep.down:
            print(f"::warning::{name} could not be reached; its parser was not checked")
    if not rep.read:
        print("No source could be reached: nothing was checked.")
    return rep.code()


if __name__ == "__main__":
    raise SystemExit(main())
