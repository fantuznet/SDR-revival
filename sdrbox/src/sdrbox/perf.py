"""`sdrbox perf`: benchmarks of every part of the box, comparable across machines.

    sdrbox perf run                      # everything, about two minutes
    sdrbox perf run --quick              # a fifth of the work
    sdrbox perf run --areas api,storage  # some areas only
    sdrbox perf compare a.json b.json    # side by side, as a Markdown table
    sdrbox perf show a.json
    sdrbox perf check a.json --baseline perf/baselines.json   # fail on regressions
    sdrbox perf baseline a.json --baseline perf/baselines.json  # record them

Areas (the first two run here, the others in `python3 -m sdrdsp perf`, the
interpreter with GNU Radio):

    api        the dashboard's own HTTP API on 127.0.0.1: status, message
               search and /metrics, one client and eight at once
    storage    the decode store (SQLite): single and batched inserts,
               full-text search; and writing a recording to the data disk
    stream     sample format conversion, pipes, the GNU Radio scheduler
    dsp        FFTs and the real sdrdsp receive chains at radio rates
    decoders   built-in signal/Morse events, multimon-ng, Dire Wolf
    tx         transmit timing without a radio: Morse keying, APRS AFSK, the
               tx-test and gadget flowgraphs (samples, latency, carrier
               error, peak level, underruns, CPU)

Each sdrdsp area runs in its own process, so its "peak memory" row is that
area's alone. `sdrbox perf check` holds a report against a recorded
baseline (sdrbox.perfguard) and fails when a number moved past what its
guard allows; CI runs it on every pull request.

No radio is opened and nothing is transmitted; every run does the same
amount of work, so reports from a Debian i5, an Ubuntu Pi 4 and the CI
runners compare directly. Each report records the machine (OS, kernel,
CPU, SIMD, board, Python, NumPy, GNU Radio, VOLK) next to the numbers and is
saved as JSON under --out; the dashboard lists saved reports (/api/perf).
"""

from __future__ import annotations

import contextlib
import heapq
import http.client
import json
import os
import platform
import re
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__, kiosk, oscompat
from .extensions import Extension
from .paths import native
from .processio import run_control

LOCAL_AREAS = ("api", "storage")
SDRDSP_AREAS = ("stream", "dsp", "scans", "decoders", "tx")
AREAS = LOCAL_AREAS + SDRDSP_AREAS
DEFAULT_OUT = native("/var/lib/sdrbox/perf")
SCHEMA = 1
# Saved reports the dashboard reads: the newest MAX_REPORTS, each at most
# MAX_REPORT_BYTES (a full report is tens of kB), at most MAX_COMPARE side by
# side. /api/status gives the count from a cache refreshed every
# STATUS_CACHE_S instead of parsing every report once a second.
MAX_REPORTS = 200
MAX_REPORT_ENTRIES = 10_000
MAX_SUMMARY_BYTES = 32 << 20
MAX_REPORT_BYTES = 4 << 20
MAX_COMPARE = 8
STATUS_CACHE_S = 30.0
# Older labels include Unicode letters and digits. Require an exact match
# against a listed stem and leave room for the prefix and suffix in 255 chars.
REPORT_ID = re.compile(r"perf-[\w-]{1,245}")
# Bytes per second a recording of each radio writes (ci16: 4 B/sample, ci8 2 B).
RECORD_RATES = {"airspy 10 MS/s ci16": 40e6, "bladeRF 40 MS/s ci16": 160e6}


def _result(area, name, value, unit, realtime_x=None, note="", **extra) -> dict:
    out = {"area": area, "name": name, "value": round(float(value), 3), "unit": unit}
    if realtime_x is not None:
        out["realtime_x"] = round(float(realtime_x), 2)
    if note:
        out["note"] = note
    out.update(extra)
    return out


# -- the machine ---------------------------------------------------------------


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def os_release(path: Path = Path("/etc/os-release")) -> dict[str, str]:
    out = {}
    for line in _read(path).splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip().strip('"')
    return out


def cpu_info(path: Path = Path("/proc/cpuinfo")) -> dict[str, Any]:
    """CPU model and the SIMD features DSP code cares about."""
    text = _read(path)
    model = ""
    flags: set[str] = set()
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key = key.strip().lower()
        if key in ("model name", "hardware", "cpu model") and not model:
            model = value.strip()
        elif key in ("flags", "features"):
            flags.update(value.split())
    if not model:
        part = {
            "0xd03": "Cortex-A53",
            "0xd08": "Cortex-A72",
            "0xd0b": "Cortex-A76",
            "0xd0c": "Neoverse-N1",
            "0xd40": "Neoverse-V1",
            "0xd49": "Neoverse-N2",
        }
        parts = {line.split(":")[1].strip() for line in text.splitlines() if "CPU part" in line}
        model = ", ".join(part.get(p, p) for p in sorted(parts)) or platform.processor()
    wanted = ("sse4_2", "avx", "avx2", "fma", "avx512f", "neon", "asimd", "sve", "sve2")
    return {"model": model, "simd": [f for f in wanted if f in flags], "level": cpu_level(flags)}


# x86-64 levels as in sdrdsp.hostcaps (sdrbox does not import sdrdsp).
_X86_LEVELS = (
    ("x86-64-v2", ("cx16", "lahf_lm", "popcnt", "pni", "sse4_1", "sse4_2", "ssse3")),
    ("x86-64-v3", ("avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "abm", "movbe", "xsave")),
    ("x86-64-v4", ("avx512f", "avx512bw", "avx512cd", "avx512dq", "avx512vl")),
)


def cpu_level(flags: set[str]) -> str:
    """x86-64-v1..v4 on PCs, armv8-a/armv7 on Arm (what the DSP fast paths can use)."""
    if "fpu" not in flags and "sse2" not in flags:  # not x86
        if "asimd" in flags or platform.machine() == "aarch64":
            return "armv8-a"
        return "armv7" if "neon" in flags else platform.machine()
    if "sse2" not in flags:
        return "x86 (no SSE2)"
    level = "x86-64-v1"
    for name, need in _X86_LEVELS:
        if not all(f in flags for f in need):
            break
        level = name
    return level


def volk_profile(state: Path = Path("/var/lib/sdrdsp/volk/current")) -> str | None:
    """When VOLK was profiled for this boot's CPU (sdrdsp-volk.service), if it was."""
    try:
        info = json.loads((state / "info.json").read_text())
    except (OSError, ValueError):
        return None
    return info.get("date") or "yes"


def mem_total_gb(proc: Path = kiosk.PROC) -> float | None:
    memory = kiosk.meminfo(proc)
    return round(memory["total"] / 1024**3, 1) if memory else None


def _git_commit() -> str | None:
    repo = Path(__file__).resolve().parents[3]
    if not (repo / ".git").exists():
        # An installed .deb: build-debs.sh writes the commit it was built from.
        # A Windows download has it in build.txt.
        try:
            return (Path(__file__).parent / "BUILD_COMMIT").read_text().strip() or None
        except OSError:
            return oscompat.build_commit() or None
    try:
        res = run_control(
            ["git", "-C", str(repo), "rev-parse", "--short=12", "HEAD"],
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout.strip() or None


def host_info() -> dict[str, Any]:
    """Everything about this machine that changes benchmark numbers."""
    rel = os_release()
    cpu = cpu_info()
    info: dict[str, Any] = {
        "os": rel.get("PRETTY_NAME") or platform.system(),
        "os_id": rel.get("ID", ""),
        "os_version": rel.get("VERSION_ID", ""),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "cpu": cpu["model"],
        "simd": cpu["simd"],
        "cpu_level": cpu["level"],
        "volk_profiled": volk_profile(),
        "cores": os.cpu_count(),
        "mem_gb": mem_total_gb(),
        "python": platform.python_version(),
        "sdrbox": __version__,
        "commit": _git_commit(),
        "container": Path("/.dockerenv").exists() or Path("/run/.containerenv").exists(),
    }
    gov = _read(Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")).strip()
    if gov:
        info["governor"] = gov
    with contextlib.suppress(Exception):
        # NVIDIA card and driver, so GPU rows compare like with like (a GTX 745
        # has about 40% of a GTX 750's memory bandwidth: docs/nvidia.md).
        from .gpu import query

        gpus = query(timeout=3.0)
        if gpus:
            g = gpus[0]
            info["gpu"] = f"{g.get('name')} (NVIDIA {g.get('driver_version')})"
    with contextlib.suppress(Exception):
        from .board import detect

        b = detect()
        info["board"] = b.key
        info["board_model"] = b.model
    if os.environ.get("GITHUB_ACTIONS") == "true":
        info["ci"] = {
            "runner_os": os.environ.get("RUNNER_OS"),
            "runner_arch": os.environ.get("RUNNER_ARCH"),
            "image": os.environ.get("SDRBOX_PERF_IMAGE"),
        }
    return info


def default_label(host: dict) -> str:
    distro = " ".join(p for p in (host.get("os_id"), host.get("os_version")) if p)
    return f"{distro or host.get('os', '?')} {host.get('arch', '')}".strip()


# -- storage -------------------------------------------------------------------


def _sample_message(i: int) -> dict:
    kinds = (
        {"event": "morse", "text": f"CQ DE N0CALL {i}", "wpm": 18},
        {"from": f"N0CALL-{i % 16}", "to": "APRS", "text": f"!test packet {i}"},
        {"model": "Acurite-Tower", "id": i % 500, "temperature_C": 12.5},
        {"event": "signal", "state": "close", "t": i * 0.5, "duration_s": 1.2},
    )
    return kinds[i % len(kinds)]


def bench_storage(scale: float, data_dir: Path | None = None) -> list[dict]:
    from .store import Store

    out = []
    with tempfile.TemporaryDirectory(prefix="sdrbox-perf-", dir=data_dir) as tmp:
        store = Store(Path(tmp) / "perf.sqlite")
        try:
            n = max(200, int(2000 * scale))
            t0 = time.perf_counter()
            for i in range(n):
                store.add("perf", _sample_message(i), decoder="direwolf")
            secs = time.perf_counter() - t0
            out.append(
                _result(
                    "storage",
                    "store one decode per transaction",
                    n / secs,
                    "msg/s",
                    note="how a live feed of single decodes is written",
                )
            )
            batch = max(5000, int(50000 * scale))
            rows = [("perf", _sample_message(i), None, None) for i in range(batch)]
            t0 = time.perf_counter()
            for i in range(0, batch, 1000):
                store.add_many(rows[i : i + 1000])
            secs = time.perf_counter() - t0
            out.append(
                _result("storage", "store decodes in batches of 1000", batch / secs, "msg/s")
            )
            lat = []
            for i in range(50):
                t0 = time.perf_counter()
                store.search(q=f"N0CALL-{i % 16}", limit=50)
                lat.append((time.perf_counter() - t0) * 1000)
            out.append(
                _result(
                    "storage",
                    f"full-text search in {n + batch} decodes",
                    statistics.median(lat),
                    "ms",
                    p95_ms=round(sorted(lat)[int(len(lat) * 0.95) - 1], 2),
                    fts=bool(store.fts),
                )
            )
            t0 = time.perf_counter()
            store.stats()
            out.append(
                _result(
                    "storage",
                    "counts per kind and station",
                    (time.perf_counter() - t0) * 1000,
                    "ms",
                )
            )
        finally:
            store.close()
        size = max(32 << 20, int((256 << 20) * scale))
        chunk = os.urandom(1 << 20)
        path = Path(tmp) / "perf.sigmf-data"
        t0 = time.perf_counter()
        with path.open("wb") as fh:
            for _ in range(size >> 20):
                fh.write(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        secs = time.perf_counter() - t0
        mbps = size / secs / 1e6
        need = max(RECORD_RATES.values())
        out.append(
            _result(
                "storage",
                "write a recording to the data disk",
                mbps,
                "MB/s",
                realtime_x=mbps * 1e6 / need,
                note="vs bladeRF 40 MS/s ci16 (160 MB/s); Airspy 10 MS/s needs 40 MB/s",
                path=str(data_dir) if data_dir else tempfile.gettempdir(),
            )
        )
    return out


# -- api -----------------------------------------------------------------------

PERF_STATIONS = {
    "devices": {
        "rtl-a": {"match": {"driver": "rtlsdr", "serial": "00000001"}},
        "rtl-b": {"match": {"driver": "rtlsdr", "serial": "00000002"}},
        "airspy": {"match": {"driver": "airspy"}},
    },
    "stations": {
        "aprs": {"device": "rtl-a", "run": "decoder", "decoder": "direwolf", "freq": "144.8M"},
        "ism": {"device": "rtl-b", "run": "decoder", "decoder": "rtl_433", "freq": "433.92M"},
        "watch-2m": {
            "device": "airspy",
            "run": "sdrdsp",
            "command": "rx",
            "freq": "145.5M",
            "mode": "nbfm",
            "autostart": False,
        },
    },
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def perf_server(tmp: Path, messages: int):
    """A real sdrbox HTTP server on 127.0.0.1 with simulated radios."""
    import uvicorn

    from . import config as cfg
    from .commands import Settings
    from .inventory import DEMO_DEVICES, SimulatedBackend
    from .manager import Manager
    from .metrics import MetricsExtension
    from .store import Store, StoreExtension
    from .web import create_app

    conf = cfg.parse(PERF_STATIONS)
    manager = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(data_dir=tmp))
    store = Store(tmp / "api.sqlite")
    store.add_many([("aprs", _sample_message(i), None, "direwolf") for i in range(messages)])
    exts = [
        StoreExtension(store, manager, retention_days=None),
        MetricsExtension(manager, data_dir=tmp, kernel_cmd=None),
    ]
    for ext in exts:
        ext.attach(manager)
    app = create_app(manager, autostart=False, health_interval=3600, extensions=exts)
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(10)
        manager.shutdown()
        store.close()


def _hammer(port: int, path: str, count: int) -> list[float]:
    """`count` GETs on one keep-alive connection; latencies in ms."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    lat = []
    try:
        for _ in range(count):
            t0 = time.perf_counter()
            conn.request("GET", path)
            resp = conn.getresponse()
            resp.read()
            if resp.status != 200:
                raise RuntimeError(f"GET {path}: HTTP {resp.status}")
            lat.append((time.perf_counter() - t0) * 1000)
    finally:
        conn.close()
    return lat


def bench_api(scale: float) -> list[dict]:
    try:
        import uvicorn  # noqa: F401
    except ImportError:
        return [
            _result("api", "dashboard API", 0, "req/s", skipped=True, note="sdrbox[web] missing")
        ]
    out = []
    count = max(50, int(400 * scale))
    with (
        tempfile.TemporaryDirectory(prefix="sdrbox-perf-api-") as tmp,
        perf_server(Path(tmp), max(1000, int(20000 * scale))) as port,
    ):
        _hammer(port, "/api/status", 10)  # warm up
        for label, path in (
            ("status (dashboard refresh)", "/api/status"),
            ("message search", "/api/messages?q=N0CALL-3&limit=50"),
            ("Prometheus /metrics", "/metrics"),
        ):
            lat = _hammer(port, path, count)
            out.append(
                _result(
                    "api",
                    f"GET {label}",
                    1000 / statistics.mean(lat),
                    "req/s",
                    p50_ms=round(statistics.median(lat), 2),
                    p95_ms=round(sorted(lat)[int(len(lat) * 0.95) - 1], 2),
                )
            )
        clients = 8
        results: list[list[float]] = [[] for _ in range(clients)]

        def worker(i: int) -> None:
            results[i] = _hammer(port, "/api/status", max(20, count // 4))

        t0 = time.perf_counter()
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(clients)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        secs = time.perf_counter() - t0
        total = sum(len(r) for r in results)
        allv = sorted(v for r in results for v in r)
        out.append(
            _result(
                "api",
                f"GET status, {clients} clients at once",
                total / secs,
                "req/s",
                p95_ms=round(allv[int(len(allv) * 0.95) - 1], 2),
            )
        )
    return out


# -- sdrdsp --------------------------------------------------------------------

Runner = Callable[[Sequence[str], float], tuple[int, str, str]]


def _run(argv: Sequence[str], timeout: float) -> tuple[int, str, str]:
    try:
        p = run_control(argv, timeout)
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:.0f} s"
    return p.returncode, p.stdout, p.stderr


def run_sdrdsp(
    areas: Sequence[str], quick: bool, runner: Runner | None = None
) -> tuple[list, dict]:
    """Each area in its own `python3 -m sdrdsp perf` process (so its peak
    memory is its own); results in order, env from the first run that worked
    with the median machine speed index of all of them."""
    results: list = []
    env: dict = {}
    speeds: list[float] = []
    for area in areas:
        got, area_env = _run_sdrdsp_area(area, quick, runner)
        results += got
        if area_env:
            env = env or dict(area_env)
            if area_env.get("speed_index"):
                speeds.append(area_env["speed_index"])
    if speeds:
        env["speed_index"] = statistics.median(speeds)
    return results, env


def _run_sdrdsp_area(area: str, quick: bool, runner: Runner | None) -> tuple[list, dict]:
    from .sdrdsp_jobs import default_python, default_repo_dir

    runner = runner or _run

    argv = [
        "env",
        f"PYTHONPATH={default_repo_dir()}",
        default_python(),
        "-m",
        "sdrdsp",
        "perf",
        "--areas",
        area,
    ]
    if quick:
        argv.append("--quick")
    code, stdout, stderr = runner(argv, 1800)
    try:
        report = json.loads(stdout) if code == 0 else None
    except json.JSONDecodeError:
        report = None
    if report is None:
        reason = (stderr.strip().splitlines() or [f"exit {code}"])[-1][:300]
        return [
            _result(area, "sdrdsp perf", 0, "", skipped=True, note=f"sdrdsp unavailable: {reason}")
        ], {}
    return report.get("results", []), report.get("env", {})


# -- running and reports ---------------------------------------------------------


def run(
    areas: Sequence[str] = AREAS,
    quick: bool = False,
    label: str | None = None,
    data_dir: Path | None = None,
    runner: Runner | None = None,
    log: Callable[[str], None] = lambda _m: None,
) -> dict:
    scale = 0.2 if quick else 1.0
    host = host_info()
    results: list[dict] = []
    started = time.time()
    for area, fn in (("api", bench_api), ("storage", lambda s: bench_storage(s, data_dir))):
        if area in areas:
            log(f"{area} ...")
            try:
                results += fn(scale)
            except Exception as exc:  # one broken area must not lose the others
                results.append(_result(area, area, 0, "", error=f"{type(exc).__name__}: {exc}"))
    dsp_areas = [a for a in areas if a in SDRDSP_AREAS]
    env: dict = {}
    if dsp_areas:
        log(f"{', '.join(dsp_areas)} (sdrdsp) ...")
        got, env = run_sdrdsp(dsp_areas, quick, runner)
        results += got
    return {
        "schema": SCHEMA,
        "tool": "sdrbox perf",
        "label": label or default_label(host),
        "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration_s": round(time.time() - started, 1),
        "quick": quick,
        "host": host,
        "sdrdsp": env,
        "results": results,
    }


def save(report: dict, out_dir: Path) -> Path | None:
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = report["created"].replace(":", "").replace("-", "")
        # Keep new names ASCII and short enough for any filesystem's name limit.
        label = str(report["label"])[:64]
        safe = "".join(c if c.isascii() and c.isalnum() else "-" for c in label).strip("-")
        path = out_dir / f"perf-{stamp}-{safe}.json"
        path.write_text(json.dumps(report, indent=2) + "\n")
        return path
    except OSError:
        return None


def load(path: str | Path, limit: int | None = None) -> dict:
    limit = MAX_REPORT_BYTES if limit is None else limit
    with open(path, "rb") as fh:
        if os.fstat(fh.fileno()).st_size > limit:
            raise ValueError(f"{path}: larger than {limit} bytes")
        raw = fh.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{path}: larger than {limit} bytes")
    report = json.loads(raw)
    if not isinstance(report, dict) or report.get("tool") != "sdrbox perf":
        raise ValueError(f"{path}: not an sdrbox perf report")
    return report


def _fmt(v: float) -> str:
    if v == 0:
        return "0"
    if abs(v) >= 100:
        return f"{v:,.0f}"
    if abs(v) >= 10:
        return f"{v:.1f}"
    return f"{v:.2f}"


def _cell(r: dict | None) -> str:
    if r is None:
        return "–"
    if r.get("skipped"):
        return "skipped"
    if r.get("error"):
        return "error"
    text = _fmt(r["value"])
    if "realtime_x" in r and r["unit"] != "x realtime":
        text += f" ({_fmt(r['realtime_x'])}×)"
    if "decoded" in r:
        text += f" [{r['decoded']}/{r['expected']}]"
    return text


LOWER_IS_BETTER = ("ms",)


def describe_host(report: dict) -> str:
    h = report.get("host", {})
    simd = ",".join(h.get("simd", [])) or "-"
    gr = report.get("sdrdsp", {}).get("gnuradio") or "-"
    return (
        f"{report['label']}: {h.get('os', '?')}, kernel {h.get('kernel', '?')}, "
        f"{h.get('arch', '?')}, {h.get('cpu', '?')} x{h.get('cores', '?')}, "
        f"{h.get('mem_gb', '?')} GB, SIMD {simd}, Python {h.get('python', '?')}, "
        f"GNU Radio {gr}, VOLK {report.get('sdrdsp', {}).get('volk_machine', '-')}"
        + (f", GPU {h['gpu']}" if h.get("gpu") else "")
    )


def compare(reports: Sequence[dict]) -> str:
    """One Markdown table, a column per report; the first one is the baseline."""
    if not reports:
        return ""
    keys: list[tuple[str, str]] = []
    by_report: list[dict[tuple[str, str], dict]] = []
    for rep in reports:
        m = {}
        for r in rep.get("results", []):
            k = (r["area"], r["name"])
            m[k] = r
            if k not in keys:
                keys.append(k)
        by_report.append(m)
    head = ["Area", "Benchmark", "Unit", *(rep["label"] for rep in reports)]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for k in keys:
        base = by_report[0].get(k)
        unit = next((m[k]["unit"] for m in by_report if k in m and m[k]["unit"]), "")
        cells = []
        for i, m in enumerate(by_report):
            r = m.get(k)
            text = _cell(r)
            ok = r and base and not r.get("skipped") and not base.get("skipped")
            if i and ok and base["value"] and r["value"]:
                ratio = r["value"] / base["value"]
                if unit in LOWER_IS_BETTER:
                    ratio = 1 / ratio
                text += f" · {ratio:.2f}"
            cells.append(text)
        lines.append("| " + " | ".join([k[0], k[1], unit, *cells]) + " |")
    notes = ["", "Machines:", ""] + [f"- {describe_host(rep)}" for rep in reports]
    if len(reports) > 1:
        notes += [
            "",
            f"`· n` is speed relative to {reports[0]['label']} (above 1 is faster, "
            "also for latencies). `(n×)` is throughput relative to one real-time "
            "stream on this machine. `[a/b]` counts packets decoded out of those sent.",
        ]
    return "\n".join(lines + notes) + "\n"


def summary(report: dict) -> dict:
    """Short form for /api/status and the dashboard list."""
    return {
        "label": report.get("label"),
        "created": report.get("created"),
        "quick": report.get("quick"),
        "os": report.get("host", {}).get("os"),
        "arch": report.get("host", {}).get("arch"),
        "cpu": report.get("host", {}).get("cpu"),
        "results": len(report.get("results", [])),
    }


def _report_listing(out_dir: Path, wanted: set[str] | None = None) -> tuple[list[Path], int, bool]:
    """Bound directory work even when unrelated files outnumber reports.

    Retain the newest visible names in a heap, or just the requested names
    for a comparison. A partial count is a lower bound.
    """
    paths: list[Path] = []
    total = 0
    partial = False
    try:
        with os.scandir(out_dir) as entries:
            for n, entry in enumerate(entries):
                if n >= MAX_REPORT_ENTRIES:
                    partial = True
                    break
                if not entry.name.endswith(".json") or not REPORT_ID.fullmatch(entry.name[:-5]):
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                total += 1
                if wanted is not None:
                    if entry.name[:-5] in wanted:
                        paths.append(Path(entry.path))
                elif len(paths) < MAX_REPORTS:
                    heapq.heappush(paths, Path(entry.path))
                else:
                    heapq.heappushpop(paths, Path(entry.path))
    except FileNotFoundError:
        pass
    except OSError:
        partial = True
    return sorted(paths, reverse=True), total, partial


def report_paths(out_dir: Path) -> list[Path]:
    """Newest visible report files first (their names start with the time)."""
    return _report_listing(out_dir)[0]


def list_reports(out_dir: Path, limit: int | None = None) -> list[tuple[Path, dict]]:
    found = []
    for path in report_paths(out_dir)[: MAX_REPORTS if limit is None else limit]:
        with contextlib.suppress(OSError, ValueError):
            found.append((path, load(path)))
    return found


# -- dashboard / API ---------------------------------------------------------------


class PerfExtension(Extension):
    """Saved reports at /api/perf, this machine's details in /api/status."""

    name = "perf"
    script = "perf.js"
    page = "lab"

    def __init__(self, out_dir: Path = DEFAULT_OUT):
        self.out_dir = out_dir
        self._host: dict | None = None
        self._lock = threading.Lock()
        # path -> (file identity, summary or None for an unreadable file)
        self._summaries: dict[Path, tuple[tuple[int, ...], dict | None]] = {}
        self._count: tuple[float, int] | None = None

    def host(self) -> dict:
        if self._host is None:
            self._host = host_info()
        return self._host

    def summaries(self) -> tuple[list[dict], int, bool]:
        """Summaries, report count and whether a scan budget was reached."""
        paths, total, partial = _report_listing(self.out_dir)
        remaining = MAX_SUMMARY_BYTES
        out, cache = [], {}
        for path in paths:
            try:
                st = path.stat()
            except OSError:
                continue
            if st.st_size > MAX_REPORT_BYTES:
                continue
            if st.st_size > remaining:
                partial = True
                break
            remaining -= st.st_size
            key = (st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size)
            with self._lock:
                hit = self._summaries.get(path)
            if hit is not None and hit[0] == key:
                summ = hit[1]
            else:
                try:
                    summ = {"id": path.stem, **summary(load(path, st.st_size))}
                except (OSError, ValueError, TypeError, AttributeError):
                    summ = None
            cache[path] = (key, summ)
            if summ is not None:
                out.append(summ)
        with self._lock:
            self._summaries = cache
            self._count = (time.monotonic(), len(out))
        return out, total, partial

    def status(self) -> dict:
        with self._lock:
            count = self._count
        if count is None or time.monotonic() - count[0] > STATUS_CACHE_S:
            count = (0.0, len(self.summaries()[0]))
        return {"host": self.host(), "reports": count[1]}

    def routes(self, app: Any) -> None:
        from fastapi import HTTPException
        from fastapi.responses import PlainTextResponse

        @app.get("/api/perf")
        def perf_list():
            reports, total, partial = self.summaries()
            return {
                "host": self.host(),
                "reports": reports,
                "total": total,
                "partial": partial,
                "limit": MAX_REPORTS,
                "dir": str(self.out_dir),
            }

        def selected(ids: list[str]) -> list[dict]:
            if any(not REPORT_ID.fullmatch(i) for i in ids):
                raise HTTPException(400, "bad report id")
            # One bounded directory scan per request. Never construct a path
            # from a request ID, even if the report is outside the newest 200.
            paths, _, partial = _report_listing(self.out_dir, set(ids))
            found = {p.stem: p for p in paths}
            reports = []
            for report_id in ids:
                if report_id not in found:
                    if partial:
                        raise HTTPException(503, "report listing is partial")
                    raise HTTPException(404, f"no report {report_id}")
                try:
                    reports.append(load(found[report_id]))
                except (OSError, ValueError):
                    raise HTTPException(404, f"no report {report_id}") from None
            return reports

        @app.get("/api/perf/compare", response_class=PlainTextResponse)
        def perf_compare(ids: str):
            wanted = [i for i in ids.split(",") if i]
            if not wanted:
                raise HTTPException(400, "no report ids")
            if len(wanted) > MAX_COMPARE:
                raise HTTPException(400, f"at most {MAX_COMPARE} reports side by side")
            reports = selected(wanted)
            return PlainTextResponse(compare(reports), media_type="text/markdown")

        @app.get("/api/perf/{report_id}")
        def perf_get(report_id: str):
            return selected([report_id])[0]


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--perf-dir", default=str(DEFAULT_OUT), help="where `sdrbox perf run` saves reports"
    )


def make_extension(args, config, manager) -> PerfExtension:
    return PerfExtension(Path(getattr(args, "perf_dir", None) or DEFAULT_OUT))


# -- CLI -------------------------------------------------------------------------


def cmd_run(args, out) -> int:
    areas = [a.strip() for a in args.areas.split(",")] if args.areas else list(AREAS)
    bad = [a for a in areas if a not in AREAS]
    if bad:
        out.write(f"error: unknown area {', '.join(bad)} (use {', '.join(AREAS)})\n")
        return 2
    report = run(
        areas,
        quick=args.quick,
        label=args.label,
        data_dir=Path(args.data_dir) if args.data_dir else None,
        log=lambda m: (sys.stderr.write(m + "\n"), sys.stderr.flush()),
    )
    if args.json:
        out.write(json.dumps(report, indent=2) + "\n")
    else:
        out.write(compare([report]))
    if not args.no_save:
        path = save(report, Path(args.out))
        if path:
            sys.stderr.write(f"saved {path}\n")
        else:
            sys.stderr.write(f"warning: could not save under {args.out} (use --out)\n")
    failed = [r for r in report["results"] if r.get("error")]
    return 1 if failed else 0


def cmd_compare(args, out) -> int:
    try:
        reports = [load(p) for p in args.reports]
    except (OSError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    out.write(compare(reports))
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("perf", help="benchmarks: API, storage, streaming, DSP, decoders")
    psub = p.add_subparsers(dest="perf_command", required=True)
    r = psub.add_parser("run", help="run the benchmarks on this machine")
    r.add_argument("--quick", action="store_true", help="a fifth of the work")
    r.add_argument("--areas", help=f"comma-separated subset of {', '.join(AREAS)}")
    r.add_argument("--label", help="name of this machine in comparisons (default OS and CPU)")
    r.add_argument("--data-dir", help="measure recording writes on this disk (default /tmp)")
    r.add_argument("--out", default=str(DEFAULT_OUT), help="where the JSON report is saved")
    r.add_argument("--no-save", action="store_true", help="do not save the report")
    r.add_argument("--json", action="store_true", help="print the report as JSON")
    r.set_defaults(func=cmd_run)
    c = psub.add_parser("compare", help="reports side by side (Markdown)")
    c.add_argument("reports", nargs="+", help="JSON reports; the first is the baseline")
    c.set_defaults(func=cmd_compare)
    s = psub.add_parser("show", help="one report as a Markdown table")
    s.add_argument("reports", nargs=1)
    s.set_defaults(func=cmd_compare)
    from . import perfguard

    perfguard.add_commands(psub)
