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
`clock: external` (on the 10 MHz GPS reference) must read within 0.2 ppm.
The check does not directly measure PLL lock. The others get the value to put in the
stations file.

Radios are opened directly, so stop sdrbox first or free the radio from the
dashboard. Nothing is transmitted.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import math
import os
import secrets
import subprocess
import threading
import time
from collections.abc import Sequence
from pathlib import Path

import yaml

from . import bench, biastee, oscompat, sdrdsp_jobs
from . import config as cfg
from .editor import EditError, StationsFile
from .inventory import SimulatedBackend
from .leases import DeviceBusy
from .paths import native
from .processio import bounded_communicate
from .units import format_hz, parse_freq

DEFAULT_LOG = native("/var/lib/sdrbox/calibration/log.jsonl")
DEFAULT_BANDS = "88M:108M,144M:146M,430M:440M"
DAB_CHANNELS = [
    f"{n}{letter}"
    for n in range(5, 14)
    for letter in ("ABCDEF" if n == 13 else "ANBCD" if n >= 10 else "ABCD")
]
OWNER = "clock calibration"
MAX_LOG_BYTES = 8 * 1024 * 1024
VIEW_BYTES = 1024 * 1024
VIEW_LINES = 2048
MAX_PENDING = 16
APPLY_SECONDS = 30 * 60
CAPTURE_TIMEOUT = 90


# --------------------------------------------------------------------- the log


def append(log: Path, entry: dict, *, limit: int | None = None) -> bool:
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        record = (json.dumps(entry, sort_keys=True, allow_nan=False) + "\n").encode()
        with open(log, "ab") as fh:
            if limit is not None and fh.tell() + len(record) > limit:
                return False
            fh.write(record)
        return True
    except (ValueError, OSError):
        return False


def read(log: Path, *, recent: bool = False) -> list[dict]:
    out = []
    try:
        with open(log, "rb") as fh:
            lines = fh
            if recent:
                offset = max(0, fh.seek(0, os.SEEK_END) - VIEW_BYTES)
                fh.seek(offset)
                lines = fh.read(VIEW_BYTES).splitlines()[int(bool(offset)) :]
                lines = lines[-VIEW_LINES:]
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        out.append(item)
                except (ValueError, RecursionError):
                    continue  # a line cut short by a crash: skip it
    except (FileNotFoundError, NotADirectoryError):
        pass
    return out


def drift(entries: Sequence[dict]) -> dict[str, dict]:
    """Per radio: latest ppm, spread, and drift in ppm per day (least squares)."""
    by_dev: dict[str, list[tuple[float, float]]] = {}
    latest = {}
    for e in entries:
        dev = e.get("device")
        if e.get("kind") != "ppm" or not isinstance(dev, str):
            continue
        try:
            t, ppm = float(e.get("time")), float(e.get("ppm"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not (0 <= t < 1e11 and abs(ppm) <= 1e6):
            continue
        by_dev.setdefault(dev, []).append((t, ppm))
        if dev not in latest or t >= latest[dev][0]:
            ref = e.get("reference")
            if e.get("method") == "carrier" and type(ref) in (float, int) and 0 < ref < 1e12:
                source = format_hz(ref)
            elif isinstance(ref, str):
                source = ("DAB+ " if e.get("method") == "dab" else "") + ref[:60]
            else:
                source = "—"
            latest[dev] = (t, ("Simulated · " if e.get("simulated") else "") + source)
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
            "source": latest[dev][1],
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
    groups: dict[tuple, dict[str, dict[float, dict]]] = {}
    for e in entries:
        if e.get("kind") == "noise" and e.get("antenna"):
            # Bin widths and noise floors depend on the sampling rate. Older
            # logs omit it, so keep those together and separate from new runs.
            rate = e.get("rate") or 0
            if type(rate) not in (float, int) or not 0 <= rate <= 100e6:
                continue
            bias = e.get("bias_tee")
            # Keep measurements with unknown power (including old logs)
            # separate from those with an explicitly powered or unpowered port.
            power = int(bias) if isinstance(bias, bool) else -1
            key = (e["device"], tuple(e["band"]), rate, bool(e.get("simulated")), power)
            groups.setdefault(key, {}).setdefault(e["antenna"], {})[float(e["gain"])] = e
    out = []
    for (dev, band, rate, simulated, power), ants in sorted(groups.items()):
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
        out.append(
            {
                "device": dev,
                "band": list(band),
                "gain": gain,
                "antennas": rows,
                "rate": rate or None,
                "bias_tee": None if power == -1 else bool(power),
                "simulated": simulated,
            }
        )
    return out


# ---------------------------------------------------------------- measurements


def _prefix(sdrdsp_dir: Path | None, python: str | None) -> list[str]:
    sdrdsp_dir = sdrdsp_dir or sdrdsp_jobs.default_repo_dir()
    python = python or sdrdsp_jobs.default_python()
    return ["env", f"PYTHONPATH={sdrdsp_dir}", python, "-m", "sdrdsp"]


def _carrier_offset(carrier: float) -> int:
    """Leave room for the entire ±50 ppm search above the DC spike."""
    return max(100_000, round(carrier * 60e-6))


def _identifiable(dev) -> bool:
    """A display label cannot safely select a radio for an antenna-power change."""
    return dev.has_serial and not any(c in dev.serial for c in ",=\0")


def _radio_settings(config: cfg.Config, r: cfg.Resolved, bias: bool | None) -> dict[str, str]:
    """Apply a single-receiver override, never infer DC needs from signal quality."""
    dev = r.device
    if dev.remote or not _identifiable(dev) or dev.get("in_use"):
        raise ValueError("Choose a free local radio with a unique serial number.")
    can_switch = biastee.controllable(dev.driver, dev, r.spec, config)
    if bias is not None and (not isinstance(bias, bool) or not can_switch):
        raise ValueError("Choose a radio with a supported switchable bias tee.")
    settings = biastee.device_settings(r.spec, dev.driver)
    if can_switch:
        # Drivers can retain the last job's DC setting even after close.
        settings.update(biastee.soapy_setting(dev.driver, _bias_state(r, bias)))
    return settings


def _bias_state(r: cfg.Resolved, bias: bool | None) -> bool:
    return bool(r.spec.bias_tee) if bias is None else bias


def _power_notice(out, name: str) -> None:
    out.write(
        f"{name}: bias tee ON. Connect only DC-safe equipment. Power may persist after "
        f"capture. Switch it off with `sdrbox bias-tee set {name} off` before changing antennas.\n"
    )
    out.flush()


def ppm_plans(
    config: cfg.Config,
    resolved: dict[str, cfg.Resolved],
    names: Sequence[str],
    *,
    dab: str | None,
    carrier: float | None,
    seconds: float,
    simulate: bool,
    bias: bool | None = None,
    sdrdsp_dir: Path | None = None,
    python: str | None = None,
) -> tuple[list[bench.Plan], list[str]]:
    unknown = [n for n in names if n not in config.devices]
    if unknown:
        raise ValueError(f"unknown device {', '.join(unknown)} (see the stations file)")
    if bool(dab) == bool(carrier):
        raise ValueError("give either --dab CHANNEL (or 'scan') or --carrier FREQ")
    if bias is not None and len(names) != 1:
        raise ValueError("Name one radio for a bias tee override.")
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("give a positive, finite capture duration")
    if dab and seconds > 20:
        raise ValueError("DAB capture is limited to 20 seconds or 10 seconds on Airspy")
    if carrier is not None and carrier <= 100e3:
        raise ValueError("the carrier must be above the 100 kHz tuning offset")
    pre = _prefix(sdrdsp_dir, python)
    plans, skipped = [], []
    for name in names or list(config.devices):
        r = resolved[name]
        if r.device is None:
            skipped.append(f"{name}: {r.problem}")
            continue
        dev = r.device
        try:
            settings = _radio_settings(config, r, bias)
        except ValueError as exc:
            skipped.append(f"{name}: {exc}")
            continue
        target = "simulate" if simulate else f"{dev.driver}:serial={dev.serial}"
        if dab:
            if not simulate and not _dab_supported(r):
                skipped.append(f"{name}: Band III unavailable with these settings, use --carrier")
                continue
            if dev.driver == "airspy" and seconds > 10 and not simulate:
                skipped.append(f"{name}: Airspy DAB captures are limited to 10 s, use --seconds 10")
                continue
            argv = [*pre, "calibrate", "dab", target, "--seconds", f"{seconds:g}"]
            argv += ["--scan"] if dab.lower() == "scan" else [dab]
            freq = 0.0
        else:
            freq = carrier - _carrier_offset(carrier)
            if not simulate:
                try:
                    _check_carrier(r, carrier)
                except ValueError as exc:
                    skipped.append(f"{name}: {exc}")
                    continue
            argv = [*pre, "bench", target, f"{freq:.0f}", "--seconds", f"{seconds:g}"]
            argv += ["--carrier", f"{carrier:.0f}"]
        if not simulate:
            for key, value in settings.items():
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
            except (ValueError, RecursionError):
                continue
            if isinstance(d, dict) and d.get("event") == event:
                return d
    return None


def judge_ppm(name: str, spec: cfg.DeviceSpec | None, ppm: float | None) -> tuple[str, str]:
    if ppm is None:
        return "FAIL", "no measurement (signal too weak?)"
    configured = spec.ppm if spec else 0.0
    if spec is not None and spec.clock == "external":
        if abs(ppm) > bench.LOCKED_PPM_FAIL:
            return "FAIL", (
                f"Outside ±{bench.LOCKED_PPM_FAIL:g} ppm. Check 10 MHz input, cable and clock "
                "selection. Keep ppm at zero."
            )
        return "PASS", f"Within ±{bench.LOCKED_PPM_FAIL:g} ppm of the reference"
    if abs(ppm - configured) > bench.PPM_DRIFT_WARN:
        return "WARN", f"set `ppm: {ppm:.1f}` under devices: {name} (now {configured:g})"
    return "PASS", f"stations file has {configured:g}"


def cmd_ppm(args, out, runner: bench.Runner | None = None) -> int:
    from .cli import make_backend
    from .inventory import calibration_radios

    conf = cfg.load(args.config)
    carrier = parse_freq(args.carrier) if args.carrier else None
    resolved = cfg.resolve(conf, calibration_radios(make_backend(args.simulate), conf))
    plans, skipped = ppm_plans(
        conf,
        resolved,
        args.device or (),
        dab=args.dab,
        carrier=carrier,
        seconds=args.seconds,
        simulate=args.simulate is not None,
        bias=args.bias_tee,
    )
    if not plans:
        out.write("No radio to measure: " + ("; ".join(skipped) or "none configured") + "\n")
        return 1
    dab = (args.dab or "").upper()
    if dab == "SCAN":
        dab = "scan"
    method = f"DAB+ {dab}" if dab else f"carrier {format_hz(carrier)}"
    if args.simulate is not None:
        out.write("Simulated measurements. These results do not test hardware.\n")
    else:
        for plan in plans:
            if _bias_state(resolved[plan.device], args.bias_tee):
                _power_notice(out, plan.device)
    out.write(f"Measuring {len(plans)} radio(s) against {method}, {args.seconds:g} s each...\n")
    outcomes = bench.execute(
        plans, runner=runner or bench.run, timeout_extra=120.0 if args.dab else 60.0
    )
    lines = ["| Radio | Method | ppm | Check | Detail |", "| --- | --- | --- | --- | --- |"]
    worst = 0
    log = Path(args.log)
    previous = drift(read(log))
    written = 0
    for o in outcomes:
        data = _json_line(o.output, "calibration" if dab else "bench")
        radio = f"{o.device} ({o.driver})"
        try:
            if o.exit_code and (reason := _capture_error(o.output)):
                raise ValueError(reason)
            if not data or o.exit_code:
                hint = "Band III antenna and sample rate" if dab else "carrier and sample rate"
                raise ValueError(f"no measurement. Check {hint} and USB load.")
            # A timing-only DAB result can contain a plausible-looking ppm.
            # Apply the same evidence checks as the interactive Save path.
            reading = _measurement(
                resolved[o.device],
                data,
                dab=dab,
                carrier=carrier,
                simulated=args.simulate is not None,
            )
            reading["bias_tee"] = _bias_state(resolved[o.device], args.bias_tee)
        except ValueError as exc:
            detail = str(exc)
            channel = data.get("channel") if data else None
            if dab and channel in DAB_CHANNELS:
                retry = 10 if o.driver == "airspy" else 20
                detail += f" Try --dab {channel} --seconds {retry} with a Band III antenna."
            lines.append(f"| {radio} | {method} | - | INCONCLUSIVE | {detail} |")
            worst = 1
            continue
        ppm = reading["ppm"]
        status, detail = judge_ppm(o.device, conf.devices[o.device], ppm)
        if dab:
            detail += (
                f" ({reading['reference']}, timing {reading['detail']['ppm_timing']:+.3f} ppm)"
            )
        if "capture_rate" in reading["detail"]:
            detail += f", {reading['detail']['capture_rate'] / 1e6:g} MS/s"
        if o.device in previous:
            detail += f"; last {previous[o.device]['latest']:+.2f}"
        lines.append(f"| {radio} | {method} | {ppm:+.3f} | {status} | {detail} |")
        if status == "FAIL":
            # A reference mismatch is diagnostic, never a correction for --from-log.
            worst = 1
        elif args.simulate is None or log != DEFAULT_LOG:
            reading["simulated"] = args.simulate is not None
            if append(log, reading):
                written += 1
            else:
                out.write(f"Could not write {o.device} to the calibration log {log}.\n")
                worst = 1
    for s in skipped:
        lines.append(f"| {s.split(':')[0]} | {method} | - | SKIP | {s.split(':', 1)[1].strip()} |")
    out.write("\n".join(lines) + "\n")
    if args.simulate is not None and log == DEFAULT_LOG:
        out.write("Simulation only. Choose a separate --log to keep these readings.\n")
    elif written:
        noun = "measurement" if written == 1 else "measurements"
        out.write(f"Logged {written} {noun} to {log}.\n")
    else:
        out.write("No measurements logged.\n")
    return worst


def cmd_noise(args, out, runner: bench.Runner | None = None) -> int:
    from .cli import make_backend
    from .inventory import calibration_radios

    conf = cfg.load(args.config)
    if args.device not in conf.devices:
        if args.device:
            out.write(f"Unknown device {args.device}.\n")
        names = list(conf.devices)
        if not names:
            out.write("No radios are configured in the stations file.\n")
        else:
            out.write(f"Choose a configured radio from {', '.join(names)}.\n")
            out.write(f"Try `sdrbox calibrate noise {names[0]}` for a preview.\n")
            if args.device is None:
                return 0
        return 2
    label = args.antenna.strip() if args.antenna is not None else None
    if label is not None and (not label or not label.isprintable() or len(label) > 100):
        raise ValueError("--antenna needs a printable label of 1 to 100 characters")
    r = cfg.resolve(conf, calibration_radios(make_backend(args.simulate), conf))[args.device]
    if r.device is None:
        out.write(f"error: {args.device}: {r.problem}\n")
        return 1
    target = "simulate" if args.simulate else f"{r.device.driver}:serial={r.device.serial}"
    argv = [*_prefix(None, None), "noisemap", target, "--bands", args.bands]
    if args.gains is not None:
        argv += ["--gains", args.gains]
    if args.rate is not None:
        argv += ["--rate", args.rate]
    if label:
        argv += ["--antenna", label]
    settings = _radio_settings(conf, r, args.bias_tee)
    power = _bias_state(r, args.bias_tee)
    if not args.simulate:
        if power:
            _power_notice(out, args.device)
        for key, value in settings.items():
            argv += ["--setting", f"{key}={value}"]
    log = Path(args.log)
    save = bool(label) and (args.simulate is None or log != DEFAULT_LOG)
    if not label:
        out.write("Preview only. Add --antenna bench to save results under that label.\n")
    elif not save:
        out.write("Simulation only. Choose a separate --log to keep these readings.\n")
    out.write(f"Sweeping {args.device} over {args.bands}...\n")
    code, output = (runner or bench.run)(argv, 900.0)
    rows = []
    for line in output.splitlines():
        if line.lstrip().startswith("{"):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("event") == "noisemap":
                rows.append(row)
    if code or not rows:
        tail = (output.strip().splitlines() or ["no output"])[-1]
        out.write(f"error: noisemap failed (exit {code}): {tail}\n")
        return 1
    lines = [
        "| Band | Gain | Floor | Strongest | Signals | Clipping | Suggested gain |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    now = round(time.time(), 1)
    saved = 0
    for row in rows:
        band = f"{format_hz(row['band'][0])}-{format_hz(row['band'][1])}"
        lines.append(
            f"| {band} | {row['gain']:g} dB | {row['floor_db']} dB | {row['peak_db']} dB | "
            f"{row['signals']} | {row['clip_pct']} % | {row['suggested_gain']} |"
        )
        if not save:
            continue
        saved += append(
            log,
            {
                "kind": "noise",
                "time": now,
                "device": args.device,
                "driver": r.device.driver,
                "antenna": label,
                "rate": row.get("rate"),
                "bias_tee": power,
                "simulated": args.simulate is not None,
                **{
                    k: row[k]
                    for k in ("band", "gain", "floor_db", "peak_db", "signals", "clip_pct")
                },
                "suggested_gain": row.get("suggested_gain"),
            },
        )
    out.write("\n".join(lines) + "\n")
    if save:
        if saved != len(rows):
            out.write(f"Saved {saved} of {len(rows)} readings. Check write access to {log}.\n")
            return 1
        out.write(f"Saved {saved} readings for {label!r} to {log}.\n")
        out.write("Measure the other antennas the same way, then `sdrbox calibrate antennas`.\n")
    return 0


def antennas_markdown(ranks: Sequence[dict]) -> str:
    if not ranks:
        return "No band has two antennas measured on the same radio yet.\n"
    lines = []
    for g in ranks:
        band = f"{format_hz(g['band'][0])}-{format_hz(g['band'][1])}"
        rate = f" at {g['rate'] / 1e6:g} MS/s" if g.get("rate") else ""
        mode = " (simulated)" if g.get("simulated") else ""
        if g.get("bias_tee") is not None:
            mode += " · bias tee " + ("on" if g["bias_tee"] else "off")
        lines += [
            f"**{band}** on {g['device']} at {g['gain']:g} dB{rate}{mode}",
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
    except (cfg.ConfigError, ValueError, yaml.YAMLError, OSError) as exc:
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
    nz.add_argument("device", nargs="?", help="configured radio name (omit to list choices)")
    nz.add_argument(
        "--antenna", help="label for saved readings, e.g. roof-dipole (omit for preview)"
    )
    nz.add_argument("--bands", default=DEFAULT_BANDS)
    nz.add_argument("--gains", help="comma-separated gains in dB (default depends on radio)")
    nz.add_argument("--rate", help="sample rate, e.g. 2.5M for an Airspy R2 or 3M for a Mini")
    for measure in (pp, nz):
        measure.add_argument(
            "--bias-tee",
            action=argparse.BooleanOptionalAction,
            help="override antenna DC on one named radio (default from stations file). "
            "Use --bias-tee only with a DC-safe load. Power may stay on after capture.",
        )
    an = csub.add_parser("antennas", help="rank the measured antennas per band")
    an.add_argument("--json", action="store_true")
    rp = csub.add_parser("report", help="calibration report in Markdown")
    rp.add_argument("--out", help="write to this file instead of the screen")
    for sp in (pp, lg, nz, an, rp):
        sp.set_defaults(func=cmd_calibrate)


# ---------------------------------------------------------------- dashboard/API


def _capture_error(output: str) -> str | None:
    """Give actionable messages without echoing raw driver errors to the browser."""
    if "Could not query Airspy" in output:
        return (
            "Cannot open the Airspy to check rates. Free it in OpenWebRX+ or other apps, "
            "check USB permissions and the SoapyAirspy driver, then rescan USB."
        )
    if "no DAB ensemble found" in output:
        return (
            "No DAB ensemble detected. Check the Band III antenna and try a known local channel. "
            "A SpyVerter R2 needs power off for VHF pass-through."
        )
    if "Airspy DAB requires SciPy" in output or "No module named 'scipy'" in output:
        return "Install SciPy for Airspy DAB or choose a known carrier."
    if any(
        reason in output
        for reason in (
            "Airspy DAB needs",
            "Airspy driver did not advertise",
        )
    ):
        return "Airspy did not advertise 2.5 or 3 MS/s. Check the driver or use a carrier."
    if "discontinuous DAB" in output:
        return "DAB samples dropped. Check USB load and sample rate."
    if "did not confirm the DAB sample rate" in output:
        return "The radio did not confirm the capture rate. Choose a carrier."
    return None


async def _capture(request, argv: list[str]) -> dict:
    """Run the same receive-only helper as the CLI, retaining the lease until reaped."""
    from fastapi import HTTPException

    # Supply PYTHONPATH directly, including on Windows where "env" is absent.
    try:
        proc = subprocess.Popen(
            argv[2:],
            env={**os.environ, "PYTHONPATH": argv[1].removeprefix("PYTHONPATH=")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **oscompat.GROUP,
        )
    except OSError:
        raise HTTPException(503, "Cannot start the sdrdsp interpreter.") from None

    def stop():
        if proc.poll() is None:
            try:
                oscompat.signal_group(proc.pid, oscompat.SIGKILL)
            except OSError:
                proc.kill()

    task = asyncio.create_task(
        asyncio.to_thread(
            bounded_communicate,
            proc,
            CAPTURE_TIMEOUT,
            stdout_limit=64 * 1024,
            stderr_limit=64 * 1024,
            stop=stop,
        )
    )
    try:
        while not task.done():
            await asyncio.wait([task], timeout=0.25)
            if await request.is_disconnected():
                raise HTTPException(409, "Calibration cancelled.")
    finally:
        if not task.done():
            stop()
            await asyncio.shield(task)
    result = task.result()
    if result.timed_out:
        raise HTTPException(504, "Calibration timed out. Try a single DAB channel.")
    if result.error:
        raise HTTPException(502, "Calibration helper exceeded its output budget or a pipe failed.")
    if result.returncode:
        if reason := _capture_error(result.stderr):
            raise HTTPException(422, reason)
        if "No module named" in result.stderr:
            raise HTTPException(503, "Install sdrdsp and the radio driver on this box.")
        raise HTTPException(422, "Check the antenna, channel, sample rate and radio availability.")
    return _json_line(result.stdout, "calibration" if argv[5] == "calibrate" else "bench") or {}


def _measurement(
    resolved: cfg.Resolved, data: dict, *, dab: str, carrier: int | None, simulated: bool = False
) -> dict:
    """Keep only checked scalar data, never raw helper output, in history or the UI."""

    def number(key):
        value = data.get(key)
        if type(value) not in (int, float) or not -1e10 < value < 1e10:
            raise ValueError("No reliable clock measurement. Check signal strength and reference.")
        return value

    if not dab:
        if data.get("rate_configured") is None:
            raise ValueError("No sample rate readback. Check the driver and sdrdsp version.")
        if (
            number("rate") <= 0
            or abs(number("rate_configured") - number("rate")) > 1
            or abs(number("rate_error_pct")) > bench.RATE_FAIL_PCT
        ):
            raise ValueError(
                "Sample rate mismatch. Check the radio's supported rates and USB load."
            )
    if dab and data.get("ppm") is None:
        raise ValueError(
            "No reliable DAB signal. Check the Band III antenna and try another channel."
        )
    ppm = number("ppm")
    if abs(ppm) > 200:
        raise ValueError("Implausible clock offset. Check the reference frequency.")
    if dab:
        ref = data.get("channel")
        if (dab == "scan" and ref not in DAB_CHANNELS) or (dab != "scan" and ref != dab):
            raise ValueError("The DAB channel did not match the request.")
        if data.get("ppm_carrier") is None:
            raise ValueError("DAB timing alone cannot confirm the clock offset.")
        keys = ("quality", "frames", "ppm_timing", "ppm_timing_err", "ppm_carrier")
        detail = {k: number(k) for k in keys}
        if resolved.device.driver == "airspy" and not simulated:
            if data.get("capture_rate") not in (2_500_000, 3_000_000):
                raise ValueError("Unconfirmed Airspy DAB rate. Update sdrbox and sdrdsp together.")
            detail["capture_rate"] = data["capture_rate"]
        if not 0.15 <= detail["quality"] <= 1 or detail["frames"] < 4:
            raise ValueError("Weak or short DAB signal. Try a different ensemble.")
        if (
            data.get("agree") is not True
            or not 0 <= detail["ppm_timing_err"] <= 0.2
            or abs(ppm - detail["ppm_timing"]) > max(0.201, 3 * detail["ppm_timing_err"] + 0.003)
            or ppm != detail["ppm_carrier"]
        ):
            raise ValueError("DAB timing and carrier disagree or timing is too uncertain.")
        detail["agree"] = True
    else:
        ref = carrier
        detail = {"carrier_snr_db": number("carrier_snr_db"), "capture_rate": number("rate")}
        if (
            number("carrier") != carrier
            or detail["carrier_snr_db"] < 10
            or abs(number("carrier_offset_hz")) <= 1_000
        ):
            raise ValueError("No clear carrier on this frequency. Check the reference and antenna.")
        if any(data.get(k) != 0 for k in ("errors", "overflows", "timeouts")):
            raise ValueError("Carrier capture interrupted. Check USB load.")
    return {
        "kind": "ppm",
        "time": round(time.time(), 1),
        "device": resolved.spec.name,
        "driver": resolved.device.driver,
        "method": "dab" if dab else "carrier",
        "reference": ref,
        "ppm": round(ppm, 3),
        "detail": detail,
    }


def _direct_sampling(r: cfg.Resolved) -> bool:
    return r.device.driver == "rtlsdr" and str(r.spec.options.get("direct_samp")) in ("1", "2")


def _dab_supported(r: cfg.Resolved) -> bool:
    if r.device.driver == "bladerf" and str(r.spec.options.get("xb200", "disabled")).lower() in (
        "",
        "disabled",
        "bypass",
    ):
        return False
    return r.device.driver in ("airspy", "rtlsdr", "bladerf", "hackrf") and not _direct_sampling(r)


def _reference(r: cfg.Resolved, body: dict) -> tuple[str, int | None, int]:
    seconds = body.get("seconds", 2)
    if type(seconds) is not int or seconds not in (2, 5):
        raise ValueError("Choose a 2 or 5 second capture.")
    if body.get("method") == "dab":
        if not _dab_supported(r):
            raise ValueError("This configuration cannot receive Band III. Choose a carrier.")
        channel = body.get("channel")
        if channel != "scan" and channel not in DAB_CHANNELS:
            raise ValueError("Choose a Band III DAB channel or scan.")
        return channel, None, seconds
    value = body.get("carrier")
    if body.get("method") != "carrier" or not isinstance(value, str) or len(value) > 24:
        raise ValueError("Choose a DAB channel or a known carrier.")
    try:
        carrier = parse_freq(value)
    except (ValueError, OverflowError):
        raise ValueError("Enter a carrier frequency, for example 145M.") from None
    _check_carrier(r, carrier)
    return "", carrier, seconds


def _check_carrier(r: cfg.Resolved, carrier: float) -> None:
    if r.device.driver not in bench.RANGE:
        raise ValueError("Unsupported receiver for carrier calibration.")
    lo, hi = bench.RANGE[r.device.driver]
    if _direct_sampling(r):
        lo, hi = 500e3, 28.8e6
    elif r.device.driver == "bladerf" and _dab_supported(r):
        lo = 60e3
    if not lo <= carrier - _carrier_offset(carrier) < carrier <= hi:
        raise ValueError(
            f"Choose a reference between {format_hz(lo + 100e3)} and {format_hz(hi)} "
            "to allow at least 100 kHz tuning offset."
        )


def _demo_reading(r: cfg.Resolved, dab: str, carrier: int | None, seconds: int) -> dict:
    # A deterministic demonstration, including on a controller without sdrdsp.
    ppm = 0.01 if r.spec.clock == "external" else (sum(map(ord, r.spec.name)) % 40 - 20) / 10
    if dab:
        return {
            "ppm": ppm,
            "channel": "12C" if dab == "scan" else dab,
            "quality": 0.96,
            "frames": int(seconds / 0.096) - 1,
            "ppm_timing": ppm,
            "ppm_timing_err": 0.015,
            "ppm_carrier": ppm,
            "agree": True,
        }
    return {
        "ppm": ppm,
        "carrier": carrier,
        "rate": 2.4e6,
        "rate_configured": 2.4e6,
        "rate_error_pct": 0,
        "carrier_offset_hz": _carrier_offset(carrier),
        "carrier_snr_db": 30,
        "errors": 0,
        "overflows": 0,
        "timeouts": 0,
    }


def _portable_history(entries: list[dict]) -> list[dict]:
    """Export clocks without hardware selectors, raw tool output or apply receipts."""
    fields = (
        "kind",
        "time",
        "device",
        "driver",
        "method",
        "reference",
        "ppm",
        "simulated",
        "bias_tee",
    )
    detail_fields = (
        "capture_rate",
        "frames",
        "quality",
        "agree",
        "ppm_timing",
        "ppm_timing_err",
        "ppm_carrier",
        "carrier_snr_db",
        "sigma_ppm",
    )
    measurements = []
    for point in entries:
        if point.get("kind") != "ppm" or point.get("method") not in ("dab", "carrier", "gps"):
            continue
        report = {}
        for key in fields:
            value = point.get(key)
            if isinstance(value, str):
                report[key] = value[:80]
            elif isinstance(value, (int, float)) and abs(value) < 1e11:
                report[key] = value
        details = point.get("detail")
        if isinstance(details, dict):
            report["detail"] = {
                k: details[k]
                for k in detail_fields
                if isinstance(details.get(k), (int, float)) and abs(details[k]) < 1e9
            }
        if {"device", "ppm", "time"} <= report.keys():
            measurements.append(report)
    return measurements


def make_extension(args, config, manager):
    from .extensions import Extension

    log = Path(getattr(args, "calibration_log", None) or DEFAULT_LOG)

    stations = None
    if getattr(args, "allow_edit", False) and getattr(args, "config", None):
        stations = StationsFile(Path(args.config), getattr(args, "backup_dir", None))
    simulated = manager is not None and (
        getattr(getattr(manager, "settings", None), "demo", False)
        or isinstance(getattr(manager, "backend", None), SimulatedBackend)
    )
    busy = threading.Lock()
    pending: dict[str, tuple[str, float, cfg.Resolved, dict]] = {}
    identity_key = secrets.token_bytes(32)

    def in_use(dev) -> bool:
        return not simulated and bool(
            dev.get("in_use")
            or manager.supervisor.active_on(dev.key)
            or manager.leases.holder(dev.key)
        )

    def receiver_id(r: cfg.Resolved) -> str:
        # Bind DC confirmation to a radio and its configuration. A driver-only
        # match can point at a different physical receiver after USB hotplug.
        key = repr((r.spec.name, r.device.key, r.spec.bias_tee, r.spec.upconverter))
        return hmac.digest(identity_key, key.encode(), "sha256").hex()

    def allow_power(r: cfg.Resolved) -> bool:
        return bool(r.spec.bias_tee) or simulated or stations is not None

    class Calibration(Extension):
        name = "calibration"
        script = "calibration.js"
        page = "spectrum"
        _cache = (None, [])
        _reading = threading.Lock()

        def entries(self) -> list[dict]:
            """Bound the dashboard working set, leaving the full log for CLI reports."""
            with self._reading:
                try:
                    stat = log.stat()
                    stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
                    if stamp != self._cache[0]:
                        self._cache = (stamp, read(log, recent=True))
                except OSError:
                    return []
                return self._cache[1]

        def routes(self, app):
            from fastapi import HTTPException, Request

            @app.get("/api/calibration")
            def calibration():
                entries = self.entries()
                overview = {"clocks": drift(entries), "antennas": ranking(entries)}
                if manager is not None:
                    overview.update(
                        simulated=simulated,
                        channels=DAB_CHANNELS,
                        radios=[
                            {
                                "device": name,
                                "ppm": r.spec.ppm,
                                "clock": r.spec.clock,
                                "driver": r.device.driver,
                                "busy": in_use(r.device),
                                "receiver_id": receiver_id(r),
                                "bias": bool(r.spec.bias_tee),
                                "bias_control": biastee.controllable(
                                    r.device.driver, r.device, r.spec, manager.config
                                ),
                                "allow_power": allow_power(r),
                                "volts": biastee.support(r.device.driver).volts,
                                "spyverter": r.device.driver == "airspy"
                                and r.spec.upconverter == cfg.UPCONVERTERS["spyverter"],
                                "dab": _dab_supported(r),
                            }
                            for name, r in getattr(manager, "resolved", {}).items()
                            if r.device
                            and not r.device.remote
                            and r.device.driver in bench.RANGE
                            and _identifiable(r.device)
                        ],
                    )
                return overview

            @app.get("/api/calibration/history.json")
            def history():
                from fastapi.responses import JSONResponse

                measurements = _portable_history(self.entries())
                return JSONResponse(
                    {"measurements": measurements},
                    headers={
                        "Content-Disposition": 'attachment; filename="calibration.json"',
                        "Cache-Control": "no-store",
                    },
                )

            def idle_radio(body):
                name = body.get("device")
                r = getattr(manager, "resolved", {}).get(name) if isinstance(name, str) else None
                if (
                    not r
                    or not r.device
                    or r.device.remote
                    or not _identifiable(r.device)
                    or r.device.driver not in bench.RANGE
                ):
                    raise HTTPException(422, "Choose a connected local radio with a serial number.")
                if in_use(r.device):
                    raise HTTPException(409, "The radio is busy. Free it before calibrating.")
                return r

            async def measure(request: Request, body: dict):
                if not busy.acquire(blocking=False):
                    raise HTTPException(409, "A calibration is already in progress.")
                try:
                    r = idle_radio(body)
                    name = r.spec.name
                    dab, carrier, seconds = _reference(r, body)
                    bias = body.get("bias_tee")
                    _radio_settings(manager.config, r, bias)
                    power = _bias_state(r, bias)
                    if power and not allow_power(r):
                        raise HTTPException(
                            403, "Powering this antenna port requires --allow-edit."
                        )
                    if (power or "receiver_id" in body) and body.get("receiver_id") != receiver_id(
                        r
                    ):
                        raise ValueError(
                            "Radio changed. Refresh the panel and check antenna power."
                        )
                    if power and body.get("confirm_dc") is not True:
                        raise ValueError("Confirm that the connected equipment accepts DC power.")
                    pending.pop(name, None)
                    if simulated:
                        data = _demo_reading(r, dab, carrier, seconds)
                    else:
                        plans, skipped = ppm_plans(
                            manager.config,
                            {name: r},
                            [name],
                            dab=dab,
                            carrier=carrier,
                            seconds=seconds,
                            simulate=False,
                            bias=bias,
                            sdrdsp_dir=manager.settings.sdrdsp_dir,
                            python=manager.settings.sdrdsp_python,
                        )
                        if not plans:
                            raise ValueError(skipped[0])
                        key = r.device.key
                        manager.leases.acquire(key, OWNER)
                        try:
                            data = await _capture(request, plans[0].argv)
                        finally:
                            manager.leases.release(key, OWNER)
                    reading = _measurement(r, data, dab=dab, carrier=carrier, simulated=simulated)
                    reading["bias_tee"] = power
                    why = None
                    lock_warning = (
                        r.spec.clock == "external" and abs(reading["ppm"]) > bench.LOCKED_PPM_FAIL
                    )
                    if simulated:
                        why = "Simulation only. No reading logged or applied."
                    elif lock_warning:
                        why = (
                            "External clock. No reading logged. "
                            + judge_ppm(name, r.spec, reading["ppm"])[1]
                        )
                    elif not append(log, reading, limit=MAX_LOG_BYTES):
                        raise HTTPException(
                            507,
                            "Could not log calibration. Check permissions and archive logs over 8 MiB.",
                        )
                    elif r.spec.clock == "external":
                        why = "Saved in history. External clock. Keep ppm at zero."
                    elif stations is None:
                        why = "Saved in history. Applying this to the radio requires --allow-edit."
                    elif stations.writable():
                        why = (
                            "Saved in history. The stations file or its backup folder is read-only."
                        )
                    elif reading["ppm"] == r.spec.ppm:
                        why = "Saved in history. This correction is already configured."
                    result = {
                        **reading,
                        "simulated": simulated,
                        "reason": why,
                        "lock_warning": lock_warning,
                    }
                    if not why:
                        if len(pending) >= MAX_PENDING:
                            pending.pop(next(iter(pending)))
                        receipt = secrets.token_hex(16)
                        pending[name] = (receipt, time.monotonic(), r, reading)
                        result["receipt"] = receipt
                    return result
                except DeviceBusy:
                    raise HTTPException(409, "Radio already in use.") from None
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
                finally:
                    busy.release()

            # FastAPI needs the locally imported Request at route registration.
            measure.__annotations__["request"] = Request
            app.post("/api/calibration/measure")(measure)

            @app.post("/api/calibration/apply")
            def apply(body: dict):
                if not busy.acquire(blocking=False):
                    raise HTTPException(409, "A calibration is already in progress.")
                try:
                    if simulated or stations is None:
                        raise HTTPException(403, "Saving needs a real radio and --allow-edit.")
                    r = idle_radio(body)
                    name = r.spec.name
                    sample = pending.get(name)
                    if not sample or sample[0] != body.get("receipt"):
                        raise HTTPException(
                            409, "This measurement was replaced or expired. Measure again."
                        )
                    _, when, old, reading = sample
                    manager.refresh()
                    r = idle_radio(body)
                    if (
                        time.monotonic() - when > APPLY_SECONDS
                        or r.device.key != old.device.key
                        or r.spec != old.spec
                    ):
                        raise HTTPException(
                            409, "Measurement expired or radio changed. Measure again."
                        )
                    # Never trust a correction supplied by a browser or imported log.
                    saved = stations.set_device_ppm(name, reading["ppm"], expected_spec=r.spec)
                    del pending[name]
                    manager.reload(saved.config)
                    return {"device": name, "ppm": saved.config.devices[name].ppm}
                except (EditError, yaml.YAMLError, OSError) as exc:
                    raise HTTPException(
                        422,
                        str(exc)
                        if isinstance(exc, EditError)
                        else "Check the stations file and backup folder.",
                    ) from None
                finally:
                    busy.release()

        def status(self):
            stats = drift(self.entries())
            return {d: s["latest"] for d, s in stats.items()} or None

    return Calibration()


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--calibration-log", default=str(DEFAULT_LOG), help="calibration log for the dashboard"
    )
