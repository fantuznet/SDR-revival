"""`sdrdsp context`: environment data next to what the radios hear.

python3 -m sdrdsp context fetch                       # all live sources, stored locally
python3 -m sdrdsp context fetch --source kp --source xray
python3 -m sdrdsp context fetch --from-dir tests/fixtures/context   # saved responses, no network
python3 -m sdrdsp context show                        # space weather, flares, quakes, storms
python3 -m sdrdsp context import-strikes strikes.csv  # lightning you exported yourself
python3 -m sdrdsp context correlate noise.jsonl --field level_db --with kp
python3 -m sdrdsp context correlate meteors.jsonl --with xray --epoch
python3 -m sdrdsp context correlate events.jsonl --with quake --window 3600 --radius 300
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from .. import site
from ..inventions._common import rounded
from . import analyse, sources
from .store import Store, latest_ionosonde

FIXTURE_FILES = {
    "usgs": "usgs.geojson",
    "emsc": "emsc.json",
    "kp": "kp.json",
    "kp_forecast": "kp-forecast.json",
    "f107": "f107.json",
    "xray": "xrays.json",
    "weather": "open-meteo.json",
    "ionosonde": "kc2g.json",
}


def _print(obj) -> None:
    print(json.dumps(rounded(obj), indent=2, ensure_ascii=False))


def from_dir(folder: Path, lat: float, lon: float) -> dict[str, tuple[object, list[dict]]]:
    """Parse saved responses (same names as FIXTURE_FILES) instead of calling the services."""
    out = {}

    def load(name):
        p = folder / FIXTURE_FILES[name]
        return json.loads(p.read_text()) if p.is_file() else None

    if (d := load("usgs")) is not None:
        out["usgs"] = (d, sources.parse_usgs(d))
    if (d := load("emsc")) is not None:
        out["emsc"] = (d, sources.parse_emsc(d))
    if (d := load("kp")) is not None:
        recs = sources.parse_kp(d)
        if (f := load("kp_forecast")) is not None:
            recs += sources.parse_kp(f, True)
        out["kp"] = (d, recs)
    if (d := load("f107")) is not None:
        out["f107"] = (d, sources.parse_f107(d))
    if (d := load("xray")) is not None:
        xr = sources.parse_xray(d)
        out["xray"] = (d, xr + sources.flares(xr))
    if (d := load("weather")) is not None:
        out["weather"] = (d, sources.parse_weather(d))
    if (d := load("ionosonde")) is not None:
        out["ionosonde"] = (d, sources.parse_kc2g(d, lat, lon))
    return out


def cmd_fetch(args, store: Store) -> int:
    lat, lon = site.resolve(args.lat, args.lon)
    if args.from_dir:
        got = from_dir(Path(args.from_dir), lat, lon)
        wanted = args.source or list(got)
        got = {k: v for k, v in got.items() if k in wanted}
    else:
        got = {}
        for src in args.source or sources.SOURCES:
            try:
                if src == "weather":
                    raw = sources.get_json(sources.url_weather(lat, lon, 3))
                    got[src] = (raw, sources.parse_weather(raw))
                else:
                    got[src] = (None, sources.fetch(src, lat, lon, args.days, args.radius))
            except (OSError, ValueError) as exc:
                print(f"{src}: {exc}", file=sys.stderr)
    added = 0
    for src, (raw, recs) in got.items():
        if raw is not None:
            store.save_raw(src, raw)
        added += store.add(recs)
        print(f"{src:10} {len(recs):5} records", file=sys.stderr)
    print(f"{added} new records in {store.records_path}", file=sys.stderr)
    return 0 if got else 1


def summary(store: Store, lat: float, lon: float, radius_km: float = 300, days: float = 7,
            now: datetime | None = None) -> dict:  # fmt: skip
    now = now or datetime.now(UTC)
    since = sources.iso(now - timedelta(days=days))
    recs = store.records(since=since)

    def latest(kind):
        xs = [r for r in recs if r["kind"] == kind and r["t"] <= sources.iso(now)]
        return xs[-1] if xs else None

    kp = latest("kp")
    f107 = latest("f107")
    xr = latest("xray")
    fc = [r for r in recs if r["kind"] == "kp_forecast" and r["t"] > sources.iso(now)]
    quakes = analyse.near([r for r in recs if r["kind"] == "quake"], lat, lon, radius_km)
    storms = [r for r in recs if r["kind"] == "storm"]
    strikes = analyse.near([r for r in recs if r["kind"] == "lightning"], lat, lon, radius_km)
    cutoff = sources.iso(now)
    return {
        "kp": kp and {"t": kp["t"], "value": kp["value"]},
        "kp_forecast_max": max((r["value"] for r in fc), default=None),
        "f107": f107 and {"t": f107["t"], "value": f107["value"]},
        "xray": xr and {"t": xr["t"], "class": sources.flare_class(xr["value"])},
        "flares": [{"t": r["t"], "class": r["class"]} for r in recs if r["kind"] == "flare"][-10:],
        "quakes_nearby": [
            {k: q.get(k) for k in ("t", "mag", "distance_km", "depth_km", "place")}
            for q in sorted(quakes, key=lambda q: -q["mag"])[:10]
        ],
        "storm_hours": len(storms),
        "next_storm": next((s["t"] for s in storms if s["t"] >= sources.iso(now)), None),
        "lightning_nearby": len(strikes),
        "ionosonde": latest_ionosonde(r for r in recs if r["t"] <= cutoff),
        "radius_km": radius_km,
    }


def _context_times_values(store: Store, what: str, lat, lon, radius, min_mag):
    recs = store.records()
    if what in ("quake", "lightning", "storm", "flare"):
        evs = [r for r in recs if r["kind"] == what]
        if what in ("quake", "lightning"):
            evs = analyse.near(evs, lat, lon, radius, min_mag)
        return [r["t"] for r in evs], None
    series = [r for r in recs if r["kind"] == what]
    return [r["t"] for r in series], [r["value"] for r in series]


def cmd_correlate(args, store: Store) -> int:
    lat, lon = site.resolve(args.lat, args.lon)
    obs_t, obs_v = analyse.read_observations(args.observations, args.field)
    if not obs_t:
        print(f"no timed records in {args.observations}", file=sys.stderr)
        return 2
    ctx_t, ctx_v = _context_times_values(store, args.with_, lat, lon, args.radius, args.min_mag)
    if not ctx_t:
        print(
            f"no {args.with_} records in {store.records_path}; run `context fetch` first",
            file=sys.stderr,
        )
        return 2
    step = args.step
    start = min(obs_t) - min(obs_t) % step
    end = max(obs_t) + step
    res: dict = {"observations": len(obs_t), "context": args.with_, "context_records": len(ctx_t)}
    if ctx_v is None and args.window:
        a = analyse.coincidence_after(obs_t, ctx_t, args.window, start, end)
        res["coincidence"] = {
            "hits": a.hits, "expected": a.expected, "p_value": a.p_value,
            "window_s": args.window, "time_covered": a.coverage,
        }  # fmt: skip
    mine = analyse.to_grid(obs_t, obs_v, start, end, step, "mean" if obs_v else "count")
    if ctx_v is None:
        theirs = analyse.to_grid(ctx_t, None, start, end, step, "count")
    else:
        theirs = analyse.fill(analyse.to_grid(ctx_t, ctx_v, start, end, step, "max"))
    c = analyse.lagged_correlation(mine, theirs, args.max_lag, args.shuffles)
    res["correlation"] = {
        "r": c.r, "best_lag_steps": c.best_lag, "step_s": step, "p_value": c.p_value,
        "bins": c.samples, "meaning": "positive lag: the context leads your series",
    }  # fmt: skip
    if args.epoch:
        if ctx_v is None:
            idx = np.flatnonzero(theirs > 0)
        else:
            thr = (
                args.threshold
                if args.threshold is not None
                else float(np.nanpercentile(theirs, 90))
            )
            above = theirs >= thr
            idx = np.flatnonzero(above & ~np.concatenate([[False], above[:-1]]))
        e = analyse.superposed_epoch(analyse.fill(mine), idx, args.before, args.after)
        res["epoch"] = {
            "events": e.events, "offsets": e.offsets, "mean": e.mean,
            "null_low": e.null_low, "null_high": e.null_high, "outside_null": e.outside,
        }  # fmt: skip
    _print(res)
    return 0


def cmd_context(args) -> int:
    store = Store(args.dir)
    if args.action == "fetch":
        return cmd_fetch(args, store)
    if args.action == "show":
        lat, lon = site.resolve(args.lat, args.lon)
        _print(summary(store, lat, lon, args.radius, args.days))
        return 0
    if args.action == "import-strikes":
        if not args.observations:
            print("import-strikes needs a file", file=sys.stderr)
            return 2
        recs = sources.parse_strikes(Path(args.observations).read_text())
        print(f"{store.add(recs)} new strikes of {len(recs)}", file=sys.stderr)
        return 0
    if not args.observations:
        print("correlate needs your observations file", file=sys.stderr)
        return 2
    return cmd_correlate(args, store)


def _entry(args) -> None:
    rc = cmd_context(args)
    if rc:
        raise SystemExit(rc)


def add_parser(sub) -> None:
    p = sub.add_parser(
        "context", help="quakes, lightning, storms, space weather (docs/environment.md)"
    )
    p.add_argument("action", choices=["fetch", "show", "import-strikes", "correlate"])
    p.add_argument(
        "observations", nargs="?", help="your JSON lines / CSV (correlate, import-strikes)"
    )
    site.add_arguments(p)
    p.add_argument(
        "--dir", help="context store (default $SDRDSP_CONTEXT or /var/lib/sdrbox/context)"
    )
    p.add_argument("--source", action="append", choices=sources.SOURCES, help="fetch: only these")
    p.add_argument("--from-dir", help="fetch: parse saved responses from this folder (no network)")
    p.add_argument("--days", type=float, default=7)
    p.add_argument(
        "--radius", type=float, default=300, help="km around the site for quakes/lightning"
    )
    p.add_argument("--min-mag", type=float, default=0.0)
    p.add_argument("--with", dest="with_", default="kp",
                   help="kp, f107, xray, cape, rain_mm, gust_kmh, pressure_hpa, temp_c, quake, lightning, storm, flare")  # fmt: skip
    p.add_argument("--field", help="numeric field of your JSON lines (else lines are events)")
    p.add_argument("--step", type=float, default=3600.0, help="time bin in seconds")
    p.add_argument("--max-lag", type=int, default=12, help="lags tried, in bins, each way")
    p.add_argument("--shuffles", type=int, default=400)
    p.add_argument("--window", type=float, default=0.0, help="seconds after each context event")
    p.add_argument("--epoch", action="store_true", help="superposed-epoch average around events")
    p.add_argument(
        "--threshold", type=float, help="epoch: event when the context series crosses this"
    )
    p.add_argument("--before", type=int, default=6)
    p.add_argument("--after", type=int, default=12)
    p.set_defaults(fn=_entry)
