"""Clock calibration of several 1090 MHz receivers against aircraft (ADS-B).

Aircraft broadcast their own GPS position about twice a second. When the
same position frame reaches several nodes (the PC and Raspberry Pi edge
nodes, each running readsb), the expected difference in arrival time is
known from geometry. What the timestamps show beyond that is the nodes'
clock offset and drift. This is how MLAT networks keep receivers in sync
without GPS at each site, and it gives a free truth source:

    1. sync      offset, drift (ppm) and timing noise (ns) of every node
                 against the first; a node on the 10 MHz GPS reference shows
                 ~0 ppm drift against another one
    2. validate  half the aircraft are held out of the fit; their positions
                 are then solved from time differences alone (TDOA, with the
                 altitude they report) and compared with what they broadcast:
                 the error in metres is what the TDOA system can do

    sdrdsp adsb-sync simulate nodes.toml frames.jsonl     synthetic frames, known clocks
    sdrdsp adsb-sync record   nodes.toml frames.jsonl     read each node's Beast port
    sdrdsp adsb-sync analyse  nodes.toml frames.jsonl     sync + validation report
    sdrdsp adsb-sync echoes   nodes.toml frames.jsonl     who was heard by a longer way

The nodes file is the TDOA one (sdrdsp/tdoa.py); for ADS-B each node also
names its Beast port: beast = "192.168.1.20:30005". Three nodes are the
minimum for validation; nodes a few kilometres apart work far better than
nodes on one roof.
"""

from __future__ import annotations

import json
import math
import socket
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import geo, modes, tdoa

C = geo.C


@dataclass
class Heard:
    node: str
    host_time: float  # wall clock when the frame arrived over the network (s)
    ticks: int  # node's 12 MHz arrival counter
    msg: bytes


@dataclass
class Sighting:
    """One transmission heard by two or more nodes, with where the aircraft was."""

    address: str
    position: np.ndarray  # ENU metres
    times: dict[str, float]  # node -> arrival counter (s)
    host: float = 0.0  # wall clock of the first arrival (s)


@dataclass
class NodeClock:
    node: str
    offset_s: float  # counter offset against the reference node
    drift_ppm: float  # clock rate difference against the reference node
    rms_ns: float  # timing noise after the fit
    count: int
    outliers: int = 0

    def to_ref(self, t: float) -> float:
        """This node's counter time on the reference node's time line."""
        return (t - self.offset_s) / (1 + self.drift_ppm * 1e-6)


@dataclass
class Report:
    reference: str
    clocks: dict[str, NodeClock]
    sightings: int
    errors_m: list[float] = field(default_factory=list)
    ranges_m: list[float] = field(default_factory=list)  # aircraft distance from the nodes' centre

    def by_range(self) -> list[dict]:
        """Median error per distance band: geometry, not timing, dominates far out."""
        out = []
        err, rng = np.array(self.errors_m), np.array(self.ranges_m)
        for lo, hi in ((0, 10e3), (10e3, 30e3), (30e3, 100e3), (100e3, 1e9)):
            sel = (rng >= lo) & (rng < hi)
            if sel.any():
                out.append(
                    {
                        "from_km": lo / 1e3,
                        "to_km": None if hi >= 1e9 else hi / 1e3,
                        "fixes": int(sel.sum()),
                        "median_m": round(float(np.median(err[sel])), 1),
                    }
                )
        return out

    def to_dict(self) -> dict:
        err = np.array(self.errors_m)
        return {
            "event": "adsb_sync",
            "reference": self.reference,
            "sightings": self.sightings,
            "clocks": {
                n: {
                    "offset_s": round(c.offset_s, 9),
                    "drift_ppm": round(c.drift_ppm, 4),
                    "rms_ns": round(c.rms_ns, 1),
                    "count": c.count,
                    "outliers": c.outliers,
                }
                for n, c in self.clocks.items()
            },
            "validation": {
                "fixes": len(err),
                "median_m": round(float(np.median(err)), 1) if len(err) else None,
                "p90_m": round(float(np.percentile(err, 90)), 1) if len(err) else None,
                "by_range": self.by_range(),
            },
        }

    def markdown(self) -> str:
        lines = [
            f"### ADS-B clock sync against {self.reference} ({self.sightings} shared frames)",
            "",
            "| Node | Offset | Drift | Timing noise | Frames | Outliers |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for n, c in self.clocks.items():
            lines.append(
                f"| {n} | {c.offset_s * 1e6:+.3f} us | {c.drift_ppm:+.3f} ppm | "
                f"{c.rms_ns:.0f} ns ({c.rms_ns * 0.3:.0f} m) | {c.count} | {c.outliers} |"
            )
        d = self.to_dict()["validation"]
        lines.append("")
        if d["fixes"]:
            lines.append(
                f"Held-out aircraft solved by TDOA: {d['fixes']} fixes, median error "
                f"{d['median_m']} m, 90 % under {d['p90_m']} m."
            )
            lines += ["", "| Aircraft distance | Fixes | Median error |", "| --- | --- | --- |"]
            for b in d["by_range"]:
                to = f"{b['to_km']:g} km" if b["to_km"] else "more"
                lines.append(f"| {b['from_km']:g} to {to} | {b['fixes']} | {b['median_m']} m |")
        else:
            lines.append("No validation: it needs frames heard by 3 nodes or more.")
        return "\n".join(lines) + "\n"


# --------------------------------------------------------------------- pairing


def sightings(heard: list[Heard], frame: geo.Frame, window_s: float = 2.0) -> list[Sighting]:
    """Group identical position frames heard by several nodes; decode positions."""
    groups: dict[bytes, list[Heard]] = defaultdict(list)
    for h in heard:
        if modes.is_airborne_position(h.msg) and modes.crc_ok(h.msg):
            groups[h.msg].append(h)
    tracker = modes.Tracker()
    out = []
    for msg, hs in sorted(groups.items(), key=lambda kv: min(h.host_time for h in kv[1])):
        t0 = min(h.host_time for h in hs)
        hs = [h for h in hs if h.host_time - t0 <= window_s]
        pos = tracker.update(msg, t0)
        alt = modes.altitude_ft(msg)
        by_node = {}
        for h in hs:
            by_node.setdefault(h.node, h.ticks / modes.BEAST_TICKS)
        if pos is None or alt is None or len(by_node) < 2:
            continue
        enu = frame.enu(pos[0], pos[1], alt * modes.FT)
        out.append(Sighting(modes.icao(msg), enu, by_node, t0))
    return out


def _fit(x: np.ndarray, y: np.ndarray) -> tuple[float, float, np.ndarray, int]:
    """y = a + b x with 3-sigma outlier rejection: (a, b, residuals, outliers)."""
    keep = np.ones(len(x), bool)
    x0 = x.mean()
    for _ in range(5):
        b, a = np.polyfit(x[keep] - x0, y[keep], 1)
        res = y - (a + b * (x - x0))
        sd = max(float(np.std(res[keep])), 1e-9)
        new = np.abs(res) <= 3 * sd
        if new.sum() < 3 or (new == keep).all():
            break
        keep = new
    a = a - b * x0
    return float(a), float(b), res[keep], int((~keep).sum())


def fit_clocks(
    sights: list[Sighting], nodes: dict[str, np.ndarray], reference: str
) -> dict[str, NodeClock]:
    """Offset and drift of every node against `reference`, from shared frames."""
    clocks = {reference: NodeClock(reference, 0.0, 0.0, 0.0, len(sights))}
    for name, pos in nodes.items():
        if name == reference:
            continue
        xs, ys = [], []
        for s in sights:
            if reference in s.times and name in s.times:
                d_ref = np.linalg.norm(s.position - nodes[reference]) / C
                d_n = np.linalg.norm(s.position - pos) / C
                xs.append(s.times[reference] - d_ref)  # transmit time, reference clock
                ys.append(s.times[name] - d_n)  # transmit time, this node's clock
        if len(xs) < 3:
            continue
        a, b, res, outl = _fit(np.array(xs), np.array(ys))
        clocks[name] = NodeClock(
            name, a, (b - 1) * 1e6, float(np.sqrt(np.mean(res**2))) * 1e9, len(res), outl
        )
    return clocks


def validate(
    sights: list[Sighting], nodes: dict[str, np.ndarray], clocks: dict[str, NodeClock]
) -> list[tuple[float, float]]:
    """(distance from the nodes' centre, horizontal error) in metres of TDOA fixes
    of sightings heard by three or more synced nodes."""
    errors = []
    centre = np.mean(list(nodes.values()), axis=0)
    for s in sights:
        names = [n for n in nodes if n in s.times and n in clocks]
        if len(names) < 3:
            continue
        t = np.array([clocks[n].to_ref(s.times[n]) for n in names])
        pos = np.array([nodes[n] for n in names])
        rd = (t[1:] - t[0]) * C
        try:
            fix = tdoa.solve(pos, rd, z=float(s.position[2]), sigma_m=100.0, extent=150_000)
        except (ValueError, np.linalg.LinAlgError):
            continue
        errors.append(
            (
                float(np.linalg.norm(s.position[:2] - centre[:2])),
                float(np.linalg.norm(fix.position[:2] - s.position[:2])),
            )
        )
    return errors


def analyse(heard: list[Heard], setup: tdoa.Setup, reference: str | None = None) -> Report:
    frame = setup.frame()
    nodes = {n.name: frame.enu(n.lat, n.lon, n.alt) for n in setup.nodes}
    reference = reference or setup.nodes[0].name
    if reference not in nodes:
        raise ValueError(f"no node named {reference!r}")
    sights = sightings(heard, frame)
    if not sights:
        raise ValueError("no position frame was heard by two nodes or more")
    # Fit on half the aircraft, validate on the other half.
    addresses = sorted({s.address for s in sights})
    held = set(addresses[1::2])
    fit_set = [s for s in sights if s.address not in held] or sights
    test_set = [s for s in sights if s.address in held]
    clocks = fit_clocks(fit_set, nodes, reference)
    rep = Report(reference, clocks, len(sights))
    found = validate(test_set, nodes, clocks)
    rep.ranges_m = [r for r, _ in found]
    rep.errors_m = [e for _, e in found]
    return rep


# ------------------------------------------------------------------ recording


def save(heard: list[Heard], path: Path) -> None:
    with open(path, "w") as fh:
        for h in heard:
            fh.write(
                json.dumps(
                    {
                        "node": h.node,
                        "host": round(h.host_time, 6),
                        "ticks": h.ticks,
                        "msg": h.msg.hex(),
                    }
                )
                + "\n"
            )


def load(path: Path) -> list[Heard]:
    out = []
    with open(path) as fh:
        for line in fh:
            if line.strip():
                d = json.loads(line)
                out.append(Heard(d["node"], d["host"], int(d["ticks"]), bytes.fromhex(d["msg"])))
    return out


def record(beasts: dict[str, str], seconds: float, connect=socket.create_connection) -> list[Heard]:
    """Read every node's Beast port for `seconds`; keep DF17 position frames."""
    import selectors

    sel = selectors.DefaultSelector()
    decoders = {}
    for node, addr in beasts.items():
        host, _, port = addr.rpartition(":")
        sock = connect((host, int(port)), 10)
        sock.setblocking(False)
        sel.register(sock, selectors.EVENT_READ, node)
        decoders[node] = modes.BeastDecoder()
    heard: list[Heard] = []
    end = time.monotonic() + seconds
    try:
        while time.monotonic() < end:
            for key, _ in sel.select(timeout=0.5):
                data = key.fileobj.recv(65536)
                now = time.time()
                if not data:
                    raise ConnectionError(f"{key.data}: Beast connection closed")
                for f in decoders[key.data].feed(data):
                    if modes.is_airborne_position(f.msg):
                        heard.append(Heard(key.data, now, f.ticks, f.msg))
    finally:
        for key in list(sel.get_map().values()):
            key.fileobj.close()
    return heard


# ----------------------------------------------------------------- simulation


def simulate(
    setup: tdoa.Setup,
    seconds: float = 120.0,
    aircraft: int = 10,
    drift_ppm: dict[str, float] | None = None,
    jitter_ns: float = 80.0,
    seed: int = 3,
    radius_km: tuple[float, float] = (5.0, 60.0),
    echo: dict[str, tuple[int, float, float, float]] | None = None,
    position_error_m: tuple[float, float, float] = (0.0, 0.0, 0.0),
    warming_ppm: float = 0.0,
) -> tuple[list[Heard], dict[str, tuple[float, float]]]:
    """Frames as each node would timestamp them, and the true (offset, drift).

    Aircraft fly straight at 230 m/s, 3-11 km up, radius_km from the centre; each sends a
    position frame every 0.5 s, even and odd in turn. Every node's counter
    starts at a random moment and runs drift_ppm fast; arrival times get
    jitter_ns of noise and are rounded to the 12 MHz tick.

    `echo` names nodes that hear one aircraft by a longer way: (address, from,
    to in seconds, extra metres). `position_error_m` is what aircraft report
    beside where they are. `warming_ppm` is how far the rate of every counter
    but the first one's moves over the recording.
    """
    rng = np.random.default_rng(seed)
    frame = setup.frame()
    nodes = {n.name: frame.enu(n.lat, n.lon, n.alt) for n in setup.nodes}
    ref = setup.nodes[0].name
    drift_ppm = drift_ppm or {n: (0.0 if n == ref else float(rng.uniform(-2, 2))) for n in nodes}
    starts = {n: (0.0 if n == ref else float(rng.uniform(1, 500))) for n in nodes}
    truth = {}
    for n in nodes:
        e = drift_ppm.get(n, 0.0) * 1e-6
        # counter = (T + start) (1 + e); against the reference: offset start(1+e), slope 1+e
        truth[n] = (starts[n] * (1 + e), drift_ppm.get(n, 0.0))
    heard = []
    for k in range(aircraft):
        addr = 0x4B0000 + k * 0x111
        r = rng.uniform(radius_km[0] * 1e3, radius_km[1] * 1e3)
        th = rng.uniform(0, 2 * math.pi)
        p0 = np.array([r * math.cos(th), r * math.sin(th), rng.uniform(3000, 11000)])
        hd = rng.uniform(0, 2 * math.pi)
        v = np.array([230 * math.cos(hd), 230 * math.sin(hd), 0.0])
        t = rng.uniform(0, 0.5)
        odd = 0
        while t < seconds:
            p = p0 + v * t
            lat, lon, _ = frame.geodetic(p)
            alt_ft = round(p[2] / modes.FT / 25) * 25
            msg = modes.encode_position(addr, lat, lon, alt_ft, odd)
            # The receiver sees the altitude as encoded; keep geometry consistent.
            p_tx = frame.enu(lat, lon, alt_ft * modes.FT) - np.array(position_error_m)
            for n, q in nodes.items():
                arrival = t + np.linalg.norm(p_tx - q) / C + rng.normal(0, jitter_ns * 1e-9)
                who, since, until, extra = (echo or {}).get(n, (None, 0, 0, 0))
                if who == addr and since <= t <= until:
                    arrival += extra / C
                e = drift_ppm.get(n, 0.0) * 1e-6
                count = (arrival + starts[n]) * (1 + e)
                if n != ref:
                    count += warming_ppm * 1e-6 * t * t / (2 * seconds)
                ticks = round(count * modes.BEAST_TICKS)
                heard.append(Heard(n, t + rng.uniform(0.005, 0.08), ticks, msg))
            t += 0.5
            odd ^= 1
    heard.sort(key=lambda h: h.host_time)
    return heard, truth


# ----------------------------------------------------------------- command line


def _beasts(setup: tdoa.Setup, path) -> dict[str, str]:
    with open(path, "rb") as fh:
        import tomllib

        raw = tomllib.load(fh)
    out = {}
    for name, d in (raw.get("nodes") or {}).items():
        if "beast" not in d:
            raise ValueError(f'node {name} has no beast = "host:30005" in {path}')
        out[name] = str(d["beast"])
    return out


def _echo_of(text: str | None, setup: tdoa.Setup, seconds: float) -> dict | None:
    """--echo NODE:METRES: the first aircraft, in the middle third of the recording."""
    if not text:
        return None
    node, _, metres = text.rpartition(":")
    try:
        extra = float(metres)
    except ValueError:
        extra = 0.0
    if node not in [n.name for n in setup.nodes] or not 0 < extra < 1e6:
        raise ValueError(f"--echo is NODE:METRES with a node of the file, got {text!r}")
    return {node: (0x4B0000, seconds / 3, seconds * 2 / 3, extra)}


def cmd(args) -> int:
    setup = tdoa.load_setup(args.nodes, least=2)
    path = Path(args.frames)
    if args.adsb_cmd == "simulate":
        lo, _, hi = args.radius_km.partition(":")
        heard, truth = simulate(
            setup,
            args.seconds,
            args.aircraft,
            radius_km=(float(lo), float(hi or lo)),
            echo=_echo_of(args.echo, setup, args.seconds),
        )
        save(heard, path)
        print(json.dumps({"event": "adsb_simulate", "frames": len(heard), "truth": truth}))
        return 0
    if args.adsb_cmd == "record":
        heard = record(_beasts(setup, args.nodes), args.seconds)
        save(heard, path)
        print(json.dumps({"event": "adsb_record", "frames": len(heard)}))
        return 0
    if args.adsb_cmd == "echoes":
        from . import echoes

        found = echoes.find(load(path), setup, args.reference)
        print(found.markdown() if args.markdown else json.dumps(found.to_dict()))
        return 0
    rep = analyse(load(path), setup, args.reference)
    print(rep.markdown() if args.markdown else json.dumps(rep.to_dict()))
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("adsb-sync", help="clock offsets and drift from aircraft; TDOA truth test")
    asub = p.add_subparsers(dest="adsb_cmd", required=True)
    for name, helptext in (
        ("simulate", "write synthetic frames from nodes with known clocks"),
        ("record", "read each node's Beast port (readsb, port 30005)"),
        ("analyse", "fit each node's clock and test TDOA on held-out aircraft"),
        ("echoes", "aircraft that one node heard by a longer way (a reflection)"),
    ):
        sp = asub.add_parser(name, help=helptext)
        sp.add_argument("nodes", help="nodes file (TOML), as for sdrdsp tdoa")
        sp.add_argument("frames", help="frames file (JSON lines)")
        if name in ("simulate", "record"):
            sp.add_argument("--seconds", type=float, default=120.0)
        if name == "simulate":
            sp.add_argument("--aircraft", type=int, default=10)
            sp.add_argument(
                "--radius-km", default="5:60", help="aircraft distance from the nodes, min:max"
            )
            sp.add_argument(
                "--echo",
                metavar="NODE:METRES",
                help="let this node hear the first aircraft by a longer way for a while",
            )
        if name in ("analyse", "echoes"):
            sp.add_argument("--reference", help="node whose clock is the time line")
            sp.add_argument("--markdown", action="store_true", help="table instead of JSON")
        sp.set_defaults(fn=cmd)
