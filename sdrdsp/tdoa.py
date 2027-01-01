"""TDOA: locate a transmitter from the differences in when it reaches each node.

A node is a radio at a known place: the PC, a Raspberry Pi edge node. Each
records the same stretch of spectrum. The same signal reaches the nodes at
slightly different times; cross-correlating the recordings gives those time
differences (TDOA), and each difference puts the transmitter on a hyperbola.
Where the hyperbolas cross is the transmitter.

The hard part is the clocks. A radio on the 10 MHz GPS reference keeps its
sample rate exact, so recordings do not drift apart, but nothing tells two
nodes on which sample their recording started. A **reference transmitter**
at a known place, inside the same recording, fixes that: its own time
differences are known from geometry, so whatever more was measured is the
start offset of each node, and it is taken off the target's differences.
DAB+ and DVB-T transmitters are ideal references (wide, always on, known
sites). This is the approach of the TDoA thesis with RTL-SDRs and of
KiwiSDR's TDoA (GPS timestamps instead of a reference).

    sdrdsp tdoa simulate nodes.toml /tmp/tdoa            synthetic recordings
    sdrdsp tdoa capture  nodes.toml /tmp/tdoa 194.064M   record on every node at once
    sdrdsp tdoa locate   nodes.toml /tmp/tdoa            time differences, position, map

The nodes file (TOML; it holds positions, so keep real ones out of git):

    [nodes.pc]
    lat = 47.0012
    lon = 8.0021
    alt = 450
    device = "rtlsdr:serial=00000001"      # for `capture`; remote radios work too

    [references.dab]                       # a transmitter at a known place
    lat = 47.03
    lon = 8.05
    offset = "-600k"                       # where it sits in the recording
    bandwidth = "1.5M"

    [target]                               # what to locate
    offset = "+400k"
    bandwidth = "200k"

Accuracy is a fraction of a sample at best: one sample at 2.4 MS/s is
125 m of path. Wide signals, nodes kilometres apart and a target inside the
nodes' polygon give the best fixes; see docs/tdoa.md.
"""

from __future__ import annotations

import json
import math
import time
import tomllib
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import geo, streamloss

C = geo.C
CHECK = 1 << 17  # samples read at a time behind a recording that ended late, and dropped
MAX_SILENT = 5  # reads of a second each without a sample: the radio is gone


# ------------------------------------------------------------------ signal side


def bandpass(x: np.ndarray, rate: float, offset: float, bandwidth: float) -> np.ndarray:
    """Keep only `bandwidth` Hz around `offset` Hz (FFT mask), shifted to 0 Hz."""
    n = len(x)
    spec = np.fft.fft(x)
    f = np.fft.fftfreq(n, 1 / rate)
    spec[np.abs(f - offset) > bandwidth / 2] = 0
    y = np.fft.ifft(spec)
    return (y * np.exp(-2j * np.pi * offset * np.arange(n) / rate)).astype(np.complex64)


def _refine(corr: np.ndarray, k: int, half: int = 16, up: int = 64) -> float:
    """Sub-sample peak of the complex correlation `corr` around integer index k.

    A window of 2*half samples around the peak is interpolated `up` times by
    zero-padding its spectrum (band-limited interpolation), which is far less
    biased than fitting a parabola through three points.
    """
    n = len(corr)
    idx = (k + np.arange(-half, half)) % n
    w = corr[idx]
    spec = np.fft.fftshift(np.fft.fft(w))
    m = len(w) * up
    pad = np.zeros(m, complex)
    pad[(m - len(w)) // 2 : (m - len(w)) // 2 + len(w)] = spec
    fine = np.abs(np.fft.ifft(np.fft.ifftshift(pad)))
    j = int(np.argmax(fine))
    frac = j / up - half
    if 0 < j < m - 1:
        a, b, c = fine[j - 1], fine[j], fine[j + 1]
        den = a - 2 * b + c
        if den != 0:
            frac += 0.5 * (a - c) / den / up
    return float(k + frac)


def xcorr_delay(
    a: np.ndarray, b: np.ndarray, rate: float, max_lag: float | None = None, phat: bool = False
) -> tuple[float, float]:
    """How much later `b` has the signal than `a` (seconds), and the peak quality.

    Quality is the correlation peak over the median of the correlation
    magnitude: above ~10 the peak is clear. With phat the cross spectrum is
    whitened (GCC-PHAT), which sharpens the peak of wide signals in clean
    noise; leave it off for narrow signals.
    """
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    m = 1 << math.ceil(math.log2(2 * n))
    cross = np.fft.fft(b, m) * np.conj(np.fft.fft(a, m))
    if phat:
        cross = cross / np.maximum(np.abs(cross), 1e-20)
    corr = np.fft.ifft(cross)
    r = np.abs(corr)
    lags = np.fft.fftfreq(m, 1 / m).astype(int)  # 0, 1, ..., -1
    if max_lag is not None:
        r = np.where(np.abs(lags) <= max_lag * rate, r, 0.0)
    i = int(np.argmax(r))
    quality = float(r[i] / (np.median(r[r > 0]) + 1e-30)) if np.any(r > 0) else 0.0
    tau = _refine(corr, i) - (m if lags[i] < 0 else 0)
    return tau / rate, quality


@dataclass
class Delay:
    seconds: float  # median over segments
    spread: float  # standard deviation over segments (s)
    quality: float  # median peak quality
    segments: int


def _delay_step(recent, rate: float, duration: float) -> float:
    """A sustained change of peak is unsafe even when neither radio flags loss.

    Three strong segments on each side; ignore the transition segment. Smooth
    clock drift, a single bad peak and a pause in reception are insufficient.
    """
    if len(recent) < 7 or any(q < 10 for i, (_, q) in enumerate(recent) if i != 3):
        return 0.0
    before = [recent[i][0] for i in (0, 1, 2)]
    after = [recent[i][0] for i in (4, 5, 6)]
    step = abs(sorted(before)[1] - sorted(after)[1])
    noise = max(max(before) - min(before), max(after) - min(after))
    # Four segment intervals between medians. Each radio can be off by CRYSTAL.
    limit = max(8 / rate, 50e-6, 8 * streamloss.CRYSTAL * duration, 4 * noise)
    return step if step > limit else 0.0


def segment_delays(
    a: np.ndarray,
    b: np.ndarray,
    rate: float,
    segment: float = 0.05,
    max_lag: float | None = None,
    phat: bool = False,
    min_quality: float = 6.0,
    *,
    pair: str = "recordings",
) -> Delay | None:
    """Delay of b after a, from short segments (robust to small clock drift).

    Segments whose peak quality is under min_quality (no signal at that
    moment) are dropped; None when none is left.
    """
    seg = max(1024, int(segment * rate))
    n = min(len(a), len(b)) // seg
    found = []
    recent = deque(maxlen=7)
    for i in range(n):
        s = slice(i * seg, (i + 1) * seg)
        d, q = xcorr_delay(a[s], b[s], rate, max_lag, phat)
        recent.append((d, q))
        if step := _delay_step(recent, rate, seg / rate):
            raise ValueError(
                f"{pair}: delay jumped by {streamloss.ms(step)}; check sample loss or a changed path"
            )
        if q >= min_quality:
            found.append((d, q))
    if not found:
        return None
    ds = np.array([d for d, _ in found])
    med = float(np.median(ds))
    keep = ds[np.abs(ds - med) <= max(3 * np.std(ds), 2 / rate)]
    return Delay(
        float(np.median(keep)),
        float(np.std(keep)),
        float(np.median([q for _, q in found])),
        len(found),
    )


def coarse_shift(a: np.ndarray, b: np.ndarray, rate: float, max_offset: float) -> int:
    """Whole samples by which b lags a, searched within +-max_offset seconds.

    Uses the whole overlap at once, so lags far longer than a correlation
    segment are found; the fine measurement then starts from there.
    """
    d, q = xcorr_delay(a, b, rate, max_lag=max_offset)
    if q < 6:
        raise ValueError("recordings do not overlap: the nodes did not record at the same time")
    return round(d * rate)


def _overlap(a: np.ndarray, b: np.ndarray, shift: int) -> tuple[np.ndarray, np.ndarray]:
    """a and b cut so that a[i] and b[i] line up, b lagging a by `shift` samples."""
    if shift >= 0:
        b = b[shift:]
    else:
        a = a[-shift:]
    n = min(len(a), len(b))
    return a[:n], b[:n]


# ---------------------------------------------------------------- geometry side


@dataclass
class Fix:
    position: np.ndarray  # metres in the local frame (x east, y north, z up)
    residual_m: float  # RMS of the range-difference misfit
    iterations: int
    ellipse: tuple[float, float, float] | None = None  # 1-sigma semi-axes (m), angle (deg)
    alternatives: list[np.ndarray] = field(default_factory=list)  # other local minima

    @property
    def ambiguous(self) -> bool:
        return bool(self.alternatives)


def range_differences(p: np.ndarray, nodes: np.ndarray) -> np.ndarray:
    """|p - node_i| - |p - node_0| for i >= 1 (metres)."""
    d = np.linalg.norm(nodes - p, axis=1)
    return d[1:] - d[0]


def _jacobian(p: np.ndarray, nodes: np.ndarray, dims: int) -> np.ndarray:
    v = p - nodes
    d = np.linalg.norm(v, axis=1)[:, None]
    u = v / np.maximum(d, 1e-9)
    return (u[1:] - u[0])[:, :dims]


def _grid(nodes, rd, z, extent, step):
    lo = nodes[:, :2].min(0) - extent
    hi = nodes[:, :2].max(0) + extent
    xs = np.arange(lo[0], hi[0] + step, step)
    ys = np.arange(lo[1], hi[1] + step, step)
    gx, gy = np.meshgrid(xs, ys)
    pts = np.stack([gx.ravel(), gy.ravel(), np.full(gx.size, z)], axis=1)
    d = np.linalg.norm(pts[:, None, :] - nodes[None, :, :], axis=2)
    cost = np.sum((d[:, 1:] - d[:, :1] - rd) ** 2, axis=1).reshape(gx.shape)
    return xs, ys, cost


def solve(
    nodes: np.ndarray,
    rd: np.ndarray,
    z: float | None = 0.0,
    sigma_m: float = 30.0,
    extent: float = 5000.0,
    step: float | None = None,
    start: np.ndarray | None = None,
) -> Fix:
    """Position from range differences rd (metres, node i minus node 0).

    With z set the height is fixed (a ground transmitter, or an aircraft
    whose altitude it reports) and x, y are solved; with z=None all three
    are, which needs four nodes or more. A coarse grid over the nodes' area
    plus `extent` gives the start (and spots other minima: with three nodes
    two positions can fit equally well), then Gauss-Newton refines it.
    """
    nodes = np.asarray(nodes, float)
    rd = np.asarray(rd, float)
    if nodes.shape[0] != rd.shape[0] + 1:
        raise ValueError("need one range difference per node after the first")
    dims = 2 if z is not None else 3
    if rd.shape[0] < dims:
        raise ValueError(f"need at least {dims + 1} nodes for a {dims}D fix")
    alternatives: list[np.ndarray] = []
    if start is None:
        span = float(np.ptp(nodes[:, :2], axis=0).max()) + 2 * extent
        step = step or max(span / 200, 1.0)
        xs, ys, cost = _grid(nodes, rd, 0.0 if z is None else z, extent, step)
        order = np.argsort(cost, axis=None)
        iy, ix = np.unravel_index(order[0], cost.shape)
        start = np.array([xs[ix], ys[iy], 0.0 if z is None else z])
        # Other cells as good as the best and far from it are other solutions.
        tol = max(cost.flat[order[0]] * 4, (sigma_m * 2) ** 2 * len(rd))
        for k in order[1:50]:
            if cost.flat[k] > tol:
                break
            jy, jx = np.unravel_index(k, cost.shape)
            q = np.array([xs[jx], ys[jy], start[2]])
            if np.linalg.norm(q[:2] - start[:2]) > max(10 * step, 4 * sigma_m) and all(
                np.linalg.norm(q[:2] - a[:2]) > 10 * step for a in alternatives
            ):
                alternatives.append(q)
    p = np.array(start, float)
    lam = 1e-3
    it = 0
    for it in range(1, 101):  # noqa: B007 - `it` is reported
        r = range_differences(p, nodes) - rd
        jac = _jacobian(p, nodes, dims)
        h = jac.T @ jac
        step_v = np.linalg.solve(h + lam * np.diag(np.diag(h) + 1e-12), -jac.T @ r)
        trial = p.copy()
        trial[:dims] += step_v
        if np.sum((range_differences(trial, nodes) - rd) ** 2) < np.sum(r**2):
            p, lam = trial, lam / 3
            if np.linalg.norm(step_v) < 1e-4:
                break
        else:
            lam *= 10
            if lam > 1e9:
                break
    r = range_differences(p, nodes) - rd
    fix = Fix(p, float(np.sqrt(np.mean(r**2))), it)
    jac = _jacobian(p, nodes, dims)
    try:
        cov = np.linalg.inv(jac.T @ jac) * sigma_m**2
        vals, vecs = np.linalg.eigh(cov[:2, :2])
        vals = np.maximum(vals, 0)
        angle = math.degrees(math.atan2(vecs[1, 1], vecs[0, 1]))
        fix.ellipse = (float(math.sqrt(vals[1])), float(math.sqrt(vals[0])), angle)
    except np.linalg.LinAlgError:
        fix.ellipse = None
    # Refine alternatives and keep the ones that really fit.
    for q in alternatives:
        alt = solve(nodes, rd, z, sigma_m, start=q)
        if alt.residual_m <= max(2 * fix.residual_m, sigma_m) and (
            np.linalg.norm(alt.position[:2] - p[:2]) > 4 * sigma_m
        ):
            fix.alternatives.append(alt.position)
    return fix


def hyperbola(
    nodes: np.ndarray, i: int, rd_i: float, reach: float, points: int = 721
) -> list[tuple[float, float]]:
    """Points (x, y) of the 2D curve |p - node_i| - |p - node_0| = rd_i.

    Parametrised by direction u from node i: p = node_i + r u, with
    r = (rd^2 - |D|^2) / (2 (D.u + rd)), D = node_i - node_0.
    """
    ni, n0 = nodes[i, :2], nodes[0, :2]
    dvec = ni - n0
    out = []
    for th in np.linspace(0, 2 * np.pi, points):
        u = np.array([math.cos(th), math.sin(th)])
        den = 2 * (dvec @ u + rd_i)
        if abs(den) < 1e-9:
            out.append(None)
            continue
        r = (rd_i**2 - dvec @ dvec) / den
        if r <= 0 or r - rd_i < 0 or r > reach:
            out.append(None)
            continue
        p = ni + r * u
        out.append((float(p[0]), float(p[1])))
    return out


# --------------------------------------------------------------------- nodes file


@dataclass
class Place:
    name: str
    lat: float
    lon: float
    alt: float = 0.0
    device: str = ""
    offset: float = 0.0  # references and target: where in the recording (Hz)
    bandwidth: float = 0.0


@dataclass
class Setup:
    nodes: list[Place]
    references: list[Place]
    target: Place | None
    simulate: dict

    def frame(self) -> geo.Frame:
        return geo.Frame(*geo.centre([(n.lat, n.lon, n.alt) for n in self.nodes]))


def _hz(v, default=0.0) -> float:
    from .units import parse_hz

    if v is None:
        return default
    s = str(v).strip()
    sign = -1.0 if s.startswith("-") else 1.0
    return sign * parse_hz(s.lstrip("+-"))


def _place(name: str, d: dict) -> Place:
    try:
        return Place(
            name,
            float(d["lat"]),
            float(d["lon"]),
            float(d.get("alt", 0.0)),
            str(d.get("device", "")),
            _hz(d.get("offset")),
            _hz(d.get("bandwidth"), 200e3),
        )
    except KeyError as exc:
        raise ValueError(f"{name}: missing {exc.args[0]}") from None


def load_setup(path, least: int = 3) -> Setup:
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    nodes = [_place(k, v) for k, v in (raw.get("nodes") or {}).items()]
    if len(nodes) < least:
        raise ValueError(f"{path}: this needs at least {least} nodes, found {len(nodes)}")
    refs = [_place(k, v) for k, v in (raw.get("references") or {}).items()]
    t = raw.get("target")
    target = None
    if t is not None:
        target = Place(
            "target",
            float(t.get("lat", "nan")),
            float(t.get("lon", "nan")),
            float(t.get("alt", 0.0)),
            "",
            _hz(t.get("offset")),
            _hz(t.get("bandwidth"), 200e3),
        )
    return Setup(nodes, refs, target, dict(raw.get("simulate") or {}))


# ----------------------------------------------------------------- locate a capture


@dataclass
class Result:
    fix: Fix
    delays: dict  # node -> {"target": s, "reference": s, "offset": s}
    frame: geo.Frame
    rd: np.ndarray
    nodes_enu: np.ndarray
    sigma_m: float

    def to_dict(self, names: list[str], truth: tuple | None = None) -> dict:
        lat, lon, alt = self.frame.geodetic(self.fix.position)
        out = {
            "event": "tdoa",
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "alt": round(alt, 1),
            "residual_m": round(self.fix.residual_m, 1),
            "sigma_m": round(self.sigma_m, 1),
            "ellipse_m": [round(v, 1) for v in self.fix.ellipse] if self.fix.ellipse else None,
            "ambiguous": self.fix.ambiguous,
            "alternatives": [
                [round(v, 6) for v in self.frame.geodetic(a)[:2]] for a in self.fix.alternatives
            ],
            "nodes": names,
            "delays": self.delays,
        }
        if truth is not None:
            t = self.frame.enu(*truth)
            out["error_m"] = round(float(np.linalg.norm(t[:2] - self.fix.position[:2])), 1)
        return out


def locate(
    setup: Setup,
    captures: dict[str, np.ndarray],
    rate: float,
    reference: str | None = None,
    segment: float = 0.05,
    phat: bool = False,
    max_lag: float = 2e-3,
    max_offset: float = 0.0,
) -> Result:
    """Measure the target's time differences and solve its position.

    `captures` maps node name to its recording (same rate and centre
    frequency). With a reference transmitter the start offsets are measured
    and removed; without one the recordings must be aligned already
    (PPS-tagged, or GPS-timestamped by the radio).

    Recordings started by one process line up within max_lag (2 ms). Nodes
    that each start their own recording at an agreed time (over the LAN or a
    VPN, clocks kept by NTP) can be off by tens of milliseconds: max_offset
    (seconds) first lines them up coarsely on the reference (or the target)
    over the whole span, then the fine measurement runs as usual.
    """
    if setup.target is None:
        raise ValueError("the nodes file has no [target] (offset and bandwidth to locate)")
    names = [n.name for n in setup.nodes if n.name in captures]
    if len(names) < 3:
        raise ValueError(f"recordings found for {len(names)} nodes, need 3")
    by_name = {n.name: n for n in setup.nodes}
    frame = setup.frame()
    nodes_enu = np.array([frame.enu(by_name[n].lat, by_name[n].lon, by_name[n].alt) for n in names])
    ref = None
    if setup.references:
        ref = next((r for r in setup.references if r.name == reference), setup.references[0])
        if reference and ref.name != reference:
            raise ValueError(f"no reference named {reference!r}")
    tgt = setup.target
    base_t = bandpass(captures[names[0]], rate, tgt.offset, tgt.bandwidth)
    base_r = bandpass(captures[names[0]], rate, ref.offset, ref.bandwidth) if ref else None
    ref_enu = frame.enu(ref.lat, ref.lon, ref.alt) if ref else None
    delays: dict = {names[0]: {"target": 0.0, "reference": 0.0, "offset": 0.0}}
    rd = []
    spreads = []
    for k, name in enumerate(names[1:], start=1):
        node_t = bandpass(captures[name], rate, tgt.offset, tgt.bandwidth)
        node_r = bandpass(captures[name], rate, ref.offset, ref.bandwidth) if ref else None
        shift = 0
        a_t, a_r = base_t, base_r
        if max_offset > 0:
            shift = coarse_shift(
                base_r if ref else base_t, node_r if ref else node_t, rate, max_offset
            )
            a_t, node_t = _overlap(base_t, node_t, shift)
            if ref:
                a_r, node_r = _overlap(base_r, node_r, shift)
        dt = segment_delays(
            a_t, node_t, rate, segment, max_lag, phat, pair=f"{names[0]} and {name}"
        )
        if dt is None:
            raise ValueError(f"target not found in the recording of {name}")
        dt.seconds += shift / rate
        offset = 0.0
        entry = {"target": dt.seconds, "target_spread": dt.spread, "quality": round(dt.quality, 1)}
        if shift:
            entry["coarse_shift"] = shift
        if ref is not None:
            dr = segment_delays(
                a_r, node_r, rate, segment, max_lag, phat, pair=f"{names[0]} and {name}"
            )
            if dr is None:
                raise ValueError(f"reference {ref.name} not found in the recording of {name}")
            dr.seconds += shift / rate
            geometric = (
                np.linalg.norm(ref_enu - nodes_enu[k]) - np.linalg.norm(ref_enu - nodes_enu[0])
            ) / C
            offset = dr.seconds - geometric
            entry.update(reference=dr.seconds, offset=offset, reference_spread=dr.spread)
            spreads.append(dr.spread)
        spreads.append(dt.spread)
        delays[name] = {
            k2: (round(v, 10) if isinstance(v, float) else v) for k2, v in entry.items()
        }
        rd.append((dt.seconds - offset) * C)
    rd = np.array(rd)
    # Timing noise of one difference: the segment spreads, never under 1/10 sample.
    sigma_t = max(float(np.sqrt(np.mean(np.square(spreads)) * 2)), 0.1 / rate)
    sigma_m = sigma_t * C
    z = float(np.mean(nodes_enu[:, 2]))
    if setup.target and not math.isnan(setup.target.lat) and setup.target.alt:
        z = float(frame.enu(setup.target.lat, setup.target.lon, setup.target.alt)[2])
    fix = solve(nodes_enu, rd, z=z, sigma_m=sigma_m)
    return Result(fix, delays, frame, rd, nodes_enu, sigma_m)


# -------------------------------------------------------------------- planning


def _horizontal_covariance(jac: np.ndarray, cov_inv: np.ndarray) -> np.ndarray | None:
    """Invert the 2D information matrix only when both axes are observable."""
    if len(jac) < 2:
        return None
    f = jac.T @ cov_inv @ jac
    a, b, d = float(f[0, 0]), float(f[0, 1]), float(f[1, 1])
    det = a * d - b * b
    # Roundoff in a singular layout can give either sign of determinant.
    if not (a > 0 and d > 0 and det > 1e-14 * (a + d) * (a + d)):
        return None
    return np.array([[d, -b], [-b, a]]) / det


def expected_error(nodes: np.ndarray, pts: np.ndarray, sigma_m: float) -> np.ndarray:
    """1-sigma horizontal position error (m) at each point, from geometry alone.

    Each node's timing noise is sigma_m (metres of range); the differences
    share node 0, hence their covariance sigma^2 (I + 1 1^T). Points where the
    geometry cannot fix a position (on the baseline, or far outside a small
    array) come out very large or inf.
    """
    m = len(nodes) - 1
    cov_inv = np.linalg.inv(sigma_m**2 * (np.eye(m) + np.ones((m, m))))
    out = np.empty(len(pts))
    for i, p in enumerate(pts):
        jac = _jacobian(p, nodes, 2)
        cov = _horizontal_covariance(jac, cov_inv)
        out[i] = math.inf if cov is None else math.sqrt(float(np.trace(cov)))
    return out


def single_site(centre: np.ndarray, spacing_m: float, count: int = 3) -> np.ndarray:
    """`count` antennas on a circle around one place, `spacing_m` apart."""
    r = spacing_m / (2 * math.sin(math.pi / count))
    a = np.arange(count) * 2 * math.pi / count + math.pi / 2
    return np.stack(
        [centre[0] + r * np.cos(a), centre[1] + r * np.sin(a), np.full(count, centre[2])], 1
    )


def bearing_sigma_deg(nodes: np.ndarray, sigma_m: float, distance_m: float = 1000.0) -> float:
    """Median 1-sigma bearing error (degrees) seen from the array's centre:
    what a small array still gives when it cannot give a range."""
    m = len(nodes) - 1
    cov_inv = np.linalg.inv(sigma_m**2 * (np.eye(m) + np.ones((m, m))))
    c = nodes.mean(0)
    out = []
    for a in np.linspace(0, 2 * math.pi, 36, endpoint=False):
        u = np.array([math.cos(a), math.sin(a)])
        p = np.array([c[0] + distance_m * u[0], c[1] + distance_m * u[1], c[2]])
        jac = _jacobian(p, nodes, 2)
        cov = _horizontal_covariance(jac, cov_inv)
        if cov is None:
            continue
        t = np.array([-u[1], u[0]])
        out.append(math.degrees(math.sqrt(max(float(t @ cov @ t), 0.0)) / distance_m))
    return round(float(np.median(out)), 2) if out else math.inf


@dataclass
class Plan:
    nodes: np.ndarray
    xs: np.ndarray
    ys: np.ndarray
    error: np.ndarray  # (len(ys), len(xs)) metres
    sigma_m: float
    radius_m: float

    def stats(self) -> dict:
        gx, gy = np.meshgrid(self.xs, self.ys)
        c = self.nodes[:, :2].mean(0)
        r = np.hypot(gx - c[0], gy - c[1])
        out = {"sigma_ns": round(self.sigma_m / C * 1e9, 1), "radius_km": self.radius_m / 1000}
        for label, mask in (
            ("inside_1km", r <= 1000),
            ("inside_radius", r <= self.radius_m),
        ):
            e = self.error[mask & np.isfinite(self.error)]
            if e.size:
                out[label] = {
                    "median_m": round(float(np.median(e)), 1),
                    "p90_m": round(float(np.percentile(e, 90)), 1),
                    "under_100m_pct": round(float(np.mean(e < 100) * 100), 1),
                }
        rings = []
        for km in (0.5, 1, 2, 5, 10, 20):
            if km * 1000 > self.radius_m * 1.01:
                break
            ring = self.error[(np.abs(r - km * 1000) < max(self.xs[1] - self.xs[0], 1.0))]
            ring = ring[np.isfinite(ring)]
            if ring.size:
                rings.append({"km": km, "median_m": round(float(np.median(ring)), 1)})
        out["by_distance"] = rings
        spacing = [
            float(np.linalg.norm(a[:2] - b[:2]))
            for i, a in enumerate(self.nodes)
            for b in self.nodes[i + 1 :]
        ]
        out["baseline_m"] = {"min": round(min(spacing), 1), "max": round(max(spacing), 1)}
        return out


def plan(nodes: np.ndarray, sigma_m: float, radius_m: float, cells: int = 81) -> Plan:
    c = nodes[:, :2].mean(0)
    xs = np.linspace(c[0] - radius_m, c[0] + radius_m, cells)
    ys = np.linspace(c[1] - radius_m, c[1] + radius_m, cells)
    gx, gy = np.meshgrid(xs, ys)
    pts = np.stack([gx.ravel(), gy.ravel(), np.full(gx.size, float(nodes[:, 2].mean()))], 1)
    err = expected_error(nodes, pts, sigma_m).reshape(gx.shape)
    return Plan(nodes, xs, ys, err, sigma_m, radius_m)


PLAN_STEPS = [
    (10, "#1a9850"),
    (30, "#66bd63"),
    (100, "#a6d96a"),
    (300, "#fee08b"),
    (1000, "#fdae61"),
    (3000, "#f46d43"),
    (math.inf, "#d73027"),
]


def plan_svg(pl: Plan, names: list[str], title: str) -> str:
    size = 520
    x0, x1, y0, y1 = pl.xs[0], pl.xs[-1], pl.ys[0], pl.ys[-1]
    cw = size / len(pl.xs)

    def xy(x, y):
        return (x - x0) / (x1 - x0) * size, size - (y - y0) / (y1 - y0) * size

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size + 170} {size + 40}" '
        f'font-family="sans-serif" font-size="12">',
        f'<text x="4" y="{size + 30}">{title}</text>',
    ]
    for j in range(len(pl.ys)):
        for i in range(len(pl.xs)):
            e = pl.error[j, i]
            colour = next(c for lim, c in PLAN_STEPS if e < lim)
            x, y = xy(pl.xs[i], pl.ys[j])
            parts.append(
                f'<rect x="{x - cw / 2:.1f}" y="{y - cw / 2:.1f}" width="{cw + 0.3:.1f}" '
                f'height="{cw + 0.3:.1f}" fill="{colour}"/>'
            )
    for name, p in zip(names, pl.nodes, strict=True):
        x, y = xy(p[0], p[1])
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#111"/>')
        parts.append(f'<text x="{x + 6:.1f}" y="{y - 6:.1f}">{name}</text>')
    lo = 0
    for k, (lim, colour) in enumerate(PLAN_STEPS):
        y = 20 + k * 22
        text = f"{lo:g}-{lim:g} m" if math.isfinite(lim) else f"over {lo:g} m"
        parts.append(f'<rect x="{size + 14}" y="{y}" width="16" height="16" fill="{colour}"/>')
        parts.append(f'<text x="{size + 36}" y="{y + 12}">{text}</text>')
        lo = lim
    km = pl.radius_m / 1000
    parts.append(f'<text x="{size + 14}" y="{20 + 8 * 22}">Square: {2 * km:g} km wide</text>')
    parts.append(
        f'<text x="{size + 14}" y="{20 + 9 * 22}">1-sigma, timing {pl.sigma_m / C * 1e9:.0f} ns</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def cmd_plan(args) -> int:
    setup = load_setup(args.nodes)
    if not 3 <= len(setup.nodes) <= 32 or not 2 <= args.cells <= 401:
        raise ValueError("plan needs 3–32 nodes and 2–401 grid cells per side")
    if not 1e-6 <= args.sigma_ns <= 1e9 or not 0 < args.radius_km <= 20000:
        raise ValueError("check timing noise in ns and the map radius in km")
    if args.single_site is not None:
        if not 0 < args.single_site <= 1e6:
            raise ValueError("single-site spacing must be positive and at most 1000000 m")
        if not 3 <= args.antennas <= 32:
            raise ValueError("use 3–32 antennas for a position or bearing plan for two antennas")
    frame = setup.frame()
    names = [n.name for n in setup.nodes]
    pos = np.array([frame.enu(n.lat, n.lon, n.alt) for n in setup.nodes])
    sigma_m = args.sigma_ns * 1e-9 * C
    radius = args.radius_km * 1000
    pl = plan(pos, sigma_m, radius, args.cells)
    report: dict = {"event": "tdoa_plan", "nodes": names, **pl.stats()}
    out = Path(args.out) if args.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / "plan-nodes.svg").write_text(plan_svg(pl, names, f"Expected error: {args.nodes}"))
        report["map"] = str(out / "plan-nodes.svg")
    if args.single_site:
        site = single_site(pos[0], args.single_site, args.antennas)
        one = plan(site, sigma_m, radius, args.cells)
        sigma_deg = bearing_sigma_deg(site, sigma_m)
        report["single_site"] = {
            "spacing_m": args.single_site,
            "antennas": args.antennas,
            "bearing_sigma_deg": sigma_deg if math.isfinite(sigma_deg) else None,
            **one.stats(),
        }
        if math.sqrt(2) * sigma_m >= args.single_site:
            report["single_site"]["warning"] = (
                "Pair timing uncertainty reaches or exceeds the maximum delay "
                "between adjacent antennas. Increase spacing or improve timing."
            )
        if out:
            labels = [f"{names[0]}-{k + 1}" for k in range(len(site))]
            title = (
                f"Expected error: {len(site)} antennas {args.single_site:g} m apart at {names[0]}"
            )
            (out / "plan-single-site.svg").write_text(plan_svg(one, labels, title))
            report["single_site"]["map"] = str(out / "plan-single-site.svg")
    print(json.dumps(report))
    return 0


# ------------------------------------------------------------------ simulation


def fractional_delay_spectrum(spec: np.ndarray, rate: float, delay: float) -> np.ndarray:
    n = len(spec)
    f = np.fft.fftfreq(n, 1 / rate)
    return spec * np.exp(-2j * np.pi * f * delay)


def band_noise_spectrum(
    n: int, rate: float, offset: float, bandwidth: float, rng: np.random.Generator
) -> np.ndarray:
    """Spectrum of a noise-like signal filling `bandwidth` around `offset`, power 1."""
    f = np.fft.fftfreq(n, 1 / rate)
    mask = np.abs(f - offset) <= bandwidth / 2
    spec = np.zeros(n, complex)
    k = int(mask.sum())
    spec[mask] = (rng.normal(size=k) + 1j * rng.normal(size=k)) / math.sqrt(2)
    return spec * math.sqrt(n * n / max(k, 1))


def simulate(
    setup: Setup,
    rate: float = 2.4e6,
    seconds: float = 0.5,
    snr_db: float = 10.0,
    offsets_s: dict | None = None,
    seed: int = 7,
) -> dict[str, np.ndarray]:
    """Recordings of the target (and references) as each node would make them.

    Each node gets every signal delayed by its distance / c plus its own
    start offset (offsets_s, default random up to 50 us), and its own noise.
    Signal power per transmitter is snr_db over the noise in the whole band.
    """
    if setup.target is None or math.isnan(setup.target.lat):
        raise ValueError("simulation needs [target] with lat and lon")
    rng = np.random.default_rng(seed)
    n = int(rate * seconds)
    frame = setup.frame()
    sources = [setup.target, *setup.references]
    spectra = [band_noise_spectrum(n, rate, s.offset, s.bandwidth, rng) for s in sources]
    if offsets_s is None:
        offsets_s = {nd.name: float(rng.uniform(-50e-6, 50e-6)) for nd in setup.nodes[1:]}
    amp = 10 ** (snr_db / 20)
    out = {}
    for nd in setup.nodes:
        p = frame.enu(nd.lat, nd.lon, nd.alt)
        start = offsets_s.get(nd.name, 0.0)
        acc = np.zeros(n, complex)
        for s, spec in zip(sources, spectra, strict=True):
            d = np.linalg.norm(frame.enu(s.lat, s.lon, s.alt) - p) / C
            acc += fractional_delay_spectrum(spec, rate, d - start)
        x = np.fft.ifft(acc) * amp
        x += (rng.normal(size=n) + 1j * rng.normal(size=n)) / math.sqrt(2)
        out[nd.name] = (x / (4 * amp)).astype(np.complex64)
    return out


# ------------------------------------------------------------------ outputs


def svg(result: Result, names: list[str], setup: Setup, truth: tuple | None = None) -> str:
    """A self-contained map (local metres): nodes, hyperbolas, fix and its ellipse."""
    frame = result.frame
    pts = [result.nodes_enu[:, :2], result.fix.position[None, :2]]
    refs = [(r.name, frame.enu(r.lat, r.lon, r.alt)) for r in setup.references]
    pts += [p[None, :2] for _, p in refs]
    tpos = frame.enu(*truth) if truth else None
    if tpos is not None:
        pts.append(tpos[None, :2])
    allp = np.concatenate(pts)
    lo, hi = allp.min(0), allp.max(0)
    pad = max(float((hi - lo).max()) * 0.15, 200.0)
    lo, hi = lo - pad, hi + pad
    span = float((hi - lo).max())
    size = 640

    def xy(p):
        return ((p[0] - lo[0]) / span * size, size - (p[1] - lo[1]) / span * size)

    def label(x, y, text):
        """Text right of a point, or left of it near the right edge."""
        if x > size * 0.7:
            return f'<text x="{x - 9:.1f}" y="{y + 4:.1f}" text-anchor="end">{text}</text>'
        return f'<text x="{x + 9:.1f}" y="{y + 4:.1f}">{text}</text>'

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size + 40}" '
        'font-family="sans-serif" font-size="12">',
        f'<rect width="{size}" height="{size + 40}" fill="#fff"/>',
    ]
    colours = ["#1f77b4", "#2ca02c", "#9467bd", "#8c564b", "#e377c2", "#17becf"]
    for i in range(1, len(result.nodes_enu)):
        curve = hyperbola(result.nodes_enu, i, result.rd[i - 1], reach=span * 2)
        seg: list[str] = []
        col = colours[(i - 1) % len(colours)]
        for c in [*curve, None]:
            if c is None:
                if len(seg) > 1:
                    parts.append(
                        f'<polyline fill="none" stroke="{col}" stroke-width="1.5" '
                        f'stroke-opacity="0.7" points="{" ".join(seg)}"/>'
                    )
                seg = []
                continue
            x, y = xy(c)
            if -size <= x <= 2 * size and -size <= y <= 2 * size:
                seg.append(f"{x:.1f},{y:.1f}")
    for name, p in zip(names, result.nodes_enu, strict=True):
        x, y = xy(p)
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="#333"/>')
        parts.append(label(x, y, name))
    for name, p in refs:
        x, y = xy(p)
        parts.append(
            f'<path d="M{x:.1f},{y - 8:.1f} l7,13 h-14 z" fill="#ff7f0e"/>'
            + label(x, y, f"{name} (reference)")
        )
    fx, fy = xy(result.fix.position)
    if result.fix.ellipse:
        a, b, ang = result.fix.ellipse
        sa, sb = a / span * size, b / span * size
        parts.append(
            f'<ellipse cx="{fx:.1f}" cy="{fy:.1f}" rx="{max(sa, 1):.1f}" ry="{max(sb, 1):.1f}" '
            f'transform="rotate({-ang:.1f} {fx:.1f} {fy:.1f})" fill="#d62728" fill-opacity="0.15" '
            'stroke="#d62728"/>'
        )
    parts.append(
        f'<path d="M{fx - 8:.1f},{fy:.1f} h16 M{fx:.1f},{fy - 8:.1f} v16" stroke="#d62728" '
        'stroke-width="3"/>'
    )
    for alt in result.fix.alternatives:
        ax, ay = xy(alt)
        parts.append(
            f'<path d="M{ax - 6:.1f},{ay:.1f} h12 M{ax:.1f},{ay - 6:.1f} v12" stroke="#d62728" '
            'stroke-width="1.5" stroke-dasharray="2,2"/>'
        )
    if tpos is not None:
        tx, ty = xy(tpos)
        parts.append(
            f'<circle cx="{tx:.1f}" cy="{ty:.1f}" r="9" fill="none" stroke="#000" '
            'stroke-dasharray="3,2"/>'
        )
    # Scale bar: a round number of metres about a quarter of the width.
    target_len = span / 4
    bar = 10 ** math.floor(math.log10(target_len))
    for m in (5, 2, 1):
        if bar * m <= target_len:
            bar *= m
            break
    blen = bar / span * size
    label = f"{bar / 1000:g} km" if bar >= 1000 else f"{bar:g} m"
    parts.append(
        f'<path d="M20,{size + 20} h{blen:.1f}" stroke="#000" stroke-width="3"/>'
        f'<text x="{25 + blen:.1f}" y="{size + 24}">{label}</text>'
        f'<text x="{size - 10}" y="{size + 24}" text-anchor="end">'
        "+ fix, shaded: 1-sigma, dashed circle: truth (simulation)</text>"
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def geojson(result: Result, names: list[str]) -> dict:
    frame = result.frame
    feats = []
    for name, p in zip(names, result.nodes_enu, strict=True):
        lat, lon, _ = frame.geodetic(p)
        feats.append(
            {
                "type": "Feature",
                "properties": {"name": name, "kind": "node"},
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
            }
        )
    for i in range(1, len(result.nodes_enu)):
        curve = hyperbola(result.nodes_enu, i, result.rd[i - 1], reach=50_000)
        line = []
        for c in curve:
            if c is not None:
                lat, lon, _ = frame.geodetic([c[0], c[1], result.fix.position[2]])
                line.append([round(lon, 6), round(lat, 6)])
        if len(line) > 1:
            feats.append(
                {
                    "type": "Feature",
                    "properties": {"kind": "hyperbola", "pair": f"{names[i]}-{names[0]}"},
                    "geometry": {"type": "LineString", "coordinates": line},
                }
            )
    lat, lon, _ = frame.geodetic(result.fix.position)
    feats.append(
        {
            "type": "Feature",
            "properties": {"kind": "fix", "residual_m": round(result.fix.residual_m, 1)},
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
        }
    )
    return {"type": "FeatureCollection", "features": feats}


# ----------------------------------------------------------------- command line


def _captures_in(folder: Path, setup: Setup) -> tuple[dict, float, float, tuple | None]:
    """Recordings per node, their rate and frequency, and the true target
    position when they were simulated."""
    from . import sigmf_io

    caps, rate, freq, truth = {}, None, None, None
    for nd in setup.nodes:
        meta = folder / f"{nd.name}.sigmf-meta"
        if not meta.exists():
            continue
        m = sigmf_io.read_meta(meta)
        if sigmf_io.lost(m["raw"]["global"]):
            raise ValueError(f"{meta}: recording reports dropped samples")
        if rate is not None and (m["sample_rate"] != rate or m["frequency"] != freq):
            raise ValueError(f"{meta}: rate or frequency differs from the other recordings")
        rate, freq = m["sample_rate"], m["frequency"]
        caps[nd.name] = sigmf_io.read_samples(meta)
        t = m["raw"]["global"].get("sdrbox:truth")
        if t:
            truth = tuple(float(v) for v in t)
    if rate is None:
        raise ValueError(f"no <node>.sigmf-meta recordings in {folder}")
    return caps, rate, freq, truth


def _start_time(meta) -> str | None:
    from . import sigmf_io

    caps = sigmf_io.read_meta(meta)["raw"].get("captures") or [{}]
    return caps[0].get("core:datetime")


def cmd_simulate(args) -> int:
    from . import sigmf_io
    from .units import parse_hz

    setup = load_setup(args.nodes)
    sim = setup.simulate
    if args.target:
        lat, _, lon = args.target.partition(",")
        if setup.target is None:
            raise ValueError("--target needs a [target] (offset, bandwidth) in the nodes file")
        setup.target.lat, setup.target.lon = float(lat), float(lon)
    rate = parse_hz(args.rate or sim.get("rate", "2.4M"))
    offsets = {k: float(v) * 1e-6 for k, v in (sim.get("offset_us") or {}).items()} or None
    if args.offset_ms:
        # Nodes that start on their own clocks: up to +-offset_ms apart.
        rng = np.random.default_rng(10_000 + (args.seed or 0))
        offsets = {
            nd.name: float(rng.uniform(-args.offset_ms, args.offset_ms)) * 1e-3
            for nd in setup.nodes[1:]
        }
    caps = simulate(
        setup,
        rate,
        float(args.seconds or sim.get("seconds", 0.5)),
        float(sim.get("snr_db", args.snr)),
        offsets,
        seed=args.seed if args.seed is not None else int(sim.get("seed", 7)),
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    freq = _hz(sim.get("frequency"), 194.064e6)
    for name, x in caps.items():
        sigmf_io.write_samples(
            out / name,
            x,
            rate,
            freq,
            description=f"sdrdsp tdoa simulate: node {name}",
            extra={
                "sdrbox:node": name,
                "sdrbox:simulated": True,
                "sdrbox:truth": [setup.target.lat, setup.target.lon, setup.target.alt],
            },
        )
    print(json.dumps({"event": "tdoa_simulate", "folder": str(out), "nodes": list(caps)}))
    return 0


def wait_until(start_at: float | None, clock=time.time, sleep=time.sleep) -> None:
    """Sleep until the wall clock reaches start_at (epoch seconds), finely at the end."""
    if not start_at:
        return
    while True:
        left = start_at - clock()
        if left <= 0:
            return
        sleep(left - 0.02 if left > 0.05 else min(left, 0.001))


def capture_all(
    specs: dict[str, str],
    freq: float,
    rate: float,
    seconds: float,
    gain: float | None = None,
    soapy=None,
    start_at: float | None = None,
    clock=time.monotonic,
) -> tuple[dict[str, np.ndarray], float]:
    """Record every radio at the same moment (threads, one per radio).

    Remote radios (SoapyRemote on an edge node) open like local ones. The
    streams are activated together after all radios are set up, so the
    recordings start within milliseconds; the reference transmitter takes
    out what is left. start_at (epoch seconds) holds the start until then,
    so nodes recording on their own machines begin together (to within
    their clocks' agreement, which `locate --max-offset` absorbs).

    A gap shifts everything behind it, by 125 m for one sample at 2.4 MS/s, so a
    recording with one is an error: when the driver reports it, and when the clock
    or the driver's time stamps show that it kept quiet (streamloss.Whole).

    Returns the recordings and the wall-clock time of the start.
    """
    import threading

    from . import gainenv
    from .devices import DEVICES, bypass_unused_xb200, rate_problem, soapy_driver, start_gain

    # All radios share one rate: each must take it (checked for real radios;
    # tests hand in a fake Soapy running at toy rates).
    for name, spec in specs.items() if soapy is None else ():
        args = dict(kv.partition("=")[::2] for kv in spec.split(",") if "=" in kv)
        driver = args.get("remote:driver") or args.get("driver", "")
        why = rate_problem(driver, rate) if driver in DEVICES else ""
        if why:
            raise ValueError(
                f"{name}: {why}; give every node a rate they all take "
                "(--rate 2.5M suits RTL-SDR, Airspy R2, HackRF and bladeRF alike)"
            )
    if soapy is None:
        import SoapySDR as soapy
    rx = soapy.SOAPY_SDR_RX

    def prepare(spec):
        sdr = soapy.Device(spec)
        bypass_unused_xb200(sdr, soapy_driver(spec), freq, {})
        sdr.setSampleRate(rx, 0, rate)
        sdr.setFrequency(rx, 0, freq)
        kind = soapy_driver(spec)
        # Left alone, an Airspy keeps the stages of the program before, or none at all.
        # A HackRF has no automatic gain either.
        want = gain
        if gain is None and kind in ("airspy", "hackrf"):
            want = start_gain(kind, freq - rate / 2, freq + rate / 2)
        if want is not None:
            if sdr.hasGainMode(rx, 0):
                sdr.setGainMode(rx, 0, False)
            gainenv.set_overall(
                kind,
                want,
                lambda db, sdr=sdr: sdr.setGain(rx, 0, db),
                lambda stage, db, sdr=sdr: sdr.setGain(rx, 0, stage, db),
                known=lambda sdr=sdr: sdr.listGains(rx, 0),
            )
        return sdr, sdr.setupStream(rx, soapy.SOAPY_SDR_CF32)

    n = int(rate * seconds)
    if not specs or n < 1:
        raise ValueError("capture needs a receiver and at least one sample")
    out = {name: np.zeros(n, np.complex64) for name in specs}
    # Each worker must explicitly report success before its array is usable.
    failures: dict[str, str | None] = dict.fromkeys(specs, "capture did not finish")
    started: list[float] = []

    def go():
        wait_until(start_at)
        started.append(time.time())

    barrier = threading.Barrier(len(specs), action=go)

    def sample_rate(sdr) -> float:
        """What the driver makes its time stamps with: the rate it really set."""
        try:
            got = float(sdr.getSampleRate(rx, 0))
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return rate
        return got if abs(got - rate) < rate / 100 else rate

    def read(name, sdr, st):
        buf = out[name]
        have = silent = 0
        whole = streamloss.Whole(sample_rate(sdr))
        while have < n:
            sr = sdr.readStream(st, [buf[have:]], n - have, timeoutUs=1_000_000)
            if sr.ret > n - have:
                raise RuntimeError("driver returned more samples than requested")
            if sr.ret > 0:
                whole.came(sr, clock())
                have += sr.ret
                silent = 0
            if streamloss.told(sr) and have < n:  # behind the last sample it does not matter
                raise RuntimeError("dropped samples")
            if sr.ret in (0, soapy.SOAPY_SDR_TIMEOUT):
                silent += 1
                if silent >= MAX_SILENT:
                    raise RuntimeError("the radio sends no samples")
            elif sr.ret < 0:
                raise RuntimeError(f"stream error {sr.ret}")
        spare = np.empty(CHECK, np.complex64)
        whole.catch_up(lambda: sdr.readStream(st, [spare], CHECK, timeoutUs=1_000_000), clock)
        if whole.lost_s:
            raise RuntimeError(whole.text())

    def run(name, sdr, st):
        # An exception in one thread must never return its unfinished array
        # to the correlator. Preserve the node name in the capture error.
        try:
            barrier.wait()
            status = sdr.activateStream(st)
            if status not in (None, 0):
                raise RuntimeError(f"stream activation failed ({status})")
            try:
                read(name, sdr, st)
            finally:
                status = sdr.deactivateStream(st)
                if status not in (None, 0):
                    raise RuntimeError(f"stream deactivation failed ({status})")
        except BaseException as exc:
            # SystemExit in a driver stops only this thread.
            failures[name] = str(exc) or type(exc).__name__
        else:
            failures[name] = None

    with ExitStack() as streams:
        threads = []
        for name, spec in specs.items():
            sdr, st = prepare(spec)
            streams.callback(sdr.closeStream, st)
            threads.append(threading.Thread(target=run, args=(name, sdr, st)))
        with ExitStack() as workers:
            try:
                for t in threads:
                    t.start()
                    workers.callback(t.join)
            except BaseException:
                barrier.abort()
                raise
    errors = [f"{name}: {why}" for name, why in failures.items() if why is not None]
    if errors:
        raise RuntimeError("; ".join(errors))
    return out, (started[0] if started else time.time())


def _soapy_spec(spec: str) -> str:
    from .devices import parse_spec

    return spec if spec.startswith(("driver=", "remote=")) else parse_spec(spec).soapy_args()


def _write_capture(out: Path, name, x, rate, freq, start, fmt, what, extra) -> None:
    from datetime import UTC, datetime

    from . import sigmf_io

    sigmf_io.write_samples(
        out / name,
        x,
        rate,
        freq,
        datatype=FORMATS[fmt],
        start=datetime.fromtimestamp(start, UTC),
        description=f"sdrdsp tdoa {what}: node {name}",
        extra={"sdrbox:node": name, "sdrbox:start_epoch": round(start, 6), **extra},
    )


FORMATS = {"cf32": "cf32_le", "ci16": "ci16_le", "ci8": "ci8"}


def cmd_capture(args) -> int:
    from .units import parse_hz

    setup = load_setup(args.nodes)
    only = {s.strip() for s in (args.only or "").split(",") if s.strip()}
    unknown = only - {n.name for n in setup.nodes}
    if unknown:
        raise ValueError(f"--only: no node named {', '.join(sorted(unknown))}")
    specs = {}
    for nd in setup.nodes:
        if only and nd.name not in only:
            continue
        if not nd.device:
            raise ValueError(f'node {nd.name} has no device = "..." in {args.nodes}')
        specs[nd.name] = _soapy_spec(nd.device)
    freq, rate = parse_hz(args.freq), parse_hz(args.rate)
    caps, start = capture_all(specs, freq, rate, args.seconds, args.gain, start_at=args.start_at)
    out = Path(args.out)
    for name, x in caps.items():
        _write_capture(
            out, name, x, rate, freq, start, args.format, "capture", {"sdrbox:device": specs[name]}
        )
    print(json.dumps({"event": "tdoa_capture", "folder": str(out), "nodes": list(caps)}))
    return 0


def cmd_record(args) -> int:
    """One radio, on the node itself: what a remote node does for a run."""
    from .units import parse_hz

    spec = _soapy_spec(args.device)
    freq, rate = parse_hz(args.freq), parse_hz(args.rate)
    if args.start_at and args.start_at < time.time() - 1:
        raise ValueError("--start-at is in the past: check the clocks (chronyc tracking)")
    caps, start = capture_all(
        {args.node: spec}, freq, rate, args.seconds, args.gain, start_at=args.start_at
    )
    late = start - args.start_at if args.start_at else 0.0
    _write_capture(
        Path(args.out),
        args.node,
        caps[args.node],
        rate,
        freq,
        start,
        args.format,
        "record",
        {"sdrbox:device": spec, "sdrbox:start_late_s": round(late, 6)},
    )
    print(
        json.dumps(
            {
                "event": "tdoa_record",
                "folder": str(args.out),
                "node": args.node,
                "start": start,
                "late_s": round(late, 6),
            }
        )
    )
    return 0


def cmd_locate(args) -> int:
    setup = load_setup(args.nodes)
    folder = Path(args.folder)
    caps, rate, freq, truth = _captures_in(folder, setup)
    result = locate(
        setup,
        caps,
        rate,
        args.reference,
        segment=args.segment,
        phat=args.phat,
        max_offset=args.max_offset,
    )
    names = [n.name for n in setup.nodes if n.name in caps]
    report = result.to_dict(names, truth)
    report["frequency"] = freq
    report["time"] = _start_time(folder / f"{names[0]}.sigmf-meta")
    (folder / "tdoa.svg").write_text(svg(result, names, setup, truth))
    (folder / "tdoa.geojson").write_text(json.dumps(geojson(result, names)) + "\n")
    report["map"] = str(folder / "tdoa.svg")
    report["geojson"] = str(folder / "tdoa.geojson")
    print(json.dumps(report))
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("tdoa", help="locate a transmitter from several nodes' recordings")
    tsub = p.add_subparsers(dest="tdoa_cmd", required=True)
    s = tsub.add_parser("simulate", help="write synthetic recordings for every node")
    s.add_argument("nodes", help="nodes file (TOML) with [target] lat/lon")
    s.add_argument("out", help="folder for <node>.sigmf-meta files")
    s.add_argument("--rate", help="sample rate (default 2.4M)")
    s.add_argument("--seconds", type=float, help="length (default 0.5)")
    s.add_argument("--snr", type=float, default=10.0, help="signal to noise in dB")
    s.add_argument("--target", metavar="LAT,LON", help="put the target here instead")
    s.add_argument("--seed", type=int, help="noise seed (default from the file, or 7)")
    s.add_argument(
        "--offset-ms",
        type=float,
        metavar="MS",
        help="start each node up to MS ms off (remote nodes on their own clocks)",
    )
    s.set_defaults(fn=cmd_simulate)
    c = tsub.add_parser("capture", help="record on every node's radio at the same moment")
    c.add_argument("nodes")
    c.add_argument("out")
    c.add_argument("freq", help="centre frequency, e.g. 194.064M")
    c.add_argument("--rate", default="2.4M")
    c.add_argument("--seconds", type=float, default=1.0)
    c.add_argument("--gain", type=float)
    c.add_argument("--only", metavar="NODE,NODE", help="record only these nodes")
    c.add_argument("--start-at", type=float, metavar="EPOCH", help="start at this time")
    c.add_argument("--format", choices=list(FORMATS), default="cf32", help="sample format")
    c.set_defaults(fn=cmd_capture)
    r = tsub.add_parser("record", help="record one radio at an agreed time (on a remote node)")
    r.add_argument("device", help="radio, e.g. rtlsdr:serial=00000002 or driver=...")
    r.add_argument("out", help="folder for <node>.sigmf-meta")
    r.add_argument("freq")
    r.add_argument("--node", required=True, help="this node's name in the nodes file")
    r.add_argument("--rate", default="2.4M")
    r.add_argument("--seconds", type=float, default=1.0)
    r.add_argument("--gain", type=float)
    r.add_argument("--start-at", type=float, metavar="EPOCH", help="start at this time")
    r.add_argument("--format", choices=list(FORMATS), default="ci16", help="sample format")
    r.set_defaults(fn=cmd_record)
    pl = tsub.add_parser("plan", help="expected error map of a node layout (no radio needed)")
    pl.add_argument("nodes")
    pl.add_argument("--sigma-ns", type=float, default=25.0, help="timing noise per node (ns)")
    pl.add_argument("--radius-km", type=float, default=5.0, help="half-width of the map")
    pl.add_argument("--cells", type=int, default=81, help="grid cells per side")
    pl.add_argument("--out", help="folder for plan-*.svg")
    pl.add_argument(
        "--single-site",
        type=float,
        metavar="M",
        help="compare with antennas M metres apart at the first node (one PC)",
    )
    pl.add_argument("--antennas", type=int, default=3, help="antennas for --single-site")
    pl.set_defaults(fn=cmd_plan)
    lo = tsub.add_parser("locate", help="time differences, position, map (SVG + GeoJSON)")
    lo.add_argument("nodes")
    lo.add_argument("folder", help="folder with <node>.sigmf-meta recordings")
    lo.add_argument("--reference", help="name of the reference to use (default the first)")
    lo.add_argument("--segment", type=float, default=0.05, help="correlation segment (s)")
    lo.add_argument("--phat", action="store_true", help="whitened correlation (wide signals)")
    lo.add_argument(
        "--max-offset",
        type=float,
        default=0.0,
        metavar="S",
        help="nodes recorded on their own machines: search start offsets up to S seconds",
    )
    lo.set_defaults(fn=cmd_locate)
