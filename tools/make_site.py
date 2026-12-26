#!/usr/bin/env python3
"""Build the demo website (GitHub Pages) from this checkout.

Everything but the page of real measurements comes from the repository's own
code run on synthetic signals, so the pages always match the code they describe:

- data/tdoa-hunt.json   a TDOA hunt: sdrdsp simulates the four nodes'
                        recordings of a moving transmitter and locates it,
                        run after run, plus the expected-error map
- data/adsb.json        synthetic Mode S frames as four nodes hear them,
                        decoded to tracks by sdrdsp's CPR decoder, and the
                        node clocks fitted from the aircraft (adsb-sync)
- data/inventions.json  `sdrdsp invent demo` for every invention
- dashboard/            the real sdrbox dashboard and a recording of
                        `sdrbox serve --simulate demo`, replayed in the page
- data/coverage-*.json  the 3D reception map of site/captures/coverage.json:
                        what a real antenna heard (tools/site_capture.py)
- img/cards/*.jpg       pictures of the pages above, for the overview
                        (--pictures, needs playwright and Chromium)

All places are made up (the example nodes file). Run:

    python3 tools/make_site.py --out _site
    python3 -m http.server -d _site 8000     # then open http://localhost:8000

The dashboard recording needs sdrbox installed (pip install -e './sdrbox[web]');
--no-dashboard skips it.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import site_real  # noqa: E402  (this folder)
import site_record  # noqa: E402

from sdrdsp import mlat, modes, tdoa  # noqa: E402

NODES = ROOT / "config" / "tdoa-nodes.example.toml"  # made-up positions
STATIC = ROOT / "sdrbox" / "src" / "sdrbox" / "static"
# The dashboard's pages: the keys of sdrbox/extensions.py PAGES (a test checks).
PAGES = ("home", "guide", "decode", "track", "spectrum", "ham", "lab", "fleet", "system")
OWN_PAGES = ("map", "point", "tx", "kiosk")  # pages of their own, not panels of index.html

SITE_IMAGES = ["architecture.svg"]

SITE_URL = "https://fantuznet.github.io/SDR-revival/"
# The picture a shared link shows, from img/cards (site_screenshots.py CARDS).
SHARE_PICTURES = {
    "measured.html": "hero",
    "tdoa.html": "tdoa",
    "adsb.html": "adsb",
    "signals.html": "signals",
    "inventions.html": "inventions",
    "dashboard/index.html": "spectrum",
    "dashboard/guide.html": "guide",
    "dashboard/decode.html": "sensors",
    "dashboard/track.html": "foxhunt",
    "dashboard/spectrum.html": "reception",
    "dashboard/ham.html": "ham",
    "dashboard/lab.html": "captures",
    "dashboard/fleet.html": "fleet",
    "dashboard/system.html": "system",
    "dashboard/map.html": "traffic",
    "dashboard/point.html": "point",
    "dashboard/tx.html": "transmit",
    "dashboard/kiosk.html": "kiosk",
}
DASHBOARD_TITLE = "SDR box: the dashboard, replayed"
DASHBOARD_ABOUT = (
    "The real SDR box dashboard in the browser, playing back a recorded session of simulated "
    "radios: maps, decoders, calibration and live spectrum."
)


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


def _invention(name: str) -> dict:
    from sdrdsp import inventions as inv

    mod = inv.registry()[name]
    t0 = time.time()
    try:
        result, error = mod.demo(1), None
    except Exception as exc:  # one broken demo must not take the site down
        result, error = None, f"{type(exc).__name__}: {exc}"
    return {
        "name": name,
        "meta": {
            k: v for k, v in mod.META.items() if isinstance(v, str | int | float | list | bool)
        },
        "score": inv.score(mod.META),
        "result": json.loads(json.dumps(result, default=_jsonable)),
        "error": error,
        "seconds": round(time.time() - t0, 2),
    }


def inventions() -> list[dict]:
    from concurrent.futures import ProcessPoolExecutor

    from sdrdsp import inventions as inv

    with ProcessPoolExecutor() as pool:
        return list(pool.map(_invention, inv.registry()))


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


def build_dashboard(out: Path, seconds: float, tick: float) -> None:
    rec = site_record.record(seconds, tick)
    dash = out / "dashboard"
    shutil.copytree(STATIC, dash, dirs_exist_ok=True)
    # The shim goes first: static/nav.js reads SDRBOX_REPLAY for its links.
    shim = (
        f"<script>window.SDRBOX_RECORDED = {rec['started']};</script>\n"
        '<script src="../assets/replay.js"></script>\n'
    )
    for name in ("index", *OWN_PAGES):
        html = (dash / f"{name}.html").read_text()
        if "</head>" not in html:
            raise SystemExit(f"dashboard {name}.html changed: no </head> for the replay shim")
        html = html.replace("</head>", shim + "</head>", 1)
        # Shared helpers load from /static/ on a box; on the site they sit next to the page.
        html = html.replace('src="/static/', 'src="').replace('href="/static/', 'href="')
        (dash / f"{name}.html").write_text(html)
    # The dashboard's other pages are the same page (static/nav.js picks the
    # panels by its file name): decode.html, track.html ...
    for page in PAGES:
        if page != "home":
            shutil.copy(dash / "index.html", dash / f"{page}.html")
    # Large answers get files of their own: only the page that asks reads them.
    rec["files"] = {}
    for url in [u for u in rec["once"] if u.split("?")[0] in site_record.OWN_FILES]:
        if (answer := rec["once"].pop(url)) is not None:
            name = site_record.OWN_FILES[url.split("?")[0]]
            (out / "data" / name).write_text(json.dumps(answer, separators=(",", ":")))
            rec["files"][url] = name
    for url in [u for u in rec["once"] if u.endswith(".png")]:
        name = url.removeprefix("/api/").replace("/", "-")
        (out / "data" / name).write_bytes(base64.b64decode(rec["once"].pop(url)))
        rec["files"][url] = name
    (out / "data" / "dashboard.json").write_text(json.dumps(rec, separators=(",", ":")))


# ------------------------------------------------------------- search and sharing


def head_tags(out: Path) -> None:
    """Icon, address and link preview of every page, from its title and description."""
    for path in sorted([*out.glob("*.html"), *out.glob("dashboard/*.html")]):
        name = path.relative_to(out).as_posix()
        if name == "404.html":
            continue
        page = path.read_text(encoding="utf-8")
        title = re.search(r"<title>(.*?)</title>", page)[1]
        about = re.search(r'<meta name="description" content="([^"]*)">', page)
        tags = []
        if name.startswith("dashboard/"):
            title = DASHBOARD_TITLE
            tags.append(f'<meta name="description" content="{DASHBOARD_ABOUT}">')
        elif not about:
            raise SystemExit(f"site/{name} has no description")
        address = SITE_URL + re.sub(r"(^|/)index\.html$", r"\1", name)
        picture = f"{SITE_URL}img/cards/{SHARE_PICTURES.get(name, 'hero')}.jpg"
        tags += [
            f'<link rel="canonical" href="{address}">',
            f'<link rel="icon" href="{"../" if "/" in name else ""}assets/icon.svg">',
            f'<meta property="og:title" content="{title}">',
            f'<meta property="og:description" content="{about[1] if about else DASHBOARD_ABOUT}">',
            f'<meta property="og:url" content="{address}">',
            '<meta property="og:type" content="website">',
            f'<meta property="og:image" content="{picture}">',
            '<meta name="twitter:card" content="summary_large_image">',
        ]
        page = page.replace('<link rel="icon" href="data:,">\n', "", 1)
        page = page.replace("</title>\n", "</title>\n" + "\n".join(tags) + "\n", 1)
        path.write_text(page, encoding="utf-8")


# ----------------------------------------------------------------------- main


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="_site", help="output folder (default _site)")
    ap.add_argument(
        "--quick", action="store_true", help="fewer runs, shorter recording (for tests)"
    )
    ap.add_argument("--no-dashboard", action="store_true", help="skip the dashboard recording")
    ap.add_argument(
        "--pictures", action="store_true", help="take the overview's pictures with Chromium"
    )
    args = ap.parse_args(argv)
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(ROOT / "site", out)
    (out / "data").mkdir(exist_ok=True)
    # Drawings shared with the docs (tools/make_diagrams.py).
    (out / "img").mkdir(exist_ok=True)
    for pic in SITE_IMAGES:
        if (ROOT / "docs" / "img" / pic).exists():
            shutil.copy(ROOT / "docs" / "img" / pic, out / "img" / pic)

    def write(name: str, data) -> None:
        (out / "data" / name).write_text(json.dumps(data, separators=(",", ":")))
        print(f"{name:20} {(out / 'data' / name).stat().st_size / 1024:7.1f} KiB", flush=True)

    write("tdoa-hunt.json", tdoa_hunt(8 if args.quick else 24))
    write("adsb.json", adsb(60 if args.quick else 180, 12))
    experiments = inventions()
    write("inventions.json", experiments)
    write("ism-census.json", ism_map())
    write("signals.json", signals())
    if not args.no_dashboard:
        build_dashboard(out, 12 if args.quick else 45, 1.5)
        print(
            f"dashboard.json       {(out / 'data' / 'dashboard.json').stat().st_size / 1024:7.1f} KiB"
        )
    head_tags(out)
    captures = site_real.load()
    build = {
        "commit": os.environ.get("GITHUB_SHA", "local"),
        "built": time.strftime("%Y-%m-%d"),
        "experiments": len(experiments),
        "captures": list(captures),
        "pictures": [],
    }
    if "coverage" in captures:
        heard = captures["coverage"]["captures"]
        build["coverage"] = {"receptions": sum(c["receptions"] for c in heard)}
        if not args.no_dashboard:
            for i in range(len(heard)):
                write(f"coverage-{i}.json", site_real.reception(captures["coverage"], i))
    write("build.json", build)
    if args.pictures:
        import site_screenshots  # playwright, only here

        build["pictures"] = site_screenshots.take_cards(out)
        write("build.json", build)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
