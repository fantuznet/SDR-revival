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
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import subprocess
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import bench, biastee, clockproof, oscompat, qualification, sdrdsp_jobs
from . import config as cfg
from .editor import EditError, StationsFile
from .gainmodel import stored_stages
from .inventory import SimulatedBackend
from .leases import DeviceBusy
from .paths import native
from .processio import bounded_communicate
from .units import format_hz, parse_freq

service_log = logging.getLogger(__name__)

DEFAULT_LOG = native("/var/lib/sdrbox/calibration/log.jsonl")
DEFAULT_BANDS = "88M:108M,144M:146M,430M:440M"
DAB_CHANNELS = [
    f"{n}{letter}"
    for n in range(5, 14)
    for letter in ("ABCDEF" if n == 13 else "ANBCD" if n >= 10 else "ABCD")
]
OWNER = "clock calibration"
MAX_LOG_BYTES = 8 * 1024 * 1024
MAX_LOG_ROW_BYTES = 64 * 1024  # firmware --from-log reads one JSON record at a time
VIEW_BYTES = 1024 * 1024
VIEW_LINES = 2048
MAX_PENDING = 16
APPLY_SECONDS = 30 * 60
DAB_TIMING_PPM = 0.2  # a DAB+ result with a larger timing error is not used
DAB_PRECISE_PPM = 0.02  # below this the timing is right, and a carrier that differs is not
MIXER_RESTORED = (
    "This HackRF tuned beside every frequency: a setting of its mixer was lost. "
    "It is written again and the radio tunes right now."
)


class BesideError(ValueError):
    """The clock is right, the radio does not tune where it should. Not a matter of reception."""


NO_DAB = "No reliable DAB signal. Check the Band III antenna and try another channel."
CAPTURE_TIMEOUT = 90
REFERENCE_HZ = 10e6  # a 10 MHz clock leaves tones on its multiples
REFERENCE_PPM = 50  # how far off a radio's own crystal may show such a tone
NOISE_OWNER = "noise calibration"
SWEEP_BODY_BYTES = 4096
SWEEP_BODY_SECONDS = 5
SWEEP_BANDS = 8
SWEEP_GAINS = 8
SWEEP_CAPTURES = 128
SWEEP_SAMPLES = 64 * 1024 * 1024
SWEEP_DWELL = 0.1
SWEEP_BINS = 1024
SWEEP_GAIN_RANGE = {"rtlsdr": (0, 49.6), "airspy": (0, 21), "hackrf": (0, 102), "bladerf": (-6, 60)}
MIN_GAIN, MAX_GAIN = -6.0, 102.0  # dB, over all radios; the driver limits its own
REPORT_SLOTS = 2
REPORT_BYTES = 2 * VIEW_BYTES
REPORT_RADIOS = 256
MAX_RADIO_LABEL = 256
NOISE_LEVELS = ("floor_dbfs_hz", "peak_dbfs", "bins", "enbw_bins")
BIAS_ERROR = (
    "The driver could not set antenna power. The port may still be powered. "
    "Verify DC is off before reconnecting equipment."
)


# --------------------------------------------------------------------- the log


def append(log: Path, entry: dict, *, limit: int | None = None) -> bool:
    return _append_batch(log, [entry], limit=limit)


def _append_batch(log: Path, entries: Sequence[dict], *, limit: int | None) -> bool:
    """Check the whole sweep against the log budget before writing any row."""
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        record = b"".join(
            (json.dumps(entry, sort_keys=True, allow_nan=False) + "\n").encode()
            for entry in entries
        )
        with open(log, "ab") as fh:
            if limit is not None and fh.tell() + len(record) > limit:
                return False
            fh.write(record)
        return True
    except (ValueError, OSError):
        return False


def append_miss(log: Path, reading: dict, *, limit: int | None = None) -> bool:
    """Keep a result that an external reference should not give.

    It is no correction, so it stays out of the clock history and of
    --from-log, but the clock panel must not go on showing an older match."""
    return append(log, {**reading, "kind": clockproof.MISS}, limit=limit)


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


def clock_points(entries: Sequence[dict]) -> Iterator[tuple[str, float, float, dict]]:
    """(radio, time, ppm, entry) of every usable clock measurement."""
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
        detail = e.get("detail")
        error = detail.get("ppm_timing_err") if isinstance(detail, dict) else None
        if type(error) in (float, int) and error > DAB_TIMING_PPM:
            continue  # kept by an older version, which did not check it
        yield dev, t, ppm, e


def drift(entries: Sequence[dict]) -> dict[str, dict]:
    """Per radio: latest ppm, spread, and drift in ppm per day (least squares)."""
    by_dev: dict[str, list[tuple[float, float]]] = {}
    latest = {}
    for dev, t, ppm, e in clock_points(entries):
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


def _number(value, low: float, high: float) -> bool:
    return type(value) in (float, int) and low <= value <= high


def _label(text, maximum: int = 100) -> bool:
    return isinstance(text, str) and 0 < len(text) <= maximum and text.isprintable()


def _valid_noise(row: dict) -> bool:
    """Validate before sorting, grouping or rendering helper and historic data."""
    band = row.get("band")
    return (
        isinstance(band, list)
        and len(band) == 2
        and all(_number(f, 0, 6e9) for f in band)
        and band[0] < band[1]
        and _number(row.get("gain"), -120, 120)
        and _number(row.get("floor_db"), -500, 100)
        and _number(row.get("peak_db"), row["floor_db"], 100)
        and _number(row.get("clip_pct"), 0, 100)
        and type(row.get("signals")) is int
        and 0 <= row["signals"] <= 1024 * 1024
        and (row.get("suggested_gain") is None or _number(row["suggested_gain"], -120, 120))
        and (row.get("gain_stages") is None or stored_stages(row["gain_stages"]) is not None)
        and (row.get("rate") is None or _number(row["rate"], 1, 100e6))
        and (row.get("bias_tee") is None or isinstance(row["bias_tee"], bool))
        and isinstance(row.get("simulated", False), bool)
        and (
            not any(k in row for k in NOISE_LEVELS)
            or (
                _number(row.get("floor_dbfs_hz"), -500, 100)
                and _number(row.get("peak_dbfs"), -500, 100)
                and row.get("bins") == SWEEP_BINS
                and _number(row.get("enbw_bins"), 1, 2)
            )
        )
    )


def _logged_noise(entries: Sequence[dict]):
    for e in entries:
        if (
            e.get("kind") == "noise"
            and _label(e.get("device"), MAX_RADIO_LABEL)
            and _label(e.get("antenna"))
            and _valid_noise(e)
        ):
            yield e


def ranking(entries: Sequence[dict]) -> list[dict]:
    """Antennas per band and radio, best first.

    Compared at the same radio and gain (the highest gain every antenna was
    measured at without clipping): more signals over the floor ranks first,
    then the higher strongest signal over the floor. A lower floor with
    fewer signals is a quiet antenna, not a good one.
    """
    groups: dict[tuple, dict[str, dict[float, dict]]] = {}
    for e in _logged_noise(entries):
        # Older logs omit rate or power. Keep those apart from known settings.
        rate = e.get("rate") or 0
        bias = e.get("bias_tee")
        power = int(bias) if isinstance(bias, bool) else -1
        # So does an Airspy gain from before it was a step of the preset.
        steps = bool(e.get("gain_stages"))
        key = (e["device"], tuple(e["band"]), rate, bool(e.get("simulated")), power, steps)
        groups.setdefault(key, {}).setdefault(e["antenna"], {})[float(e["gain"])] = e
    out = []
    for (dev, band, rate, simulated, power, _steps), ants in sorted(groups.items()):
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
                    "floor_dbfs_hz": e.get("floor_dbfs_hz"),
                    "peak_dbfs": e.get("peak_dbfs"),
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


def _radio_settings(config: cfg.Config, r: cfg.Resolved, bias: bool | None) -> dict[str, str]:
    """Apply a single-receiver override, never infer DC needs from signal quality."""
    dev = r.device
    if dev.remote or not dev.selectable_by_serial or dev.get("in_use"):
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


def _power_failed(output: str) -> bool:
    # SoapyHackRF can log this at INFO, cache the requested state and return
    # success. The CLI merges stderr with JSON rows containing user labels.
    return any(
        "Failed to apply antenna bias voltage" in line
        for line in output.splitlines()
        if not line.lstrip().startswith("{")
    )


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
    gain: float | None = None,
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
    if gain is not None and not (math.isfinite(gain) and MIN_GAIN <= gain <= MAX_GAIN):
        raise ValueError(f"give a gain between {MIN_GAIN:g} and {MAX_GAIN:g} dB")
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
        if gain is not None:
            argv += ["--gain", f"{gain:g}"]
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


def _tone_reason(data: dict) -> str:
    """Why a channel without a DAB result holds a steady tone, or nothing."""
    hz = data.get("tone_hz")
    known = type(hz) in (int, float) and 0 < hz < 1e10
    if data.get("tone") is not True and not known:
        return ""
    reason = "A steady tone covers this channel."
    if known:
        reason = f"No DAB+ here, only a steady tone at {hz / 1e6:.3f} MHz."
        multiple = round(hz / REFERENCE_HZ) * REFERENCE_HZ
        if multiple and abs(hz - multiple) <= multiple * REFERENCE_PPM * 1e-6:
            reason += " A connected 10 MHz reference clock can cause it, at multiples of 10 MHz."
    return reason + " Try another channel."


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


def airspy_id(serial: str) -> str | None:
    """Match full numeric serials even when SoapyAirspy omits leading zeros."""
    if not re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{1,16}", serial) or not int(serial, 16):
        return None
    return hashlib.sha256(f"airspy:{int(serial, 16):016x}".encode()).hexdigest()


def _airspy_log_fields(r: cfg.Resolved, data: dict, started: float, manager=None) -> dict:
    """Private context for firmware --from-log. Never probe while capturing.

    The helper echoes the requested selector. An independent idle observation
    is needed to say which clock the R2 used before the measurement.
    """
    from . import clockref

    dev = r.device
    fields = {"expected_clock": r.spec.clock, "simulated": False}
    if (
        dev.remote
        or dev.get("node")
        or not dev.selectable_by_serial
        or data.get("device") != f"airspy:serial={dev.serial}"
        or data.get("driver", "airspy") != "airspy"
        or data.get("simulated", False) is not False
    ):
        return fields
    identity = airspy_id(dev.serial)
    if not identity:
        return fields
    fields["airspy_id"] = identity
    if manager is None:
        key = "airspy:" + clockref.norm_serial(dev.serial)
        row = clockref.Cache().load().get(key)
        if not row or airspy_id(row["serial"]) != identity:
            return fields
        checked, state, board = row["checked"], row["state"], row["board"]
    else:
        evidence = getattr(manager, "clock_evidence", None)
        probe = evidence()[0].get(r.spec.name) if evidence else None
        if not probe or probe[0] != dev:
            return fields
        _, checked, info = probe
        state, board = info.get("source"), info.get("board")
    if (
        board == "Airspy R0/R2"
        and state in ("crystal", "present", "lost", "external")
        and type(checked) in (float, int)
        and 0 < checked <= started
        and time.time() - checked <= clockref.AUTO_MAX_AGE
    ):
        fields.update(clock_state=state, clock_checked=checked)
    return fields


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
        gain=args.gain,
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
    started = time.time()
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
            if _power_failed(o.output):
                raise ValueError(BIAS_ERROR)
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
            if o.driver == "airspy" and args.simulate is None:
                reading.update(_airspy_log_fields(resolved[o.device], data, started))
        except ValueError as exc:
            detail = str(exc)
            channel = data.get("channel") if data else None
            other = data and (_tone_reason(data) or data.get("jumped"))
            other = other or isinstance(exc, BesideError)
            if dab and channel in DAB_CHANNELS and not other:
                retry = 10 if o.driver == "airspy" else 20
                detail += f" Try --dab {channel} --seconds {retry} with a Band III antenna."
            lines.append(f"| {radio} | {method} | - | INCONCLUSIVE | {detail} |")
            worst = 1
            continue
        ppm = reading["ppm"]
        status, detail = judge_ppm(o.device, conf.devices[o.device], ppm)
        if dab:
            detail += (
                f" ({reading['reference']}, timing {reading['detail']['ppm_timing']:+.3f},"
                f" carrier {reading['detail']['ppm_carrier']:+.3f} ppm)"
            )
        if "capture_rate" in reading["detail"]:
            detail += f", {reading['detail']['capture_rate'] / 1e6:g} MS/s"
        if reading["detail"].get("mixer_restored"):
            detail += f". {MIXER_RESTORED}"
        if o.device in previous:
            detail += f"; last {previous[o.device]['latest']:+.2f}"
        lines.append(f"| {radio} | {method} | {ppm:+.3f} | {status} | {detail} |")
        if status == "FAIL":
            # A reference mismatch is diagnostic, never a correction for --from-log.
            worst = 1
            if args.simulate is None or log != DEFAULT_LOG:
                reading["simulated"] = args.simulate is not None
                append_miss(log, reading)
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


def _noise_lines(output: str):
    for line in output.splitlines():
        if line.lstrip().startswith("{"):
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(row, dict) and row.get("event") == "noisemap":
                yield row


def _noise_entry(
    r: cfg.Resolved, row: dict, label: str, power: bool, simulated: bool, now: float
) -> dict:
    # Use the controller's identity and antenna label. Never copy raw selectors.
    return {
        "kind": "noise",
        "time": now,
        "device": r.spec.name,
        "driver": r.device.driver,
        "antenna": label,
        "rate": row.get("rate"),
        "bias_tee": power,
        "simulated": simulated,
        **{k: row[k] for k in ("band", "gain", "floor_db", "peak_db", "signals", "clip_pct")},
        **{k: row[k] for k in NOISE_LEVELS if k in row},
        "suggested_gain": row.get("suggested_gain"),
        **({"adc_limited": True} if row.get("adc_limited") is True else {}),
        **({"gain_stages": row["gain_stages"]} if row.get("gain_stages") else {}),
    }


def _gain_words(entry: dict, gain: float | None) -> str:
    """A gain as people should read it. On an Airspy it is a step of a preset;
    results without stages are from before that, when 15 meant far less. A HackRF's
    are from when the best gain was never tried (issue 645)."""
    if gain is None:
        return "-"
    if entry.get("driver") == "hackrf" and not entry.get("simulated"):
        return f"{gain:g} dB" + ("" if entry.get("gain_stages") else ", old scale: measure again")
    if entry.get("driver") != "airspy" or entry.get("simulated"):
        return f"{gain:g} dB"
    return f"step {gain:g}" if entry.get("gain_stages") else f"{gain:g}, old scale: measure again"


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
    if label is not None and not _label(label):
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
    if _power_failed(output):
        out.write(f"error: {BIAS_ERROR}\n")
        return 1
    rows = list(_noise_lines(output))
    if code or not rows:
        tail = (output.strip().splitlines() or ["no output"])[-1]
        out.write(f"error: noisemap failed (exit {code}): {tail}\n")
        return 1
    if not all(map(_valid_noise, rows)):
        out.write("error: invalid noise measurement. Check the sdrdsp version.\n")
        return 1
    lines = [
        "| Band | Gain | Noise floor | Strongest | Signals | Clipping | Suggested gain |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    now = round(time.time(), 1)
    saved = 0
    for row in rows:
        band = f"{format_hz(row['band'][0])}-{format_hz(row['band'][1])}"
        if "floor_dbfs_hz" in row:
            floor = f"{row['floor_dbfs_hz']} dBFS/Hz"
            peak = f"{row['peak_dbfs']} dBFS"
        else:
            floor = f"{row['floor_db']} dB"
            peak = f"{row['peak_db']} dB"
        stages = row.get("gain_stages")
        gain = f"{row['gain']:g} " + (f"({stages.replace(',', ' ')})" if stages else "dB")
        lines.append(
            f"| {band} | {gain} | {floor} | {peak} | "
            f"{row['signals']} | {row['clip_pct']} % | {row['suggested_gain']} |"
        )
        if not save:
            continue
        saved += append(
            log,
            _noise_entry(r, row, label, power, args.simulate is not None, now),
        )
    out.write("\n".join(lines) + "\n")
    if save:
        if saved != len(rows):
            out.write(f"Saved {saved} of {len(rows)} readings. Check write access to {log}.\n")
            return 1
        out.write(f"Saved {saved} readings for {label!r} to {log}.\n")
        out.write("Measure the other antennas the same way, then `sdrbox calibrate antennas`.\n")
    return 0


def _markdown_label(label: str) -> str:
    """Keep user labels in a single Markdown cell, including in downloaded reports."""
    return "".join(c if c.isalnum() or c in " .-/" else f"&#{ord(c)};" for c in str(label))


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
            f"**{band}** on {_markdown_label(g['device'])} at {g['gain']:g} dB{rate}{mode}",
            "",
            "| Rank | Antenna | Signals | Strongest over floor | Floor per bin | Noise density | Peak tone |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for i, a in enumerate(g["antennas"], 1):
            density = "-" if a.get("floor_dbfs_hz") is None else f"{a['floor_dbfs_hz']} dBFS/Hz"
            peak = "-" if a.get("peak_dbfs") is None else f"{a['peak_dbfs']} dBFS"
            lines.append(
                f"| {i} | {_markdown_label(a['antenna'])} | {a['signals']} | {a['margin_db']} dB | {a['floor_db']} dB | {density} | {peak} |"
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
        f"## Calibration report, {_markdown_label(host)}, {time.strftime('%Y-%m-%d')}",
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
        lines.append(
            f"| {_markdown_label(name)} | {spec.clock} | {spec.ppm:g} | {latest} | {per_day} |"
        )
    lines += ["", "### Antennas", "", antennas_markdown(ranking(entries))]
    noise = list(_logged_noise(entries))
    if noise:
        lines += [
            "### Suggested gains",
            "",
            "| Radio | Antenna | Band | Suggested gain | Rate | Bias tee | Source |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        seen = {}
        for e in noise:
            rate = f"{e['rate'] / 1e6:g} MS/s" if e.get("rate") else "-"
            power = {None: "-", True: "on", False: "off"}[e.get("bias_tee")]
            mode = "simulated" if e.get("simulated") else "receiver"
            key = (e["device"], e["antenna"], tuple(e["band"]), rate, power, mode)
            seen[key] = _gain_words(e, e.get("suggested_gain"))
        for (dev, ant, band, rate, power, mode), g in sorted(seen.items()):
            lines.append(
                f"| {_markdown_label(dev)} | {_markdown_label(ant)} | {format_hz(band[0])}-{format_hz(band[1])} | "
                f"{g} | {rate} | {power} | {mode} |"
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
    pp.add_argument("--gain", type=float, help="dB (default: chosen by sdrdsp)")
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


async def _sweep_body(request) -> dict:
    """Bound even chunked requests while holding the one calibration slot."""
    from fastapi import HTTPException
    from starlette.requests import ClientDisconnect

    payload = bytearray()
    try:
        async with asyncio.timeout(SWEEP_BODY_SECONDS):
            async for chunk in request.stream():
                if len(payload) + len(chunk) > SWEEP_BODY_BYTES:
                    raise HTTPException(413, "Noise sweep request exceeds 4 KiB.")
                payload.extend(chunk)
        body = json.loads(payload)
    except TimeoutError:
        raise HTTPException(408, "Noise sweep request timed out.") from None
    except ClientDisconnect:
        raise HTTPException(409, "Calibration cancelled.") from None
    except (ValueError, RecursionError):
        raise ValueError("Expected a noise sweep request in JSON.") from None
    fields = {
        "device",
        "receiver_id",
        "bias_tee",
        "confirm_dc",
        "antenna",
        "bands",
        "gains",
        "rate",
    }
    if (
        not isinstance(body, dict)
        or body.keys() - fields
        or not _label(body.get("device"), MAX_RADIO_LABEL)
    ):
        raise ValueError("Check the noise sweep settings.")
    return body


def _steps(band, rate):
    # sdrdsp.noisemap centres() uses the middle 80% of the passband.
    return math.ceil((band[1] - band[0]) / (rate * 0.8))


def _default_bands(r: cfg.Resolved) -> str:
    if _direct_sampling(r):
        return "7M:7.3M"
    return "430M:440M" if _tuning_range(r)[0] > 88e6 else DEFAULT_BANDS


def _default_gains(r: cfg.Resolved) -> str:
    # As `sdrdsp noisemap` without --gains.
    gains = {"airspy": "0,5,10,15,20", "hackrf": "0,20,40,48,56,62,68"}
    return gains.get(r.device.driver, "0,10,20,30,40")


@dataclass
class _Sweep:
    bands: list[tuple[int, int]]
    gains: list[float]
    rates: tuple[float, ...]
    label: str

    def argv(self, r, settings, manager) -> list[str]:
        prefix = _prefix(manager.settings.sdrdsp_dir, manager.settings.sdrdsp_python)
        target = f"{r.device.driver}:serial={r.device.serial}"
        bands = ",".join(f"{lo}:{hi}" for lo, hi in self.bands)
        gains = ",".join(map(str, self.gains))
        # The label is local metadata, never a helper argument or power setting.
        argv = [
            *prefix,
            "noisemap",
            target,
            "--bands",
            bands,
            f"--gains={gains}",
            "--dwell",
            str(SWEEP_DWELL),
        ]
        if len(self.rates) == 1:
            argv += ["--rate", str(int(self.rates[0]))]
        for key, value in settings.items():
            argv += ["--setting", f"{key}={value}"]
        return argv

    def readings(self, r, rows, power: bool, simulated: bool) -> list[dict]:
        """Accept only a complete result for this request at one confirmed rate."""
        expected = {(band, gain) for band in self.bands for gain in self.gains}
        invalid = "Incomplete or invalid sweep. Check the sample rate and sdrdsp version."
        if not isinstance(rows, list) or len(rows) != len(expected):
            raise ValueError(invalid)
        now = round(time.time(), 1)
        entries = []
        eligible = {band: [] for band in self.bands}
        for row in rows:
            if not isinstance(row, dict) or not _valid_noise(row):
                raise ValueError(invalid)
            band, gain, rate = tuple(row["band"]), row["gain"], row.get("rate")
            best = row.get("suggested_gain")
            if (
                (band, gain) not in expected
                or rate not in self.rates
                or (entries and entries[0]["rate"] != rate)
                or type(row.get("steps")) is not int
                or row["steps"] != _steps(band, rate)
                or "floor_dbfs_hz" not in row
                or not _number(row.get("top_dbfs"), -500, 100)
                or row["signals"] > row["steps"] * row["bins"] // 2
                or "suggested_gain" not in row
                or (best is not None and best not in self.gains)
            ):
                raise ValueError(invalid)
            expected.remove((band, gain))
            if row["clip_pct"] < 0.01 and row["top_dbfs"] < -1:
                eligible[band].append(gain)
            entries.append(_noise_entry(r, row, self.label, power, simulated, now))
        for row in entries:
            if row["suggested_gain"] != max(eligible[tuple(row["band"])], default=None):
                raise ValueError(invalid)
        return entries

    def demo(self) -> list[dict]:
        # Deterministic example without opening a radio or requiring sdrdsp.
        rate = self.rates[0]
        enbw = 1.5 * SWEEP_BINS / (SWEEP_BINS - 1)
        rows = []
        for band in self.bands:
            best = max((g for g in self.gains if g < 44), default=None)
            for gain in self.gains:
                floor = -100 + min(gain, 44) * 0.7
                peak = min(-50 + gain, -2)
                rows.append(
                    {
                        "band": list(band),
                        "rate": rate,
                        "steps": _steps(band, rate),
                        "gain": gain,
                        "floor_db": round(floor, 1),
                        "peak_db": peak,
                        "bins": SWEEP_BINS,
                        "enbw_bins": enbw,
                        "floor_dbfs_hz": round(floor - 10 * math.log10(rate / SWEEP_BINS), 1),
                        "peak_dbfs": round(peak + 10 * math.log10(enbw), 1),
                        "signals": 3,
                        "top_dbfs": min(gain - 45, 0),
                        "clip_pct": 0.2 if gain >= 44 else 0,
                        "suggested_gain": best,
                    }
                )
        return rows


def _sweep_plan(r: cfg.Resolved, body: dict) -> _Sweep:
    from .capabilities import CAPS
    from .spectrum import DEFAULT_RATE

    driver = r.device.driver
    label = body.get("antenna", "")
    if label != "" and (not _label(label) or not label.strip()):
        raise ValueError(
            "Enter a printable antenna label of up to 100 characters or leave it blank."
        )
    text = body.get("bands", _default_bands(r))
    if not isinstance(text, str) or len(text) > 512 or text.count(",") >= SWEEP_BANDS:
        raise ValueError(f"Choose up to {SWEEP_BANDS} bands.")
    low, high = _tuning_range(r)
    try:
        bands = []
        for part in text.split(","):
            lo, hi = map(parse_freq, part.split(":"))
            if not low <= lo < hi <= high or (lo, hi) in bands:
                raise ValueError
            bands.append((lo, hi))
    except (ValueError, OverflowError):
        raise ValueError(
            f"Enter distinct start:stop bands from {format_hz(low)} to {format_hz(high)}."
        ) from None
    text = body.get("gains", "")
    if not isinstance(text, str) or len(text) > 128 or text.count(",") >= SWEEP_GAINS:
        raise ValueError(f"Choose up to {SWEEP_GAINS} gains.")
    low, high = SWEEP_GAIN_RANGE[driver]
    try:
        gains = list(map(float, (text or _default_gains(r)).split(",")))
        if len(set(gains)) != len(gains) or not all(low <= g <= high for g in gains):
            raise ValueError
    except ValueError:
        raise ValueError(f"Enter distinct gains between {low:g} and {high:g} dB.") from None
    requested = body.get("rate", "")
    rates = CAPS[driver].rates
    if requested != "":
        try:
            if (
                not isinstance(requested, str)
                or len(requested) > 24
                or (rate := parse_freq(requested)) not in rates
            ):
                raise ValueError
        except (ValueError, OverflowError):
            raise ValueError("Choose a supported sample rate.") from None
        rates = (rate,)
    elif driver != "airspy":
        rates = (DEFAULT_RATE[driver],)
    # An Airspy can choose any advertised native rate. Budget each possibility
    # before even opening it to ask, and verify the actual rate in the result.
    for rate in rates:
        # The helper omits the five central bins and offsets a narrow band
        # by one quarter of its width. Leave at least one usable bin.
        if any((hi - lo) * SWEEP_BINS < 4 * rate for lo, hi in bands):
            raise ValueError("Band too narrow. Widen it or choose a lower sample rate.")
        count = len(gains) * sum(_steps(band, rate) for band in bands)
        if count > SWEEP_CAPTURES or count * int(rate * SWEEP_DWELL) > SWEEP_SAMPLES:
            raise ValueError("Sweep too large. Choose narrower bands, fewer gains or another rate.")
    return _Sweep(bands, gains, rates, label.strip())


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


def _subject(kind: str, body: dict, known) -> str:
    """What failed, for one line in the service log.

    Only names from the stations file and references that parse are repeated.
    The log must not hold text that a browser made up."""
    name = body.get("device")
    text = f"{kind} on {_plain(name)}" if isinstance(name, str) and name in known else kind
    if body.get("method") == "dab" and body.get("channel") in ("scan", *DAB_CHANNELS):
        return f"{text} against DAB+ {body['channel']}"
    carrier = body.get("carrier")
    if body.get("method") == "carrier" and isinstance(carrier, str) and len(carrier) <= 24:
        with suppress(ValueError, OverflowError):
            return f"{text} against {format_hz(parse_freq(carrier))}"
    return text


def _plain(name: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in name[:64])


async def _capture(request, argv: list[str]) -> dict:
    """Run the same receive-only helper as the CLI, retaining the lease until reaped."""
    from anyio import CancelScope
    from fastapi import HTTPException

    if await request.is_disconnected():
        raise HTTPException(409, "Calibration cancelled.")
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
            # An ASGI cancellation scope can keep interrupting each await.
            # Hold both the lease and the calibration slot until the reaper exits.
            with CancelScope(shield=True):
                await asyncio.shield(task)
    result = task.result()
    noise = argv[5] == "noisemap"
    if _power_failed(result.stderr) or _power_failed(result.stdout):
        raise HTTPException(422, BIAS_ERROR)
    if result.timed_out:
        hint = "Try fewer bands and gains." if noise else "Try a single DAB channel."
        raise HTTPException(504, "Calibration timed out. " + hint)
    if result.error:
        raise HTTPException(502, "Calibration helper exceeded its output budget or a pipe failed.")
    if result.returncode:
        if reason := _capture_error(result.stderr):
            raise HTTPException(422, reason)
        if "No module named" in result.stderr:
            raise HTTPException(503, "Install sdrdsp and the radio driver on this box.")
        if noise:
            raise HTTPException(422, "Sweep failed. Check band width, receiver rate and USB load.")
        raise HTTPException(422, "Check the antenna, channel, sample rate and radio availability.")
    if noise:
        return {"rows": list(_noise_lines(result.stdout))}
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
        if reason := _tone_reason(data):
            raise ValueError(reason)
        if data.get("jumped"):
            raise ValueError(
                "Several transmitters take turns on this channel. Try another channel."
            )
        raise ValueError(NO_DAB)
    ppm = number("ppm")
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
        if detail["ppm_timing_err"] > 1:
            raise ValueError(NO_DAB)  # frames at random places: a tone or noise
        if (
            data.get("agree") is not True
            or not 0 <= detail["ppm_timing_err"] <= DAB_TIMING_PPM
            or abs(ppm - detail["ppm_timing"]) > max(0.201, 3 * detail["ppm_timing_err"] + 0.003)
            or ppm not in (detail["ppm_timing"], detail["ppm_carrier"])
        ):
            timing, error = detail["ppm_timing"], detail["ppm_timing_err"]
            seen = f"On {ref} the timing gives {timing:+.2f} ppm"
            other = f"the carrier {detail['ppm_carrier']:+.2f} ppm"
            if data.get("agree") is False and 0 <= error <= DAB_PRECISE_PPM:
                raise BesideError(
                    f"{seen} and {other}. The clock follows the timing, so the radio tunes beside "
                    "its frequency. Unplug the radio, plug it in again and repeat."
                )
            raise ValueError(
                f"{seen} ± {error:.2f} and {other}. They disagree or the timing is too uncertain."
            )
        detail["agree"] = True
        if data.get("mixer_restored") is True:
            detail["mixer_restored"] = True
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
    # Last: only a signal that passed the checks says anything about the clock.
    if abs(ppm) > 200:
        raise ValueError("Implausible clock offset. Check the reference frequency.")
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
    if r.device.driver == "bladerf" and cfg.xb200_filter(r.spec.options) == "disabled":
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


def _tuning_range(r: cfg.Resolved) -> tuple[float, float]:
    if r.device.driver not in bench.RANGE:
        raise ValueError("Unsupported receiver for carrier calibration.")
    lo, hi = bench.RANGE[r.device.driver]
    if _direct_sampling(r):
        lo, hi = 500e3, 28.8e6
    elif r.device.driver == "bladerf" and _dab_supported(r):
        lo = 60e3
    return lo, hi


def _check_carrier(r: cfg.Resolved, carrier: float) -> None:
    lo, hi = _tuning_range(r)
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

        def attach(self, manager) -> None:
            if manager is not None:
                manager.calibration_entries = self.entries  # for the clock panel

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
            from anyio import to_thread
            from fastapi import HTTPException, Request

            from .capabilities import CAPS
            from .web import ClientBudget, FinalizedStreamingResponse

            downloads = ClientBudget(REPORT_SLOTS)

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
                                "rates": CAPS[r.device.driver].rates,
                                "bands": _default_bands(r),
                                "gains": _default_gains(r),
                            }
                            for name, r in getattr(manager, "resolved", {}).items()
                            if r.device
                            and not r.device.remote
                            and r.device.driver in bench.RANGE
                            and r.device.selectable_by_serial
                        ],
                    )
                return overview

            def make_report():
                conf = getattr(manager, "config", config) or cfg.Config({}, {})
                if len(conf.devices) > REPORT_RADIOS or any(
                    not _label(name, MAX_RADIO_LABEL) for name in conf.devices
                ):
                    raise HTTPException(422, "Use sdrbox calibrate report for this configuration.")
                # A portable report intentionally omits the host name and radio selectors.
                text = report(conf, self.entries(), "recent dashboard history").encode()
                if len(text) > REPORT_BYTES:
                    raise HTTPException(422, "Report too large. Run sdrbox calibrate report.")
                return text

            @app.get("/api/calibration/report.md")
            async def download_report():
                if not await downloads.acquire():
                    raise HTTPException(429, "Calibration report downloads busy. Try again.")
                try:
                    payload = await to_thread.run_sync(make_report)
                    return FinalizedStreamingResponse(
                        iter((payload,)),
                        media_type="text/markdown",
                        headers={
                            "Content-Disposition": 'attachment; filename="calibration.md"',
                            "Cache-Control": "no-store",
                            "X-Content-Type-Options": "nosniff",
                        },
                        finalize=downloads.release,
                    )
                except BaseException:
                    await downloads.release()
                    raise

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
                    or not r.device.selectable_by_serial
                    or r.device.driver not in bench.RANGE
                ):
                    raise HTTPException(422, "Choose a connected local radio with a serial number.")
                if in_use(r.device):
                    raise HTTPException(409, "The radio is busy. Free it before calibrating.")
                return r

            @contextmanager
            def calibration_slot(kind):
                request = {}  # what was asked for, for the service log
                try:
                    if not busy.acquire(blocking=False):
                        raise HTTPException(409, "A calibration is already in progress.")
                    try:
                        yield request
                    except DeviceBusy:
                        raise HTTPException(409, "Radio already in use.") from None
                    except ValueError as exc:
                        raise HTTPException(422, str(exc)) from None
                    finally:
                        busy.release()
                except HTTPException as exc:
                    known = getattr(manager, "resolved", {})
                    service_log.warning(
                        "%s: %s (HTTP %d)",
                        _subject(kind, request, known),
                        exc.detail,
                        exc.status_code,
                    )
                    raise

            def power_settings(r, body):
                bias = body.get("bias_tee")
                settings = _radio_settings(manager.config, r, bias)
                power = _bias_state(r, bias)
                if power and not allow_power(r):
                    raise HTTPException(403, "Powering this antenna port requires --allow-edit.")
                if (power or "receiver_id" in body) and body.get("receiver_id") != receiver_id(r):
                    raise ValueError("Radio changed. Refresh the panel and check antenna power.")
                if power and body.get("confirm_dc") is not True:
                    raise ValueError("Confirm that the connected equipment accepts DC power.")
                return power, settings

            async def capture(request, r, owner, argv):
                key = r.device.key
                lease = manager.leases.acquire(key, owner)
                try:
                    return await _capture(request, argv)
                finally:
                    manager.leases.release(key, owner, lease)

            async def sweep(request: Request):
                with calibration_slot("noise sweep") as asked:
                    body = await _sweep_body(request)
                    asked.update(body)
                    r = idle_radio(body)
                    plan = _sweep_plan(r, body)
                    power, settings = power_settings(r, body)
                    pending.pop(r.spec.name, None)
                    if simulated:
                        rows = plan.demo()
                    else:
                        data = await capture(
                            request, r, NOISE_OWNER, plan.argv(r, settings, manager)
                        )
                        rows = data.get("rows")
                    entries = plan.readings(r, rows, power, simulated)
                    saved = bool(plan.label) and not simulated
                    if saved and not _append_batch(log, entries, limit=MAX_LOG_BYTES):
                        raise HTTPException(
                            507,
                            "Could not log sweep. Check permissions and archive logs over 8 MiB.",
                        )
                    return {"simulated": simulated, "saved": saved, "rows": entries}

            async def measure(request: Request, body: dict):
                with calibration_slot("clock measurement") as asked:
                    asked.update(body)
                    r = idle_radio(body)
                    name = r.spec.name
                    dab, carrier, seconds = _reference(r, body)
                    power, _ = power_settings(r, body)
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
                            bias=body.get("bias_tee"),
                            sdrdsp_dir=manager.settings.sdrdsp_dir,
                            python=manager.settings.sdrdsp_python,
                        )
                        if not plans:
                            raise ValueError(skipped[0])
                        started = time.time()
                        data = await capture(request, r, OWNER, plans[0].argv)
                    reading = _measurement(r, data, dab=dab, carrier=carrier, simulated=simulated)
                    reading["bias_tee"] = power
                    logged = reading
                    if not simulated and r.device.driver == "airspy":
                        private = await to_thread.run_sync(
                            _airspy_log_fields, r, data, started, manager
                        )
                        logged = {**reading, **private}
                    why = None
                    lock_warning = (
                        r.spec.clock == "external" and abs(reading["ppm"]) > bench.LOCKED_PPM_FAIL
                    )
                    if simulated:
                        why = "Simulation only. No reading logged or applied."
                    elif lock_warning:
                        append_miss(log, logged, limit=MAX_LOG_BYTES)
                        why = (
                            "External clock. Kept as a missed reference, never as a correction. "
                            + judge_ppm(name, r.spec, reading["ppm"])[1]
                        )
                    elif not append(log, logged, limit=MAX_LOG_BYTES):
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
                    if not simulated and not lock_warning:
                        qualification.remember_calibration(manager, r, reading)
                    note = MIXER_RESTORED if reading["detail"].get("mixer_restored") else ""
                    result = {
                        **reading,
                        "simulated": simulated,
                        "reason": why,
                        "note": note,
                        "lock_warning": lock_warning,
                    }
                    if not why:
                        if len(pending) >= MAX_PENDING:
                            pending.pop(next(iter(pending)))
                        receipt = secrets.token_hex(16)
                        pending[name] = (receipt, time.monotonic(), r, reading)
                        result["receipt"] = receipt
                    return result

            # FastAPI needs the locally imported Request at route registration.
            measure.__annotations__["request"] = Request
            sweep.__annotations__["request"] = Request
            app.post("/api/calibration/measure")(measure)
            app.post("/api/calibration/noise")(sweep)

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
                    ppm = saved.config.devices[name].ppm
                    return {"device": name, "ppm": ppm, "note": saved.note}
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
