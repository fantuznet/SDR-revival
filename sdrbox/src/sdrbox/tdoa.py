"""TDOA hunt mode and the live map: locate a transmitter again and again.

The `tdoa:` section of the stations file names the nodes file of
`sdrdsp tdoa` (docs/tdoa.md) and what to listen to:

    tdoa:
      nodes: /etc/sdrbox/tdoa-nodes.toml   # positions and radios of the nodes
      freq: 227.0M                         # centre of the recordings
      rate: 2.4M
      seconds: 1                           # length of each recording
      every: 60                            # hunt mode: seconds between fixes
      hunt: false                          # start hunting when sdrbox starts
      keep_recordings: false               # keep the IQ of every run (large)
      lead: 3                              # remote nodes: start this many s ahead
      max_offset: 0.05                     # remote nodes: clocks agree to within this
      format: ci16                         # remote nodes: ci8 halves the download

Each run records on every node at once (`sdrdsp tdoa capture`), locates the
target (`sdrdsp tdoa locate`), appends the fix to the fixes log
(/var/lib/sdrbox/tdoa/fixes.jsonl), and posts it to the live feed. The
dashboard's TDOA panel draws the nodes, the references and the track of
fixes, and switches hunt mode on and off.

    sdrbox tdoa run              one fix now, printed
    sdrbox tdoa hunt --count 10  ten fixes, `every` seconds apart, in the foreground
    sdrbox tdoa fixes            the latest fixes from the log

The nodes' radios that sdrbox knows (by serial, the PC's and the edge
nodes') are taken like a station takes them: a station using one of them
makes the run fail with "busy" rather than fight over it. Edge-node radios
are opened through SoapyRemote.

A node with `agent = "http://10.8.0.2:8080"` in the nodes file (a node far
away, over WireGuard; docs/wireguard.md) is not streamed: the PC asks it to
record at an agreed time (now + `lead`), records its own radios at that
moment too, downloads the node's file, and lines the recordings up on the
reference (`locate --max-offset`). See sdrbox.tdoa_node for the node side.
`sdrbox tdoa nodes` shows whether each node answers, its round trip, how
far its clock is from the PC's, and whether its radio is free. With --simulate,
recordings are synthetic and the target circles the nodes, so the map and
hunt mode can be tried with no radio at all. Nothing is transmitted.
"""

from __future__ import annotations

import json
import math
import shutil
import socket
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import bench, sdrdsp_jobs
from . import config as cfg
from .leases import DeviceBusy
from .paths import native
from .units import format_hz, parse_hz

DEFAULT_FIXES = native("/var/lib/sdrbox/tdoa/fixes.jsonl")
OWNER = "tdoa"
SIM_RADIUS_M = 1500.0  # the simulated target circles the nodes' centre at this distance
SIM_STEPS = 24  # ... once every this many runs


@dataclass
class HuntConfig:
    nodes: Path
    freq: float
    rate: float = 2.4e6
    seconds: float = 1.0
    every: float = 60.0
    gain: float | None = None
    hunt: bool = False
    keep_recordings: bool = False
    lead: float = 3.0
    max_offset: float = 0.05
    format: str = "ci16"


def parse(section: Any) -> HuntConfig | None:
    """The `tdoa:` section, or None when there is none."""
    if section is None:
        return None
    if not isinstance(section, dict):
        raise cfg.ConfigError("tdoa: must be a mapping (nodes, freq, ...)")
    for key in ("nodes", "freq"):
        if key not in section:
            raise cfg.ConfigError(f"tdoa: needs {key}")
    try:
        hc = HuntConfig(
            nodes=Path(str(section["nodes"])),
            freq=parse_hz(section["freq"]),
            rate=parse_hz(section.get("rate", "2.4M")),
            seconds=float(section.get("seconds", 1.0)),
            every=float(section.get("every", 60.0)),
            gain=None if section.get("gain") is None else float(section["gain"]),
            hunt=bool(section.get("hunt", False)),
            keep_recordings=bool(section.get("keep_recordings", False)),
            lead=float(section.get("lead", 3.0)),
            max_offset=float(section.get("max_offset", 0.05)),
            format=str(section.get("format", "ci16")),
        )
    except (TypeError, ValueError) as exc:
        raise cfg.ConfigError(f"tdoa: {exc}") from None
    if not 0.05 <= hc.seconds <= 30:
        raise cfg.ConfigError("tdoa: seconds must be between 0.05 and 30")
    if hc.every < max(5.0, hc.seconds * 2):
        raise cfg.ConfigError("tdoa: every must be at least 5 s and twice `seconds`")
    if not 0.5 <= hc.lead <= 60:
        raise cfg.ConfigError("tdoa: lead must be between 0.5 and 60 s")
    if not 0.001 <= hc.max_offset <= 1:
        raise cfg.ConfigError("tdoa: max_offset must be between 0.001 and 1 s")
    if hc.format not in ("ci8", "ci16", "cf32"):
        raise cfg.ConfigError("tdoa: format must be ci8, ci16 or cf32")
    if hc.every < hc.seconds * 2 + hc.lead:
        raise cfg.ConfigError("tdoa: every must leave room for `lead` and twice `seconds`")
    return hc


def read_nodes(path: Path) -> dict:
    """Names and positions from the nodes file, for the map."""
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)

    def places(table: dict) -> list[dict]:
        out = []
        for name, d in (table or {}).items():
            try:
                out.append(
                    {
                        "name": name,
                        "lat": float(d["lat"]),
                        "lon": float(d["lon"]),
                        "device": str(d.get("device", "")),
                        "agent": str(d.get("agent", "")).rstrip("/"),
                        "token_file": str(d.get("token_file", "")),
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
        return out

    return {"nodes": places(raw.get("nodes")), "references": places(raw.get("references"))}


# ----------------------------------------------------------------- fixes log


def append_fix(path: Path, fix: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as fh:
            fh.write(json.dumps(fix, sort_keys=True) + "\n")
        return True
    except OSError:
        return False


def read_fixes(path: Path, last: int = 200) -> list[dict]:
    out: list[dict] = []
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        fix = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(fix, dict) and "lat" in fix and "lon" in fix:
                        out.append(fix)
    except FileNotFoundError:
        return []
    return out[-last:] if last else out


def summary(fix: dict) -> dict:
    """What goes into the log and the feed: the fix without per-node detail."""
    keep = (
        "time",
        "lat",
        "lon",
        "residual_m",
        "sigma_m",
        "ellipse_m",
        "ambiguous",
        "alternatives",
        "error_m",
        "frequency",
        "run",
        "map",
        "nodes",
    )
    return {k: fix[k] for k in keep if k in fix}


# -------------------------------------------------------------------- runs


def simulated_target(nodes: list[dict], k: int) -> tuple[float, float]:
    """Run k's target position for --simulate: a circle around the nodes."""
    lat0 = sum(n["lat"] for n in nodes) / len(nodes)
    lon0 = sum(n["lon"] for n in nodes) / len(nodes)
    a = 2 * math.pi * (k % SIM_STEPS) / SIM_STEPS
    dlat = SIM_RADIUS_M * math.sin(a) / 111_320
    dlon = SIM_RADIUS_M * math.cos(a) / (111_320 * math.cos(math.radians(lat0)))
    return lat0 + dlat, lon0 + dlon


Runner = Callable[[list[str], float], tuple[int, str]]
# http(method, url, token, json_body, timeout) -> (status, body bytes)
Http = Callable[[str, str, str | None, dict | None, float], tuple[int, bytes]]


def http(method: str, url: str, token: str | None, body: dict | None, timeout: float):
    """A request to a node's sdrbox (stdlib only). Status 0 means no answer."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("X-Sdrbox", "1")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        return 0, str(exc.reason).encode()
    except (OSError, ValueError) as exc:
        return 0, str(exc).encode()


def _detail(status: int, body: bytes) -> str:
    try:
        d = json.loads(body)
        if isinstance(d, dict) and d.get("detail"):
            return str(d["detail"])
    except ValueError:
        pass
    text = body.decode(errors="replace").strip()
    return text or f"HTTP {status}" if status else (text or "no answer")


def _token(node: dict) -> str | None:
    path = node.get("token_file")
    if not path:
        return None
    try:
        return Path(path).read_text().strip() or None
    except OSError as exc:
        raise RuntimeError(f"node {node['name']}: cannot read token_file: {exc}") from None


def node_mode(node: dict) -> str:
    if node.get("agent"):
        return "agent"
    if "remote=" in node.get("device", ""):
        return "soapyremote"
    return "local" if node.get("device") else "none"


def _soapy_host(device: str) -> tuple[str, int] | None:
    for part in device.split(","):
        if part.startswith("remote=tcp://"):
            host, _, port = part[len("remote=tcp://") :].rpartition(":")
            if host and port.isdigit():
                return host.strip("[]"), int(port)
    return None


class Hunter:
    """One fix per run(); hunt mode repeats it every `every` seconds."""

    def __init__(
        self,
        hc: HuntConfig,
        *,
        data_dir: Path,
        fixes: Path = DEFAULT_FIXES,
        manager: Any = None,
        simulate: bool = False,
        runner: Runner | None = None,
        sdrdsp_dir: Path | None = None,
        python: str | None = None,
        http: Http | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.hc = hc
        self.http = http or globals()["http"]
        self.clock = clock
        self.data_dir = Path(data_dir)
        self.fixes = fixes
        self.manager = manager
        self.simulate = simulate
        self.runner = runner
        self.prefix = [
            "env",
            f"PYTHONPATH={sdrdsp_dir or sdrdsp_jobs.default_repo_dir()}",
            python or sdrdsp_jobs.default_python(),
            "-m",
            "sdrdsp",
            "tdoa",
        ]
        self.runs = 0
        self.last_error: str | None = None
        self.last_run: float | None = None
        self._lock = threading.Lock()  # one run at a time
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- radios --------------------------------------------------------------
    def local_devices(self, nodes: list[dict]) -> list[str]:
        """Keys of the radios (the PC's and edge nodes') that the nodes file uses."""
        if self.manager is None:
            return []
        keys = []
        for r in self.manager.resolved.values():
            dev = r.device
            if dev is None or not dev.serial:
                continue
            if any(f"serial={dev.serial}" in n["device"] for n in nodes):
                keys.append(dev.key)
        return keys

    def _take(self, keys: list[str]) -> None:
        taken = []
        try:
            for k in keys:
                self.manager.leases.acquire(k, OWNER)
                taken.append(k)
        except DeviceBusy as exc:
            for k in taken:
                self.manager.leases.release(k, OWNER)
            raise RuntimeError(f"radio busy: {exc}") from None

    def _give(self, keys: list[str]) -> None:
        for k in keys:
            self.manager.leases.release(k, OWNER)

    # -- one run -------------------------------------------------------------
    def run(self) -> dict:
        """Record, locate, log. Returns the fix, or {"error": ...}."""
        if not self._lock.acquire(blocking=False):
            return {"error": "a run is already in progress"}
        try:
            return self._run()
        finally:
            self._lock.release()

    def _run(self) -> dict:
        runner = self.runner or bench.run
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder = self.data_dir / "tdoa" / f"{stamp}-{self.runs:04d}"
        self.last_run = time.time()
        try:
            nodes = read_nodes(self.hc.nodes)["nodes"]
        except (OSError, tomllib.TOMLDecodeError) as exc:
            return self._fail(f"nodes file {self.hc.nodes}: {exc}")
        agents = [n for n in nodes if n["agent"]]
        locate = [*self.prefix, "locate", str(self.hc.nodes), str(folder)]
        if agents:
            locate += ["--max-offset", f"{self.hc.max_offset:g}"]
        keys: list[str] = []
        record: list[str] | None
        if self.simulate:
            lat, lon = simulated_target(nodes, self.runs)
            record = [
                *self.prefix,
                "simulate",
                str(self.hc.nodes),
                str(folder),
                "--rate",
                f"{self.hc.rate:.0f}",
                "--seconds",
                f"{min(self.hc.seconds, 0.3):g}",
                "--target",
                f"{lat:.6f},{lon:.6f}",
                "--seed",
                str(self.runs),
            ]
            if agents:  # remote nodes start when their own clock says so
                record += ["--offset-ms", f"{self.hc.max_offset * 1000 * 0.6:g}"]
            agents = []
        else:
            direct = [n for n in nodes if not n["agent"]]
            record = self._capture_cmd(folder, direct, nodes)
            keys = self.local_devices(direct)
        self.runs += 1
        try:
            asked: list[tuple] = []
            if agents:
                start_at = self.clock() + self.hc.lead
                if record is not None:
                    record += ["--start-at", f"{start_at:.6f}", "--format", self.hc.format]
                asked = self._ask_agents(agents, folder.name, start_at)
            if keys:
                self._take(keys)
            try:
                if record is not None:
                    code, out = runner(record, self.hc.seconds + self.hc.lead + 60)
                    if code != 0:
                        return self._fail(_tail(out, f"recording failed (exit {code})"))
            finally:
                if keys:
                    self._give(keys)
            if asked:
                self._fetch_agents(asked, folder)
            code, out = runner(locate, 120)
            fix = _json_event(out, "tdoa")
            if code != 0 or fix is None:
                return self._fail(_tail(out, f"locate failed (exit {code})"))
        except RuntimeError as exc:
            return self._fail(str(exc))
        finally:
            if not self.hc.keep_recordings:
                _drop_iq(folder)
        fix["run"] = folder.name
        fix.setdefault("time", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        entry = summary(fix)
        append_fix(self.fixes, entry)
        self.last_error = None
        if self.manager is not None:
            self.manager.publish(
                "tdoa",
                {
                    "text": f"TDOA fix {entry['lat']:.5f}, {entry['lon']:.5f} "
                    f"(+-{(entry.get('ellipse_m') or [0])[0]:.0f} m)",
                    **entry,
                },
            )
        return entry

    # -- recording ------------------------------------------------------------
    def _capture_cmd(self, folder: Path, direct: list[dict], nodes: list[dict]) -> list[str] | None:
        """`sdrdsp tdoa capture` for the radios the PC opens itself (local and
        SoapyRemote), or None when every node records on its own."""
        if not direct:
            return None
        cmd = [
            *self.prefix,
            "capture",
            str(self.hc.nodes),
            str(folder),
            f"{self.hc.freq:.0f}",
            "--rate",
            f"{self.hc.rate:.0f}",
            "--seconds",
            f"{self.hc.seconds:g}",
        ]
        if self.hc.gain is not None:
            cmd += ["--gain", f"{self.hc.gain:g}"]
        if len(direct) < len(nodes):
            cmd += ["--only", ",".join(n["name"] for n in direct)]
        return cmd

    def _ask_agents(self, agents: list[dict], rid: str, start_at: float) -> list[tuple]:
        """Ask every remote node to record at start_at. All or nothing: when one
        refuses, the others' recordings are cancelled (deleted once done)."""
        body = {
            "id": rid,
            "freq": self.hc.freq,
            "rate": self.hc.rate,
            "seconds": self.hc.seconds,
            "start_at": start_at,
            "format": self.hc.format,
        }
        if self.hc.gain is not None:
            body["gain"] = self.hc.gain
        asked = []
        for node in agents:
            token = _token(node)
            status, raw = self.http(
                "POST", f"{node['agent']}/api/tdoa-node/record", token, body, 10
            )
            if status != 202:
                for n, tok in asked:
                    self.http("DELETE", f"{n['agent']}/api/tdoa-node/record/{rid}", tok, None, 5)
                raise RuntimeError(f"node {node['name']}: {_detail(status, raw)}")
            asked.append((node, token))
        return [(n, tok, rid) for n, tok in asked]

    def _fetch_agents(self, asked: list[tuple], folder: Path) -> None:
        """Wait for each node's recording, download it as <node>.sigmf-*, delete it there."""
        folder.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.hc.lead + self.hc.seconds + 60
        for node, token, rid in asked:
            base = f"{node['agent']}/api/tdoa-node/record/{rid}"
            while True:
                status, raw = self.http("GET", base, token, None, 10)
                if status != 200:
                    raise RuntimeError(f"node {node['name']}: {_detail(status, raw)}")
                rec = json.loads(raw)
                if rec["state"] == "done":
                    break
                if rec["state"] == "failed":
                    raise RuntimeError(f"node {node['name']}: {rec.get('error') or 'failed'}")
                if time.monotonic() > deadline:
                    raise RuntimeError(f"node {node['name']}: recording not ready in time")
                time.sleep(0.5)
            for name in rec["files"]:
                status, raw = self.http(
                    "GET", f"{base}/{urllib.parse.quote(name)}", token, None, 300
                )
                if status != 200:
                    raise RuntimeError(f"node {node['name']}: download {name}: HTTP {status}")
                suffix = name[name.index(".sigmf-") :]
                (folder / f"{node['name']}{suffix}").write_bytes(raw)
            self.http("DELETE", base, token, None, 10)

    # -- node health ----------------------------------------------------------
    def nodes_health(self) -> list[dict]:
        """For each node: how it records, whether it answers, the round trip,
        how far its clock is from this one, and its radio's state."""
        from concurrent.futures import ThreadPoolExecutor

        nodes = read_nodes(self.hc.nodes)["nodes"]
        if not nodes:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(nodes))) as pool:
            return list(pool.map(self._node_health, nodes))  # all nodes at once

    def _node_health(self, node: dict) -> dict:
        mode = node_mode(node)
        row: dict = {"name": node["name"], "mode": mode, "ok": True}
        if mode == "agent":
            row.update(self._agent_health(node))
        elif mode == "soapyremote":
            hp = _soapy_host(node["device"])
            if hp is None:
                row.update(ok=False, error="cannot read remote=tcp://host:port")
            else:
                t0 = time.monotonic()
                try:
                    socket.create_connection(hp, timeout=3).close()
                    row["rtt_ms"] = round((time.monotonic() - t0) * 1000, 1)
                except OSError as exc:
                    row.update(ok=False, error=f"{hp[0]}:{hp[1]}: {exc}")
        elif mode == "none":
            row.update(ok=False, error="no device or agent in the nodes file")
        return row

    def _agent_health(self, node: dict) -> dict:
        try:
            token = _token(node)
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        t0 = self.clock()
        m0 = time.monotonic()
        status, raw = self.http("GET", f"{node['agent']}/api/tdoa-node", token, None, 5)
        rtt = time.monotonic() - m0
        if status != 200:
            return {"ok": False, "error": _detail(status, raw), "agent": node["agent"]}
        st = json.loads(raw)
        # NTP-style: the node read its clock about halfway through the round trip.
        offset = float(st.get("time", 0)) - (t0 + rtt / 2)
        clock = st.get("clock") or {}
        problems = []
        if st.get("problem"):
            problems.append(st["problem"])
        if st.get("busy"):
            problems.append(f"radio busy ({st['busy']})")
        if abs(offset) > self.hc.max_offset / 2:
            problems.append(f"clock {offset * 1000:+.0f} ms from this PC")
        if clock and not clock.get("ok"):
            problems.append(f"chrony: {clock.get('error') or clock.get('leap') or 'not synced'}")
        return {
            "ok": not problems,
            "agent": node["agent"],
            "rtt_ms": round(rtt * 1000, 1),
            "clock_offset_ms": round(offset * 1000, 1),
            "chrony": clock,
            "radio": st.get("radio"),
            "error": "; ".join(problems) or None,
        }

    def _fail(self, why: str) -> dict:
        self.last_error = why
        return {"error": why}

    # -- hunt mode -----------------------------------------------------------
    @property
    def hunting(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.hunting:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="tdoa-hunt", daemon=True)
        self._thread.start()

    def stop(self, wait: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(wait)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            self.run()
            self._stop.wait(max(0.0, self.hc.every - (time.monotonic() - t0)))

    def status(self) -> dict:
        return {
            "hunting": self.hunting,
            "every": self.hc.every,
            "freq": self.hc.freq,
            "runs": self.runs,
            "last_run": self.last_run,
            "last_error": self.last_error,
            "simulate": self.simulate,
        }


def _json_event(output: str, event: str) -> dict | None:
    for line in reversed(output.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("event") == event:
                return d
    return None


def _tail(output: str, default: str) -> str:
    lines = [ln for ln in output.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else default


def _drop_iq(folder: Path) -> None:
    """Keep the map, the GeoJSON and the metadata; drop the bulky samples."""
    if not folder.is_dir():
        return
    for f in folder.glob("*.sigmf-data"):
        f.unlink(missing_ok=True)
    if not any(folder.iterdir()):
        shutil.rmtree(folder, ignore_errors=True)


# --------------------------------------------------------------------- CLI


def _hunter(args, out) -> Hunter | None:
    conf = cfg.load(args.config)
    hc = parse(conf.sections.get("tdoa"))
    if hc is None:
        out.write("error: no `tdoa:` section in the stations file (see docs/tdoa.md)\n")
        return None
    return Hunter(
        hc,
        data_dir=Path(args.data_dir),
        fixes=Path(args.fixes),
        simulate=args.simulate is not None,
    )


def _line(fix: dict) -> str:
    if "error" in fix:
        return f"error: {fix['error']}"
    ell = fix.get("ellipse_m") or [None]
    extra = f", {fix['error_m']} m from the truth" if "error_m" in fix else ""
    amb = ", AMBIGUOUS" if fix.get("ambiguous") else ""
    size = f"+-{ell[0]:.0f} m" if ell[0] is not None else "no ellipse"
    return f"{fix.get('time', '')}  {fix['lat']:.5f}, {fix['lon']:.5f}  {size}{amb}{extra}"


def _node_line(row: dict) -> str:
    bits = [f"{row['name']:<12}", f"{row['mode']:<11}", "ok  " if row["ok"] else "FAIL"]
    if "rtt_ms" in row:
        bits.append(f"round trip {row['rtt_ms']:.0f} ms")
    if "clock_offset_ms" in row:
        bits.append(f"clock {row['clock_offset_ms']:+.1f} ms")
    if row.get("error"):
        bits.append(row["error"])
    return "  ".join(bits)


def cmd_tdoa(args, out) -> int:
    try:
        if args.tdoa_cmd == "fixes":
            fixes = read_fixes(Path(args.fixes), args.last)
            if args.json:
                out.write(json.dumps(fixes, indent=2) + "\n")
            else:
                out.write("\n".join(_line(f) for f in fixes) + "\n" if fixes else "No fixes yet.\n")
            return 0
        hunter = _hunter(args, out)
        if hunter is None:
            return 2
        if args.tdoa_cmd == "nodes":
            rows = hunter.nodes_health()
            if args.json:
                out.write(json.dumps(rows, indent=2) + "\n")
            else:
                out.write("\n".join(_node_line(r) for r in rows) + "\n")
            return 0 if all(r["ok"] for r in rows) else 1
        count = 1 if args.tdoa_cmd == "run" else args.count
        out.write(
            f"Locating on {format_hz(hunter.hc.freq)} with {hunter.hc.nodes}"
            + (f", {count} runs {hunter.hc.every:g} s apart" if count > 1 else "")
            + "...\n"
        )
        failed = 0
        for i in range(count):
            t0 = time.monotonic()
            fix = hunter.run()
            out.write(_line(fix) + "\n")
            failed += "error" in fix
            if i < count - 1:
                time.sleep(max(0.0, hunter.hc.every - (time.monotonic() - t0)))
        return 1 if failed == count else 0
    except (cfg.ConfigError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2


def add_commands(sub) -> None:
    p = sub.add_parser("tdoa", help="locate a transmitter from several nodes (hunt mode)")
    p.add_argument("--fixes", default=str(DEFAULT_FIXES), help="fixes log (JSON lines)")
    p.add_argument("--data-dir", default="/srv/sdr", help="recordings go in <data-dir>/tdoa")
    tsub = p.add_subparsers(dest="tdoa_cmd", required=True)
    tsub.add_parser("run", help="record on every node and locate once").set_defaults(func=cmd_tdoa)
    h = tsub.add_parser("hunt", help="locate again and again, `every` seconds apart")
    h.add_argument("--count", type=int, default=10)
    h.set_defaults(func=cmd_tdoa)
    n = tsub.add_parser("nodes", help="does each node answer, its clock, its radio")
    n.add_argument("--json", action="store_true")
    n.set_defaults(func=cmd_tdoa)
    f = tsub.add_parser("fixes", help="the latest fixes")
    f.add_argument("--last", type=int, default=20)
    f.add_argument("--json", action="store_true")
    f.set_defaults(func=cmd_tdoa)


# --------------------------------------------------------------- dashboard


def make_extension(args, config, manager):
    from fastapi import HTTPException

    from .extensions import Extension

    hc = parse(config.sections.get("tdoa"))
    if hc is None:
        return None
    fixes = Path(getattr(args, "tdoa_fixes", None) or DEFAULT_FIXES)
    hunter = Hunter(
        hc,
        data_dir=manager.settings.data_dir,
        fixes=fixes,
        manager=manager,
        simulate=getattr(args, "simulate", None) is not None,
    )

    class Tdoa(Extension):
        name = "tdoa"
        script = "tdoa.js"
        page = "track"

        def __init__(self):
            self.hunter = hunter

        def start(self):
            if hc.hunt:
                hunter.start()

        def stop(self):
            hunter.stop()

        def routes(self, app):
            @app.get("/api/tdoa")
            def tdoa(last: int = 200):
                try:
                    places = read_nodes(hc.nodes)
                except (OSError, tomllib.TOMLDecodeError) as exc:
                    places = {"nodes": [], "references": [], "error": str(exc)}
                for n in places["nodes"]:
                    n.pop("device", None)
                    n.pop("token_file", None)
                    n["mode"] = "agent" if n.pop("agent", "") else "direct"
                return {
                    **hunter.status(),
                    **places,
                    "fixes": read_fixes(fixes, max(1, min(last, 2000))),
                }

            @app.get("/api/tdoa/nodes")
            def nodes_health():
                try:
                    return {"nodes": hunter.nodes_health()}
                except (OSError, tomllib.TOMLDecodeError) as exc:
                    raise HTTPException(503, f"nodes file: {exc}") from None

            @app.post("/api/tdoa/hunt")
            def hunt(on: bool = True):
                hunter.start() if on else hunter.stop()
                return hunter.status()

            @app.post("/api/tdoa/run")
            def run_once():
                if hunter.hunting:
                    raise HTTPException(409, "hunt mode is on: it makes the runs")
                threading.Thread(target=hunter.run, name="tdoa-run", daemon=True).start()
                return {"started": True}

        def status(self):
            return {"hunting": hunter.hunting, "runs": hunter.runs}

    return Tdoa()


def add_serve_args(parser) -> None:
    parser.add_argument("--tdoa-fixes", default=str(DEFAULT_FIXES), help="TDOA fixes log")
