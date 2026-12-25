#!/usr/bin/env python3
"""Build the demo website (GitHub Pages) from this checkout.

Every number on the site comes from the repository's own code run on
synthetic signals, so the pages always match the code they describe:

- data/tdoa-hunt.json   a TDOA hunt: sdrdsp simulates the four nodes'
                        recordings of a moving transmitter and locates it,
                        run after run, plus the expected-error map
- data/adsb.json        synthetic Mode S frames as four nodes hear them,
                        decoded to tracks by sdrdsp's CPR decoder, and the
                        node clocks fitted from the aircraft (adsb-sync)
- data/inventions.json  `sdrdsp invent demo` for every invention
- dashboard/            the real sdrbox dashboard and a recording of
                        `sdrbox serve --simulate demo`, replayed in the page

All places are made up (the example nodes file). Run:

    python3 tools/make_site.py --out _site
    python3 -m http.server -d _site 8000     # then open http://localhost:8000

The dashboard recording needs sdrbox installed (pip install -e './sdrbox[web]');
--no-dashboard skips it.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from sdrdsp import mlat, modes, tdoa  # noqa: E402

NODES = ROOT / "config" / "tdoa-nodes.example.toml"  # made-up positions
STATIC = ROOT / "sdrbox" / "src" / "sdrbox" / "static"
# The dashboard's pages: the keys of sdrbox/extensions.py PAGES (a test checks).
PAGES = ("home", "decode", "track", "spectrum", "ham", "lab", "system")
EXAMPLE_STATIONS = ROOT / "sdrbox" / "examples" / "stations.yaml"


SITE_IMAGES = [
    "architecture.svg",
    "demo-dashboard.png",
    "demo-tdoa.png",
    "demo-adsb.png",
    "demo-signals.png",
    "demo-inventions.png",
]


def rnd(x, n=6):
    return round(float(x), n)


# ------------------------------------------------------------------ TDOA hunt


def hunt_path(setup: tdoa.Setup, runs: int) -> list[tuple[float, float]]:
    """A car with a transmitter driving a loop through and around the nodes."""
    frame = setup.frame()
    out = []
    for k in range(runs):
        a = 2 * math.pi * k / runs
        # A lopsided loop, 1-3.5 km from the centre: inside the nodes, then outside.
        r = 2200 + 1300 * math.sin(2 * a + 0.6)
        x, y = r * math.cos(a) * 1.1, r * math.sin(a) * 0.8 + 400 * math.sin(3 * a)
        lat, lon, _ = frame.geodetic(np.array([x, y, 0.0]))
        out.append((lat, lon))
    return out


def tdoa_hunt(runs: int) -> dict:
    setup = tdoa.load_setup(NODES)
    frame = setup.frame()
    sim = setup.simulate
    rate = tdoa._hz(sim.get("rate"), 2.4e6)
    seconds = float(sim.get("seconds", 0.3))
    names = [n.name for n in setup.nodes]
    out_runs = []
    t0 = time.time()
    for k, (lat, lon) in enumerate(hunt_path(setup, runs)):
        setup.target.lat, setup.target.lon = lat, lon
        caps = tdoa.simulate(setup, rate, seconds, float(sim.get("snr_db", 10)), seed=100 + k)
        result = tdoa.locate(setup, caps, rate)
        rep = result.to_dict(names, (lat, lon, setup.target.alt))
        gj = tdoa.geojson(result, names)
        hyper = [
            {
                "pair": f["properties"].get("pair"),
                "line": [[rnd(c[1]), rnd(c[0])] for c in f["geometry"]["coordinates"]],
            }
            for f in gj["features"]
            if f["properties"].get("kind") == "hyperbola"
        ]
        ell = result.fix.ellipse
        out_runs.append(
            {
                "k": k,
                "t": k * 60,  # one fix a minute, as `every: 60`
                "truth": [rnd(lat), rnd(lon)],
                "fix": [rep["lat"], rep["lon"]],
                "error_m": rep.get("error_m"),
                "residual_m": rep["residual_m"],
                "ellipse_m": [round(float(v), 1) for v in ell] if ell else None,
                "ambiguous": rep["ambiguous"],
                # As measured (node clocks included), and the nodes' start
                # offsets that the DAB+ reference revealed.
                "delays_us": {n: rnd(d["target"] * 1e6, 3) for n, d in rep["delays"].items()},
                "offsets_us": {
                    n: rnd(d.get("offset", 0.0) * 1e6, 3) for n, d in rep["delays"].items()
                },
                "hyperbolas": hyper,
            }
        )
    # Expected error over the area for 20 ns of timing noise per node.
    enu = np.array([frame.enu(n.lat, n.lon, n.alt) for n in setup.nodes])
    pl = tdoa.plan(enu, sigma_m=20e-9 * tdoa.C, radius_m=8000, cells=61)
    sw = frame.geodetic(np.array([pl.xs[0], pl.ys[0], 0.0]))
    ne = frame.geodetic(np.array([pl.xs[-1], pl.ys[-1], 0.0]))
    grid = [[None if not np.isfinite(v) else round(float(v), 1) for v in row] for row in pl.error]
    errors = [r["error_m"] for r in out_runs if r["error_m"] is not None]
    return {
        "about": "Synthetic: sdrdsp tdoa simulate + locate on made-up node positions",
        "nodes": [{"name": n.name, "lat": n.lat, "lon": n.lon} for n in setup.nodes],
        "references": [{"name": r.name, "lat": r.lat, "lon": r.lon} for r in setup.references],
        "rate": rate,
        "seconds": seconds,
        "runs": out_runs,
        "summary": {
            "runs": len(out_runs),
            "median_error_m": round(float(np.median(errors)), 1) if errors else None,
            "max_error_m": round(float(np.max(errors)), 1) if errors else None,
            "seconds_to_compute": round(time.time() - t0, 1),
        },
        "plan": {
            "sigma_ns": 20,
            "south_west": [rnd(sw[0]), rnd(sw[1])],
            "north_east": [rnd(ne[0]), rnd(ne[1])],
            "error_m": grid,
            "steps": [[s if math.isfinite(s) else None, c] for s, c in tdoa.PLAN_STEPS],
            "stats": pl.stats(),
        },
    }


# ---------------------------------------------------------------------- ADS-B

CALLSIGNS = [
    "DMO1",
    "SDR42",
    "RX7",
    "TEST55",
    "LAB9",
    "HAM73",
    "IQ88",
    "FFT16",
    "DSP3",
    "BOX11",
    "CPR24",
    "MLAT5",
]


def adsb(seconds: float, aircraft: int) -> dict:
    setup = tdoa.load_setup(NODES)
    heard, truth = mlat.simulate(
        setup, seconds=seconds, aircraft=aircraft, radius_km=(5.0, 90.0), seed=11
    )
    ref = setup.nodes[0].name
    tracker = modes.Tracker()
    tracks: dict[str, list] = {}
    frames = 0
    for h in heard:
        if h.node != ref or not modes.crc_ok(h.msg) or not modes.is_airborne_position(h.msg):
            continue
        frames += 1
        pos = tracker.update(h.msg, h.host_time)
        if pos is None:
            continue
        tracks.setdefault(modes.icao(h.msg), []).append(
            [round(h.host_time, 2), rnd(pos[0], 5), rnd(pos[1], 5), modes.altitude_ft(h.msg)]
        )
    frame = setup.frame()
    centre = frame.geodetic(np.zeros(3))
    out = []
    for i, (addr, pts) in enumerate(sorted(tracks.items())):
        p = frame.enu(pts[-1][1], pts[-1][2], 0.0)
        out.append(
            {
                "icao": addr,
                "callsign": CALLSIGNS[i % len(CALLSIGNS)],
                "points": pts[::2],  # one point a second is plenty for the map
                "max_range_km": round(
                    max(float(np.hypot(*frame.enu(q[1], q[2], 0.0)[:2])) for q in pts) / 1000, 1
                ),
                "last_range_km": round(float(np.hypot(*p[:2])) / 1000, 1),
            }
        )
    report = mlat.analyse(heard, setup).to_dict()
    report["truth_drift_ppm"] = {n: round(d, 4) for n, (_, d) in truth.items()}
    return {
        "about": "Synthetic Mode S position frames (made-up flights), decoded by sdrdsp.modes",
        "centre": [rnd(centre[0]), rnd(centre[1])],
        "nodes": [{"name": n.name, "lat": n.lat, "lon": n.lon} for n in setup.nodes],
        "seconds": seconds,
        "position_frames": frames,
        "aircraft": out,
        "sync": report,
    }


# ----------------------------------------------------------------- inventions


def inventions() -> list[dict]:
    from sdrdsp import inventions as inv

    out = []
    for name, mod in inv.registry().items():
        t0 = time.time()
        try:
            result = mod.demo(1)
            error = None
        except Exception as exc:  # one broken demo must not take the site down
            result, error = None, f"{type(exc).__name__}: {exc}"
        meta = {k: v for k, v in mod.META.items() if isinstance(v, str | int | float | list | bool)}
        out.append(
            {
                "name": name,
                "meta": meta,
                "score": inv.score(mod.META),
                "result": json.loads(json.dumps(result, default=_jsonable)),
                "error": error,
                "seconds": round(time.time() - t0, 2),
            }
        )
    return out


def ism_map() -> dict:
    """The ISM census scene in full (the invention's demo keeps only 6 rows)."""
    from sdrdsp.inventions import ism_census

    recs, nodes, truth = ism_census.simulate(1)
    res = ism_census.census(recs, nodes)
    devices = []
    for row in res["table"]:
        if "position" not in row:
            continue
        t = truth.get(row["model"])
        devices.append(
            {
                "model": row["model"],
                "category": row["category"],
                "band": row["band"],
                "messages": row["messages"],
                "estimate": [rnd(row["position"]["lat"]), rnd(row["position"]["lon"])],
                "truth": [rnd(t[0]), rnd(t[1])] if t else None,
            }
        )
    return {
        "about": "sdrdsp.inventions.ism_census on its simulated hour (made-up place)",
        "nodes": [{"name": n, "lat": rnd(ll[0]), "lon": rnd(ll[1])} for n, ll in nodes.items()],
        "devices": devices,
        "summary": {
            k: res[k]
            for k in ("devices", "by_band", "by_category", "tyre_sensors_seen", "cars_estimate")
        },
    }


def _jsonable(o):
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


# -------------------------------------------------------------------- signals

# A made-up slice of the 2 m band: where each synthetic emitter sits and when.
SCENE = [
    # offset Hz, mode, start s, keyword arguments for testsignal.make_iq, label
    (-420e3, "am", 0.4, {"morse": "VVV DE DEMO", "wpm": 25}, "CW beacon (Morse, AM keyed)"),
    (-150e3, "nbfm", 1.0, {"aprs": 2}, "APRS packets (AFSK1200 on NBFM)"),
    (60e3, "nbfm", 2.6, {"tone": 1750.0, "seconds": 1.6}, "Repeater opening tone (1750 Hz)"),
    (
        300e3,
        "nbfm",
        0.0,
        {"tone": 800.0, "seconds": 6.0, "snr_db": 12},
        "Weak data carrier, always on",
    ),
    (480e3, "wbfm", 4.2, {"tone": 400.0, "seconds": 1.4}, "Wideband burst (FM, 75 kHz deviation)"),
]


def signals(seconds: float = 6.0, rate: float = 1.2e6, centre: float = 145.0e6) -> dict:
    from sdrdsp import sigmf_io, testsignal, waterfall

    n = int(seconds * rate)
    rng = np.random.default_rng(5)
    iq = ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.004).astype(np.complex64)
    emitters = []
    for k, (offset, mode, start, kw, label) in enumerate(SCENE):
        kw = dict(kw)
        dur = kw.pop("seconds", 1.0)
        snr = kw.pop("snr_db", 30.0)
        x = testsignal.make_iq(mode, dur, rate, offset, snr_db=snr, seed=10 + k, **kw)
        a = int(start * rate)
        x = x[: max(0, n - a)]
        iq[a : a + x.size] += x * (0.25 if snr < 20 else 1.0)
        emitters.append(
            {
                "mhz": round((centre + offset) / 1e6, 4),
                "mode": mode,
                "start_s": start,
                "end_s": round(min(seconds, start + x.size / rate), 2),
                "label": label,
            }
        )
    with tempfile.TemporaryDirectory() as td:
        base = Path(td) / "scene"
        data, _ = sigmf_io.paths(base)
        iq.tofile(data)
        sigmf_io.write_meta(
            base, "cf32_le", rate, centre, hw="synthetic", description="made-up 2 m scene"
        )
        wf = waterfall.compute(base, rows=360, bins=512)
    return {
        "about": "Synthetic 2 m band scene from sdrdsp testsignal, waterfall by sdrdsp waterfall",
        "waterfall": wf,
        "emitters": emitters,
    }


# ------------------------------------------------------------------ dashboard

# Asked on every tick of the recording; the rest once, at the end.
TIMED = [
    "/api/status",
    "/api/feed?limit=60",
    "/api/tdoa?last=200",
    "/api/messages?limit=200",
    "/api/reception/live?trail=0",
]
# Asked before the first tick: the trails the live ones above go on from.
FIRST = ["/api/reception/live?trail=900"]
ONCE = [
    "/api/auth",
    "/api/config",
    "/api/tdoa/nodes",
    "/api/schedule",
    "/api/captures",
    "/api/runs?limit=40",
    "/api/perf",
    "/api/calibration",
    # Invent and RF map panels: the catalogue, the empty real-data view and
    # the explicit made-up town (the exact queries rfmap.js asks for). Keep
    # both RF-map states: replay.js otherwise falls back by path and would
    # answer the demo request with the recorded no-data response.
    "/api/invent",
    "/api/invent/files",
    "/api/dmr?hours=24",
    "/api/dmr/files",
    "/api/rfmap?freq=145M&radius=15k&cells=61&demo=0&terrain=0",
    "/api/rfmap?freq=145M&radius=15k&cells=61&demo=1&terrain=0",
    # 3D reception map: its first questions (made-up receptions), and the one
    # comparison and search the planner's form starts with.
    "/api/reception?days=30",
    "/api/reception/site",
    "/api/reception/trend",
    "/api/reception/plan?height=15",
    "/api/reception/spots?height=15&within=5",
    # Sensors, callsign log and cleanup panels, as their scripts ask first.
    "/api/sensors?window=24h",
    "/api/callsigns?window=7d",
    "/api/recordings",
    # System page: what each panel asks first (the backup folder is empty and
    # buttons only say they change nothing here).
    "/api/system/storage",
    "/api/system/backups",
    "/api/system/report",
    "/api/system/biastee",
    "/api/system/alerts",
    "/api/system/host",
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url: str):
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None
    except (OSError, ValueError):
        return 0, None


def _demo_files(tmp: Path) -> Path:
    import yaml

    conf = yaml.safe_load(EXAMPLE_STATIONS.read_text())
    conf["tdoa"] = {
        "nodes": str(NODES),
        "freq": "194.064M",
        "rate": "2.4M",
        "seconds": 0.3,
        "every": 5,
        "hunt": True,
    }
    conf.pop("openwebrx", None)
    # Satellite passes need orbital elements from the network: keep the timed ones.
    conf["schedules"] = {
        k: v for k, v in (conf.get("schedules") or {}).items() if "satellites" not in v
    }
    # Made up, like every place on the site.
    conf["location"] = {"lat": 47.006, "lon": 8.005, "alt": 450}
    stations = tmp / "stations.yaml"
    stations.write_text(yaml.safe_dump(conf, sort_keys=False))
    caps = tmp / "data" / "recordings"
    caps.mkdir(parents=True)
    (tmp / "backups").mkdir()
    for name, extra in (
        ("aprs-144m800", ["--mode", "nbfm", "--center", "144.8M", "--aprs", "3", "--seconds", "4"]),
        (
            "cw-beacon-50m",
            ["--mode", "am", "--center", "50.4M", "--morse", "VVV DE DEMO", "--seconds", "6"],
        ),
        ("fm-broadcast", ["--mode", "wbfm", "--center", "98.5M", "--seconds", "3"]),
    ):
        subprocess.run(
            [sys.executable, "-m", "sdrdsp", "testsignal", str(caps / name), *extra],
            cwd=ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
        )
    return stations


def clearest_way(got: dict | None) -> str | None:
    """The request the 3D reception map makes for its clearest reflected
    signal (the query exactly as static/reception.js writes it)."""
    pts = (got or {}).get("points") or {"rows": []}
    rows = [dict(zip(pts["fields"], r, strict=True)) for r in pts["rows"]]
    beyond = pts["paths"].index("beyond") if rows else None
    rows = [r for r in rows if r["path"] == beyond and r["stronger_db"] is not None]
    if not rows:
        return None
    p = max(rows, key=lambda r: r["stronger_db"])
    query = {
        "lat": f"{p['lat']:.5f}".rstrip("0").rstrip("."),
        "lon": f"{p['lon']:.5f}".rstrip("0").rstrip("."),
        "kind": pts["kinds"][p["kind"]],
        "device": pts["devices"][p["device"]],
        "alt": p["alt_m"],
    }
    return "/api/reception/path?" + urllib.parse.urlencode(query)


def record_dashboard(seconds: float, tick: float) -> dict:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        stations = _demo_files(tmp)
        port = _free_port()
        log = (tmp / "server.log").open("w")
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "sdrbox.cli",
                "--config",
                str(stations),
                "--simulate",
                "demo",
                "serve",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--health-log",
                str(tmp / "health.log"),
                "--data-dir",
                str(tmp / "data"),
                "--db",
                str(tmp / "messages.db"),
                "--perf-dir",
                str(tmp / "perf"),
                "--calibration-log",
                str(tmp / "calibration"),
                "--tdoa-fixes",
                str(tmp / "fixes.jsonl"),
                "--no-openwebrx-bridge",
                # The System page lists archives here (never the box's own folder).
                "--backup-dir",
                str(tmp / "backups"),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            env={
                **os.environ,
                "SDRBOX_SDRDSP_PYTHON": sys.executable,
                "SDRBOX_SDRDSP_DIR": str(ROOT),
            },
        )
        base = f"http://127.0.0.1:{port}"
        try:
            for _ in range(200):
                if _get(base + "/api/auth")[0] == 200:
                    break
                if proc.poll() is not None:
                    raise SystemExit("sdrbox serve exited:\n" + (tmp / "server.log").read_text())
                time.sleep(0.1)
            frames = []
            first = {u: _get(base + u)[1] for u in FIRST}
            t0 = time.time()
            while time.time() - t0 < seconds:
                t = round(time.time() - t0, 2)
                frames.append({"t": t, "get": {u: _get(base + u)[1] for u in TIMED}})
                time.sleep(max(0.0, tick - (time.time() - t0 - t)))
            once = first | {u: _get(base + u)[1] for u in ONCE}
            way = clearest_way(once.get("/api/reception?days=30"))
            if way:  # what "Show the clearest one" asks
                once[way] = _get(base + way)[1]
            caps = once.get("/api/captures") or {}
            # Record details and one full waterfall per synthetic recording.
            for c in caps.get("items", [])[:3]:
                cid = c.get("id")
                if cid is None:
                    continue
                once[f"/api/captures/{cid}"] = _get(f"{base}/api/captures/{cid}")[1]
                once[f"/api/captures/{cid}/waterfall?rows=300&bins=1024"] = _get(
                    f"{base}/api/captures/{cid}/waterfall?rows=300&bins=1024"
                )[1]
            status = frames[-1]["get"]["/api/status"] or {}
            for st in status.get("stations", []):
                if (st.get("job") or {}).get("command"):
                    u = f"/api/stations/{st['name']}/log?lines=300"
                    once[u] = _get(base + u)[1]
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
            log.close()
        # Temporary paths read as the box's real folders.
        text = json.dumps({"frames": frames, "once": once})
        text = text.replace(str(tmp / "data"), "/srv/sdr").replace(str(tmp), "/var/lib/sdrbox")
        rec = json.loads(text)
        frames, once = rec["frames"], rec["once"]
    # Panels load from /static/ on a box; on the site they sit next to the page.
    for f in frames:
        st = f["get"].get("/api/status")
        if isinstance(st, dict):
            st["panels"] = [p.replace("/static/", "") for p in st.get("panels", [])]
            st["panel_pages"] = {
                p.replace("/static/", ""): page for p, page in st.get("panel_pages", {}).items()
            }
            st["editable"] = False
    # Keep an answer only when it changed since the frame before (replay.js
    # looks back for the others): most of the status stays the same.
    last: dict = {}
    for f in frames:
        changed = {u: v for u, v in f["get"].items() if last.get(u) != v}
        last.update(f["get"])
        f["get"] = changed
    return {
        "about": "Recorded from `sdrbox serve --simulate demo` (simulated radios)",
        "frames": frames,
        "once": once,
    }


def build_dashboard(out: Path, seconds: float, tick: float) -> None:
    dash = out / "dashboard"
    shutil.copytree(STATIC, dash, dirs_exist_ok=True)
    html = (dash / "index.html").read_text()
    # The shim goes first: static/nav.js reads SDRBOX_REPLAY for its links.
    shim = '<script src="../assets/replay.js"></script>\n'
    if "</head>" not in html:
        raise SystemExit("dashboard index.html changed: no </head> to put the replay shim before")
    html = html.replace("</head>", shim + "</head>", 1)
    # Shared helpers load from /static/ on a box; on the site they sit next to the page.
    html = html.replace('src="/static/', 'src="').replace('href="/static/', 'href="')
    (dash / "index.html").write_text(html)
    # The dashboard's other pages are the same page (static/nav.js picks the
    # panels by its file name): decode.html, track.html ...
    for page in PAGES:
        if page != "home":
            (dash / f"{page}.html").write_text(html)
    (out / "data" / "dashboard.json").write_text(
        json.dumps(record_dashboard(seconds, tick), separators=(",", ":"))
    )


# ----------------------------------------------------------------------- main


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="_site", help="output folder (default _site)")
    ap.add_argument(
        "--quick", action="store_true", help="fewer runs, shorter recording (for tests)"
    )
    ap.add_argument("--no-dashboard", action="store_true", help="skip the dashboard recording")
    args = ap.parse_args(argv)
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(ROOT / "site", out)
    (out / "data").mkdir(exist_ok=True)
    # Pictures shared with the docs (tools/make_diagrams.py, tools/site_screenshots.py).
    (out / "img").mkdir(exist_ok=True)
    for pic in SITE_IMAGES:
        if (ROOT / "docs" / "img" / pic).exists():
            shutil.copy(ROOT / "docs" / "img" / pic, out / "img" / pic)

    def write(name: str, data) -> None:
        (out / "data" / name).write_text(json.dumps(data, separators=(",", ":")))
        print(f"{name:20} {(out / 'data' / name).stat().st_size / 1024:7.1f} KiB", flush=True)

    write("tdoa-hunt.json", tdoa_hunt(8 if args.quick else 24))
    write("adsb.json", adsb(60 if args.quick else 180, 12))
    write("inventions.json", inventions())
    write("ism-census.json", ism_map())
    write("signals.json", signals())
    if not args.no_dashboard:
        build_dashboard(out, 12 if args.quick else 45, 1.5)
        print(
            f"dashboard.json       {(out / 'data' / 'dashboard.json').stat().st_size / 1024:7.1f} KiB"
        )
    (out / "data" / "build.json").write_text(
        json.dumps(
            {"commit": os.environ.get("GITHUB_SHA", "local"), "built": time.strftime("%Y-%m-%d")}
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
