"""`sdrbox bench`: the bring-up measurements for every radio, with a verdict.

For each configured radio that is plugged in it runs `sdrdsp bench` (raw
samples through SoapySDR, no GNU Radio) and checks the numbers against the
pass/fail limits of docs/bringup.md:

    dropped samples (overflows)   0 over the run, else FAIL
    delivered sample rate         within 0.5 % of the asked rate, else FAIL
    read errors                   0, else FAIL; timeouts are a WARN
    clock error (with --carrier)  reported in ppm; WARN when it differs from
                                  the stations file's ppm by more than 1;
                                  FAIL for a radio set to `clock: external`
                                  that is more than 0.2 ppm off. Carrier
                                  error alone cannot verify reference lock.

The best carrier is one derived from the 10 MHz GPS reference: the HackRF
locked to it (CLKIN) sending a CW tone into a dummy load, or a signal
generator on the same reference (docs/bringup.md, "Clock reference").

--together streams all radios at once, the USB and CPU stress test. The
report is printed as a Markdown table (paste it into the hardware report
issue) and saved as JSON under --report-dir.

Radios are opened directly, so stop sdrbox first (`sudo systemctl stop
sdrbox`) or free each radio from the dashboard. Nothing is transmitted.
"""

from __future__ import annotations

import json
import platform
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from . import biastee, capabilities, oscompat, sdrdsp_jobs
from . import config as cfg
from .paths import native
from .processio import bounded_communicate
from .units import format_hz, parse_freq, parse_hz

DEFAULT_REPORT_DIR = native("/var/lib/sdrbox/bench")
# A tuning frequency every radio reaches without a converter.
DEFAULT_FREQ = {
    "rtlsdr": 100e6,
    "airspy": 100e6,
    "airspyhf": 100e6,
    "sdrplay": 100e6,
    "hackrf": 100e6,
    "bladerf": 433.92e6,
}
# Tuning range without converters (Hz); the bladeRF reaches lower with the XB-200.
RANGE = {
    "rtlsdr": (24e6, 1766e6),
    "airspy": (24e6, 1800e6),
    "hackrf": (1e6, 6000e6),
    "bladerf": (300e6, 3800e6),
}
RATE_FAIL_PCT = 0.5
PPM_DRIFT_WARN = 1.0
# A radio on the 10 MHz reference reads within this of 0 ppm when it is locked.
LOCKED_PPM_FAIL = 0.2
BENCH_STDOUT_MAX = 2 * 1024 * 1024
BENCH_STDERR_MAX = 512 * 1024

Runner = Callable[[Sequence[str], float], tuple[int, str]]


@dataclass
class Plan:
    device: str  # name in the stations file
    driver: str
    freq: float
    argv: list[str]


@dataclass
class Outcome:
    device: str
    driver: str
    exit_code: int
    result: dict | None
    output: str
    checks: list[tuple[str, str, str]] = field(default_factory=list)  # (check, status, detail)

    @property
    def status(self) -> str:
        states = [c[1] for c in self.checks]
        return "FAIL" if "FAIL" in states else "WARN" if "WARN" in states else "PASS"


def run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    command, env = oscompat.direct(argv)
    try:
        proc = subprocess.Popen(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **oscompat.GROUP,
        )
    except OSError as exc:
        return 126, f"cannot run: {exc}"
    result = bounded_communicate(
        proc,
        timeout,
        stdout_limit=BENCH_STDOUT_MAX,
        stderr_limit=BENCH_STDERR_MAX,
        stop=lambda: oscompat.signal_group(proc.pid, oscompat.SIGKILL),
    )
    if result.timed_out:
        return 124, f"no answer after {timeout:g} s"
    if result.error:
        return 125, result.error
    return result.returncode, result.stdout + result.stderr


def plan(
    config: cfg.Config,
    resolved: dict[str, cfg.Resolved],
    names: Sequence[str] = (),
    *,
    freq: float | None = None,
    carrier: float | None = None,
    rate: float | None = None,
    seconds: float = 30.0,
    simulate: bool = False,
    sdrdsp_dir: Path | None = None,
    python: str | None = None,
) -> tuple[list[Plan], list[str]]:
    """Commands to run, and the radios that were skipped (with the reason)."""
    sdrdsp_dir = sdrdsp_dir or sdrdsp_jobs.default_repo_dir()
    python = python or sdrdsp_jobs.default_python()
    unknown = [n for n in names if n not in config.devices]
    if unknown:
        raise ValueError(f"unknown device {', '.join(unknown)} (see the stations file)")
    plans, skipped = [], []
    for name in names or list(config.devices):
        r = resolved[name]
        if r.device is None:
            skipped.append(f"{name}: {r.problem}")
            continue
        dev = r.device
        if not simulate and dev.driver not in DEFAULT_FREQ:
            skipped.append(f"{name}: no bench for driver {dev.driver}")
            continue
        f = freq or DEFAULT_FREQ.get(dev.driver, 100e6)
        # As in the spectrum view, use the native path first. A separate
        # upconverter shifts both the tuned centre and any expected carrier.
        offset = 0
        if not simulate:
            ranges = capabilities.ranges(dev.driver, r.spec.options, radio=dev)
            if not capabilities.reaches(ranges, f):
                offset = r.spec.upconverter
                if not capabilities.reaches(ranges, f + offset):
                    skipped.append(f"{name}: {format_hz(f)} is outside its range")
                    continue
        target = "simulate" if simulate else sdrdsp_jobs.target(dev, r.spec.options)
        argv = [
            "env",
            f"PYTHONPATH={sdrdsp_dir}",
            python,
            "-m",
            "sdrdsp",
            "bench",
            target,
            f"{f + offset:.0f}",
            "--seconds",
            f"{seconds:g}",
        ]
        if rate:
            argv += ["--rate", f"{rate:.0f}"]
        if carrier:
            argv += ["--carrier", f"{carrier + offset:.0f}"]
        if not simulate:
            settings = biastee.device_settings(r.spec, dev.driver)
            if dev.driver == "rtlsdr" and "direct_sampling" in settings:
                # OpenWebRX and SoapyRTLSDR use different spellings. Keep
                # the same precedence as capabilities.ranges().
                settings.setdefault("direct_samp", settings.pop("direct_sampling"))
            for key, value in settings.items():
                argv += ["--setting", f"{key}={value}"]
        plans.append(Plan(name, dev.driver, f, argv))
    return plans, skipped


def _parse(output: str) -> dict | None:
    for line in reversed(output.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("event") == "bench":
                return data
    return None


def judge(outcome: Outcome, spec: cfg.DeviceSpec | None, carrier: float | None) -> None:
    """Fill outcome.checks from the measurements."""
    r = outcome.result
    checks = outcome.checks
    if r is None:
        tail = (outcome.output.strip().splitlines() or ["no output"])[-1]
        checks.append(("stream", "FAIL", f"exit {outcome.exit_code}: {tail}"))
        return
    if r["samples"] <= 0:
        checks.append(("stream", "FAIL", "no samples arrived"))
        return
    ov, lost = r.get("overflows", 0), r.get("lost_s", 0)
    checks.append(
        (
            "dropped samples",
            "FAIL" if ov or lost else "PASS",
            f"{ov} overflows in {r['elapsed']:g} s" + (f", {lost:g} s missing" if lost else ""),
        )
    )
    err = r.get("rate_error_pct")
    if err is None:
        checks.append(("sample rate", "FAIL", "rate could not be measured"))
    else:
        st = "FAIL" if abs(err) > RATE_FAIL_PCT else "PASS"
        checks.append(
            ("sample rate", st, f"{r['rate_measured'] / 1e6:.4f} of {r['rate'] / 1e6:g} MS/s")
        )
    if r.get("errors"):
        checks.append(("read errors", "FAIL", f"{r['errors']} stream errors"))
    if r.get("timeouts"):
        checks.append(("timeouts", "WARN", f"{r['timeouts']} reads timed out"))
    checks.append(("level", "INFO", f"{r['noise_dbfs']:g} dBFS, DC {r['dc_dbfs']:g} dBFS"))
    if carrier is not None:
        ppm = r.get("ppm")
        if ppm is None:
            snr = r.get("carrier_snr_db")
            checks.append(
                (
                    "clock",
                    "WARN",
                    f"carrier {format_hz(carrier)} not found"
                    + (f" (SNR {snr:g} dB)" if snr is not None else ""),
                )
            )
        elif spec is not None and spec.clock == "external":
            # sdrdsp reports three decimal places. Rounding to two before the
            # comparison would pass a carrier error of e.g. 0.204 ppm.
            error = f"{ppm:+z.3f} ppm against carrier"
            if abs(ppm) <= LOCKED_PPM_FAIL:
                checks.append(("clock", "PASS", f"{error}, reference lock unverified"))
            else:
                checks.append(
                    (
                        "clock",
                        "FAIL",
                        f"{error}, outside ±{LOCKED_PPM_FAIL:g} ppm "
                        "(check the cable, the level and docs/bringup.md)",
                    )
                )
        else:
            ppm = round(ppm, 2) + 0.0  # no "-0.00"
            configured = spec.ppm if spec else 0.0
            if abs(ppm - configured) > PPM_DRIFT_WARN:
                checks.append(
                    (
                        "clock",
                        "WARN",
                        f"{ppm:+.2f} ppm measured, stations file has {configured:g}: "
                        f"set `ppm: {ppm:.1f}` under devices: {outcome.device}",
                    )
                )
            else:
                checks.append(("clock", "PASS", f"{ppm:+.2f} ppm (stations file {configured:g})"))


def execute(
    plans: Sequence[Plan],
    together: bool = False,
    runner: Runner = run,
    timeout_extra: float = 60.0,
) -> list[Outcome]:
    def one(p: Plan) -> Outcome:
        seconds = float(p.argv[p.argv.index("--seconds") + 1])
        code, output = runner(p.argv, seconds + timeout_extra)
        return Outcome(p.device, p.driver, code, _parse(output), output)

    if not together:
        return [one(p) for p in plans]
    results: dict[int, Outcome] = {}

    def worker(i: int, p: Plan) -> None:
        results[i] = one(p)

    threads = [threading.Thread(target=worker, args=(i, p)) for i, p in enumerate(plans)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return [results[i] for i in range(len(plans))]


def markdown(outcomes: Sequence[Outcome], skipped: Sequence[str], header: str) -> str:
    lines = [header, "", "| Radio | Check | Result | Detail |", "| --- | --- | --- | --- |"]
    for o in outcomes:
        for check, status, detail in o.checks:
            lines.append(f"| {o.device} ({o.driver}) | {check} | {status} | {detail} |")
    for s in skipped:
        lines.append(f"| {s.split(':')[0]} | present | SKIP | {s.split(':', 1)[1].strip()} |")
    verdict = "FAIL" if any(o.status == "FAIL" for o in outcomes) else "PASS"
    if verdict == "PASS" and any(o.status == "WARN" for o in outcomes):
        verdict = "PASS with warnings"
    lines += ["", f"Overall: **{verdict}**", ""]
    return "\n".join(lines)


def save(report: dict, report_dir: Path) -> Path | None:
    try:
        report_dir.mkdir(parents=True, exist_ok=True)
        path = report_dir / f"bench-{time.strftime('%Y%m%d-%H%M%S')}.json"
        path.write_text(json.dumps(report, indent=2) + "\n")
        return path
    except OSError:
        return None


def cmd_bench(args, out, runner: Runner = run) -> int:
    from .cli import make_backend
    from .inventory import discover_radios

    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    try:
        freq = parse_freq(args.freq) if args.freq else None
        carrier = parse_freq(args.carrier) if args.carrier else None
        rate = parse_hz(args.rate) if args.rate else None
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if carrier and not freq:
        freq = carrier - 100e3  # keep the carrier off the DC spike
    resolved = cfg.resolve(conf, discover_radios(make_backend(args.simulate), conf))
    try:
        plans, skipped = plan(
            conf,
            resolved,
            args.device or (),
            freq=freq,
            carrier=carrier,
            rate=rate,
            seconds=args.seconds,
            simulate=args.simulate is not None,
        )
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if not plans:
        out.write("No radio to test: " + ("; ".join(skipped) or "none configured") + "\n")
        return 1
    mode = "all together" if args.together else "one after another"
    out.write(f"Streaming {len(plans)} radio(s) {mode}, {args.seconds:g} s each...\n")
    outcomes = execute(plans, together=args.together, runner=runner)
    for o in outcomes:
        judge(o, conf.devices.get(o.device), carrier)
    host = platform.node()
    header = (
        f"### sdrbox bench, {host}, {time.strftime('%Y-%m-%d %H:%M')}, "
        f"{args.seconds:g} s, {mode}" + (f", carrier {format_hz(carrier)}" if carrier else "")
    )
    report = {
        "host": host,
        "time": time.time(),
        "seconds": args.seconds,
        "together": args.together,
        "carrier": carrier,
        "results": [
            {
                "device": o.device,
                "driver": o.driver,
                "status": o.status,
                "exit_code": o.exit_code,
                "checks": o.checks,
                "measurements": o.result,
            }
            for o in outcomes
        ],
        "skipped": list(skipped),
    }
    if args.json:
        out.write(json.dumps(report, indent=2) + "\n")
    else:
        out.write(markdown(outcomes, skipped, header) + "\n")
    path = save(report, Path(args.report_dir))
    out.write(f"Saved {path}\n" if path else f"(could not write to {args.report_dir})\n")
    return 1 if any(o.status == "FAIL" for o in outcomes) else 0


def add_commands(sub) -> None:
    p = sub.add_parser(
        "bench", help="bring-up test: dropped samples, real rate, level and clock error"
    )
    p.add_argument("device", nargs="*", help="device names from the stations file (default all)")
    p.add_argument("--seconds", type=float, default=30.0, help="stream this long per radio")
    p.add_argument("--together", action="store_true", help="stream all radios at the same time")
    p.add_argument("--freq", help="tune here (default 100 MHz, bladeRF 433.92 MHz)")
    p.add_argument("--rate", help="sample rate (default per radio)")
    p.add_argument(
        "--carrier", help="known carrier frequency: measures the clock error (ppm) of each radio"
    )
    p.add_argument("--json", action="store_true", help="print the report as JSON")
    p.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR), help="where reports are saved")
    p.set_defaults(func=cmd_bench)
