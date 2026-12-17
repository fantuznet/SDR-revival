"""`sdrbox calibrate`: clock error, drift log, noise maps and antenna ranking.

    sdrbox calibrate ppm [radio ...] --dab 12C     clock error of each radio from DAB+
    sdrbox calibrate ppm --dab scan                ... on the strongest ensemble
    sdrbox calibrate ppm --carrier 145.000M        ... from a carrier you trust
    sdrbox calibrate log [radio]                   every measurement, drift per day
    sdrbox calibrate noise rtl --antenna roof --bands 144M:146M,430M:440M
    sdrbox calibrate antennas                      antennas ranked per band
    sdrbox calibrate report                        Markdown report for the bring-up issue

Measurements run `sdrdsp calibrate dab`, `sdrdsp bench --carrier` and
`sdrdsp noisemap` on each radio and are appended to the calibration log
(/var/lib/sdrbox/calibration/log.jsonl, one JSON object per line), so the
history survives upgrades and goes into `sdrbox backup`. A radio set to
`clock: external` (on the 10 MHz GPS reference) must read within 0.2 ppm;
more means it is not locked. The others get the value to put in the
stations file.

Radios are opened directly, so stop sdrbox first or free the radio from the
dashboard. Nothing is transmitted.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from pathlib import Path

import yaml

from . import bench, biastee, sdrdsp_jobs
from . import config as cfg
from .paths import native
from .units import format_hz, parse_freq

DEFAULT_LOG = native("/var/lib/sdrbox/calibration/log.jsonl")
DAB_RATE = 2.048e6
# Radios whose sample rate cannot be 2.048 MS/s (DAB needs it).
NO_DAB = ("airspy",)
DEFAULT_BANDS = "88M:108M,144M:146M,430M:440M"


# --------------------------------------------------------------------- the log


def append(log: Path, entry: dict) -> bool:
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
        return True
    except OSError:
        return False


def read(log: Path) -> list[dict]:
    out = []
    try:
        with open(log) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue  # a line cut short by a crash: skip it
    except FileNotFoundError:
        pass
    return out


def drift(entries: Sequence[dict]) -> dict[str, dict]:
    """Per radio: latest ppm, spread, and drift in ppm per day (least squares)."""
    by_dev: dict[str, list[tuple[float, float]]] = {}
    for e in entries:
        if e.get("kind") == "ppm" and e.get("ppm") is not None:
            by_dev.setdefault(e["device"], []).append((float(e["time"]), float(e["ppm"])))
    out = {}
    for dev, pts in by_dev.items():
        pts.sort()
        ts = [t for t, _ in pts]
        ps = [p for _, p in pts]
        n = len(pts)
        mean_t, mean_p = sum(ts) / n, sum(ps) / n
        var_t = sum((t - mean_t) ** 2 for t in ts)
        per_day = None
        if n >= 2 and var_t > 0 and ts[-1] - ts[0] >= 3600:
            slope = sum((t - mean_t) * (p - mean_p) for t, p in pts) / var_t
            per_day = round(slope * 86400, 3)
        out[dev] = {
            "count": n,
            "latest": round(ps[-1], 3),
            "latest_time": ts[-1],
            "min": round(min(ps), 3),
            "max": round(max(ps), 3),
            "per_day": per_day,
            "history": [[round(t), round(p, 3)] for t, p in pts[-50:]],
        }
    return out


def ranking(entries: Sequence[dict]) -> list[dict]:
    """Antennas per band and radio, best first.

    Compared at the same radio and gain (the highest gain every antenna was
    measured at without clipping): more signals over the floor ranks first,
    then the higher strongest signal over the floor. A lower floor with
    fewer signals is a quiet antenna, not a good one.
    """
    latest: dict[tuple, dict] = {}
    for e in entries:
        if e.get("kind") == "noise" and e.get("antenna"):
            key = (e["device"], tuple(e["band"]), e["antenna"], float(e["gain"]))
            latest[key] = e  # later measurements replace earlier ones
    groups: dict[tuple, dict[str, dict[float, dict]]] = {}
    for (dev, band, ant, gain), e in latest.items():
        groups.setdefault((dev, band), {}).setdefault(ant, {})[gain] = e
    out = []
    for (dev, band), ants in sorted(groups.items()):
        if len(ants) < 2:
            continue
        common = set.intersection(*(set(g) for g in ants.values()))
        usable = [g for g in common if all(ants[a][g]["clip_pct"] < 0.01 for a in ants)]
        if not usable:
            continue
        gain = max(usable)
        rows = []
        for ant, by_gain in ants.items():
            e = by_gain[gain]
            rows.append(
                {
                    "antenna": ant,
                    "signals": e["signals"],
                    "margin_db": round(e["peak_db"] - e["floor_db"], 1),
                    "floor_db": e["floor_db"],
                }
            )
        rows.sort(key=lambda r: (-r["signals"], -r["margin_db"]))
        out.append({"device": dev, "band": list(band), "gain": gain, "antennas": rows})
    return out


# ---------------------------------------------------------------- measurements


def _prefix(sdrdsp_dir: Path | None, python: str | None) -> list[str]:
    sdrdsp_dir = sdrdsp_dir or sdrdsp_jobs.default_repo_dir()
    python = python or sdrdsp_jobs.default_python()
    return ["env", f"PYTHONPATH={sdrdsp_dir}", python, "-m", "sdrdsp"]


def ppm_plans(
    config: cfg.Config,
    resolved: dict[str, cfg.Resolved],
    names: Sequence[str],
    *,
    dab: str | None,
    carrier: float | None,
    seconds: float,
    simulate: bool,
    sdrdsp_dir: Path | None = None,
    python: str | None = None,
) -> tuple[list[bench.Plan], list[str]]:
    unknown = [n for n in names if n not in config.devices]
    if unknown:
        raise ValueError(f"unknown device {', '.join(unknown)} (see the stations file)")
    if bool(dab) == bool(carrier):
        raise ValueError("give either --dab CHANNEL (or 'scan') or --carrier FREQ")
    pre = _prefix(sdrdsp_dir, python)
    plans, skipped = [], []
    for name in names or list(config.devices):
        r = resolved[name]
        if r.device is None:
            skipped.append(f"{name}: {r.problem}")
            continue
        dev = r.device
        target = "simulate" if simulate else f"{dev.driver}:serial={dev.serial}"
        if dab:
            if dev.driver in NO_DAB and not simulate:
                skipped.append(f"{name}: cannot record at 2.048 MS/s; use --carrier")
                continue
            argv = [*pre, "calibrate", "dab", target, "--seconds", f"{seconds:g}"]
            argv += ["--scan"] if dab.lower() == "scan" else [dab]
            freq = 0.0
        else:
            freq = carrier - 100e3  # keep the carrier off the DC spike
            argv = [*pre, "bench", target, f"{freq:.0f}", "--seconds", f"{seconds:g}"]
            argv += ["--carrier", f"{carrier:.0f}"]
            if not simulate:
                for key, value in biastee.device_settings(r.spec, r.device.driver).items():
                    argv += ["--setting", f"{key}={value}"]
        if simulate:
            # A different, repeatable clock error per radio for the demo.
            argv += ["--simulate-ppm", f"{(sum(map(ord, name)) % 40 - 20) / 10:g}"]
        plans.append(bench.Plan(name, dev.driver, freq, argv))
    return plans, skipped


def _json_line(output: str, event: str) -> dict | None:
    for line in reversed(output.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("event") == event:
                return d
    return None


def judge_ppm(name: str, spec: cfg.DeviceSpec | None, ppm: float | None) -> tuple[str, str]:
    if ppm is None:
        return "FAIL", "no measurement (signal too weak?)"
    configured = spec.ppm if spec else 0.0
    if spec is not None and spec.clock == "external":
        if abs(ppm) > bench.LOCKED_PPM_FAIL:
            return "FAIL", f"{ppm:+.2f} ppm: not locked to the 10 MHz reference"
        return "PASS", f"{ppm:+.3f} ppm, locked to the reference"
    if abs(ppm - configured) > bench.PPM_DRIFT_WARN:
        return "WARN", f"set `ppm: {ppm:.1f}` under devices: {name} (now {configured:g})"
    return "PASS", f"stations file has {configured:g}"


def cmd_ppm(args, out, runner: bench.Runner | None = None) -> int:
    from .cli import make_backend

    conf = cfg.load(args.config)
    carrier = parse_freq(args.carrier) if args.carrier else None
    resolved = cfg.resolve(conf, make_backend(args.simulate).enumerate())
    plans, skipped = ppm_plans(
        conf,
        resolved,
        args.device or (),
        dab=args.dab,
        carrier=carrier,
        seconds=args.seconds,
        simulate=args.simulate is not None,
    )
    if not plans:
        out.write("No radio to measure: " + ("; ".join(skipped) or "none configured") + "\n")
        return 1
    method = f"DAB+ {args.dab}" if args.dab else f"carrier {format_hz(carrier)}"
    out.write(f"Measuring {len(plans)} radio(s) against {method}, {args.seconds:g} s each...\n")
    outcomes = bench.execute(
        plans, runner=runner or bench.run, timeout_extra=120.0 if args.dab else 60.0
    )
    lines = ["| Radio | Method | ppm | Check | Detail |", "| --- | --- | --- | --- | --- |"]
    worst = 0
    log = Path(args.log)
    previous = drift(read(log))
    for o in outcomes:
        data = _json_line(o.output, "calibration" if args.dab else "bench")
        ppm = data.get("ppm") if data else None
        status, detail = judge_ppm(o.device, conf.devices.get(o.device), ppm)
        if data and args.dab:
            detail += f"; {data.get('channel')}, timing {data.get('ppm_timing')}"
            if data.get("agree") is False:
                detail += ", timing and carrier disagree (converter or bad reference input?)"
                status = "WARN" if status == "PASS" else status
        if ppm is not None and o.device in previous:
            detail += f"; last {previous[o.device]['latest']:+.2f}"
        worst = max(worst, {"PASS": 0, "WARN": 0, "FAIL": 1}[status])
        shown = f"{ppm:+.3f}" if ppm is not None else "-"
        lines.append(f"| {o.device} ({o.driver}) | {method} | {shown} | {status} | {detail} |")
        if ppm is not None:
            append(
                log,
                {
                    "kind": "ppm",
                    "time": round(time.time(), 1),
                    "device": o.device,
                    "driver": o.driver,
                    "method": "dab" if args.dab else "carrier",
                    "reference": (data.get("channel") if args.dab else carrier),
                    "ppm": ppm,
                    "detail": {
                        k: data.get(k)
                        for k in ("ppm_timing", "ppm_timing_err", "quality", "carrier_snr_db")
                        if k in data
                    },
                },
            )
    for s in skipped:
        lines.append(f"| {s.split(':')[0]} | {method} | - | SKIP | {s.split(':', 1)[1].strip()} |")
    out.write("\n".join(lines) + "\n")
    out.write(f"Logged to {log} (see `sdrbox calibrate log`).\n")
    return worst


def cmd_noise(args, out, runner: bench.Runner | None = None) -> int:
    from .cli import make_backend

    conf = cfg.load(args.config)
    if args.device not in conf.devices:
        out.write(f"error: unknown device {args.device}\n")
        return 2
    r = cfg.resolve(conf, make_backend(args.simulate).enumerate())[args.device]
    if r.device is None:
        out.write(f"error: {args.device}: {r.problem}\n")
        return 1
    target = "simulate" if args.simulate else f"{r.device.driver}:serial={r.device.serial}"
    argv = [
        *_prefix(None, None),
        "noisemap",
        target,
        "--bands",
        args.bands,
        "--gains",
        args.gains,
        "--antenna",
        args.antenna,
    ]
    if not args.simulate:
        for key, value in biastee.device_settings(r.spec, r.device.driver).items():
            argv += ["--setting", f"{key}={value}"]
    out.write(f"Sweeping {args.device} with antenna {args.antenna!r}: {args.bands}...\n")
    code, output = (runner or bench.run)(argv, 900.0)
    rows = [json.loads(ln) for ln in output.splitlines() if ln.startswith('{"event": "noisemap"')]
    if not rows:
        tail = (output.strip().splitlines() or ["no output"])[-1]
        out.write(f"error: noisemap failed (exit {code}): {tail}\n")
        return 1
    lines = [
        "| Band | Gain | Floor | Strongest | Signals | Clipping | Suggested gain |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    now = round(time.time(), 1)
    for row in rows:
        band = f"{format_hz(row['band'][0])}-{format_hz(row['band'][1])}"
        lines.append(
            f"| {band} | {row['gain']:g} dB | {row['floor_db']} dB | {row['peak_db']} dB | "
            f"{row['signals']} | {row['clip_pct']} % | {row['suggested_gain']} |"
        )
        append(
            Path(args.log),
            {
                "kind": "noise",
                "time": now,
                "device": args.device,
                "driver": r.device.driver,
                "antenna": args.antenna,
                **{
                    k: row[k]
                    for k in ("band", "gain", "floor_db", "peak_db", "signals", "clip_pct")
                },
                "suggested_gain": row.get("suggested_gain"),
            },
        )
    out.write("\n".join(lines) + "\n")
    out.write("Measure the other antennas the same way, then `sdrbox calibrate antennas`.\n")
    return 0


def antennas_markdown(ranks: Sequence[dict]) -> str:
    if not ranks:
        return "No band has two antennas measured on the same radio yet.\n"
    lines = []
    for g in ranks:
        band = f"{format_hz(g['band'][0])}-{format_hz(g['band'][1])}"
        lines += [
            f"**{band}** on {g['device']} at {g['gain']:g} dB",
            "",
            "| Rank | Antenna | Signals | Strongest over floor | Floor |",
            "| --- | --- | --- | --- | --- |",
        ]
        for i, a in enumerate(g["antennas"], 1):
            lines.append(
                f"| {i} | {a['antenna']} | {a['signals']} | {a['margin_db']} dB | {a['floor_db']} dB |"
            )
        lines.append("")
    return "\n".join(lines)


def log_markdown(stats: dict[str, dict]) -> str:
    if not stats:
        return "No clock measurements yet: run `sdrbox calibrate ppm`.\n"
    lines = [
        "| Radio | Measurements | Latest | Range | Drift per day |",
        "| --- | --- | --- | --- | --- |",
    ]
    for dev, s in sorted(stats.items()):
        per_day = f"{s['per_day']:+.3f} ppm" if s["per_day"] is not None else "-"
        lines.append(
            f"| {dev} | {s['count']} | {s['latest']:+.3f} ppm "
            f"({time.strftime('%Y-%m-%d %H:%M', time.localtime(s['latest_time']))}) | "
            f"{s['min']:+.2f} to {s['max']:+.2f} | {per_day} |"
        )
    return "\n".join(lines) + "\n"


def report(conf: cfg.Config, entries: Sequence[dict], host: str) -> str:
    """The calibration report (docs/templates/calibration-report.md, filled in)."""
    stats = drift(entries)
    lines = [
        f"## Calibration report, {host}, {time.strftime('%Y-%m-%d')}",
        "",
        "### Radios and clocks",
        "",
        "| Radio | Clock | Stations file ppm | Latest measured | Drift per day |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, spec in conf.devices.items():
        s = stats.get(name)
        latest = f"{s['latest']:+.3f}" if s else "-"
        per_day = f"{s['per_day']:+.3f}" if s and s["per_day"] is not None else "-"
        lines.append(f"| {name} | {spec.clock} | {spec.ppm:g} | {latest} | {per_day} |")
    lines += ["", "### Antennas", "", antennas_markdown(ranking(entries))]
    noise = [e for e in entries if e.get("kind") == "noise"]
    if noise:
        lines += [
            "### Suggested gains",
            "",
            "| Radio | Antenna | Band | Suggested gain |",
            "| --- | --- | --- | --- |",
        ]
        seen = {}
        for e in noise:
            seen[(e["device"], e["antenna"], tuple(e["band"]))] = e.get("suggested_gain")
        for (dev, ant, band), g in sorted(
            seen.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])
        ):
            lines.append(
                f"| {dev} | {ant} | {format_hz(band[0])}-{format_hz(band[1])} | "
                f"{'-' if g is None else f'{g:g} dB'} |"
            )
        lines.append("")
    lines += [
        "### Notes",
        "",
        "- Reference used (DAB+ channel, GPSDO carrier):",
        "- Temperature / warm-up time:",
        "- Anything odd:",
        "",
    ]
    return "\n".join(lines)


def cmd_calibrate(args, out) -> int:
    try:
        if args.cal_cmd == "ppm":
            return cmd_ppm(args, out)
        if args.cal_cmd == "noise":
            return cmd_noise(args, out)
        entries = read(Path(args.log))
        if args.cal_cmd == "log":
            stats = drift(entries)
            if args.device:
                stats = {k: v for k, v in stats.items() if k in args.device}
            out.write(json.dumps(stats, indent=2) + "\n" if args.json else log_markdown(stats))
            return 0
        if args.cal_cmd == "antennas":
            ranks = ranking(entries)
            out.write(json.dumps(ranks, indent=2) + "\n" if args.json else antennas_markdown(ranks))
            return 0
        import platform

        text = report(cfg.load(args.config), entries, platform.node())
        if args.out:
            Path(args.out).write_text(text)
            out.write(f"Wrote {args.out}\n")
        else:
            out.write(text)
        return 0
    except (cfg.ConfigError, ValueError, yaml.YAMLError) as exc:
        out.write(f"error: {exc}\n")
        return 2


def add_commands(sub) -> None:
    p = sub.add_parser("calibrate", help="clock error, drift log, noise maps, antenna ranking")
    p.add_argument("--log", default=str(DEFAULT_LOG), help="calibration log (JSON lines)")
    csub = p.add_subparsers(dest="cal_cmd", required=True)
    pp = csub.add_parser("ppm", help="measure each radio's clock error and log it")
    pp.add_argument("device", nargs="*", help="device names (default all)")
    pp.add_argument("--dab", help="DAB+ channel (e.g. 12C) or 'scan'")
    pp.add_argument("--carrier", help="frequency of a carrier you trust, e.g. from the GPSDO")
    pp.add_argument("--seconds", type=float, default=10.0)
    lg = csub.add_parser("log", help="clock history and drift per radio")
    lg.add_argument("device", nargs="*")
    lg.add_argument("--json", action="store_true")
    nz = csub.add_parser("noise", help="noise floor and gain map of one radio with one antenna")
    nz.add_argument("device")
    nz.add_argument("--antenna", required=True, help="label, e.g. roof-dipole")
    nz.add_argument("--bands", default=DEFAULT_BANDS)
    nz.add_argument("--gains", default="0,10,20,30,40")
    an = csub.add_parser("antennas", help="rank the measured antennas per band")
    an.add_argument("--json", action="store_true")
    rp = csub.add_parser("report", help="calibration report in Markdown")
    rp.add_argument("--out", help="write to this file instead of the screen")
    for sp in (pp, lg, nz, an, rp):
        sp.set_defaults(func=cmd_calibrate)


# ---------------------------------------------------------------- dashboard/API


def make_extension(args, config, manager):
    from .extensions import Extension

    log = Path(getattr(args, "calibration_log", None) or DEFAULT_LOG)

    class Calibration(Extension):
        name = "calibration"
        script = "calibration.js"
        page = "spectrum"
        _cache: tuple[float, list[dict]] = (-1.0, [])

        def entries(self) -> list[dict]:
            """The log, read again only when it changed (status is polled often)."""
            try:
                mtime = log.stat().st_mtime
            except OSError:
                return []
            if mtime != self._cache[0]:
                self._cache = (mtime, read(log))
            return self._cache[1]

        def routes(self, app):
            @app.get("/api/calibration")
            def calibration():
                entries = self.entries()
                return {"clocks": drift(entries), "antennas": ranking(entries)}

        def status(self):
            stats = drift(self.entries())
            return {d: s["latest"] for d, s in stats.items()} or None

    return Calibration()


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--calibration-log", default=str(DEFAULT_LOG), help="calibration log for the dashboard"
    )
