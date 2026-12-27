"""Offline bearing trials for a steady test beacon. See docs/bearing.md."""

from __future__ import annotations

import json
import math
from contextlib import ExitStack
from fractions import Fraction
from itertools import combinations

import numpy as np

from . import sigmf_io
from .geo import C
from .units import parse_hz

BLOCKS = 8
MAX_PHASE_DEG = 10.0
MAX_SAMPLES = 262144


def plan(freq: float, spacing: float) -> dict:
    if not (1e3 <= freq <= 7e9 and 0.001 <= spacing <= 1000):
        raise ValueError("use 1 kHz to 7 GHz and 0.001 to 1000 m")
    wavelength = C / freq
    return {
        "wavelength_m": wavelength,
        "half_wave_m": wavelength / 2,
        "max_delay_ns": spacing * 1e9 / C,
        "phase_wrap_possible": spacing >= wavelength / 2,
        "doppler_hz_per_m_s": freq / C,
    }


def _wrap(deg: float) -> float:
    return (deg + 180) % 360 - 180


def candidates(freq: float, spacing: float, axis: float, phase: float) -> list[float]:
    """Positive B minus A phase means the wave arrived earlier at B."""
    waves = spacing / plan(freq, spacing)["wavelength_m"]
    if waves > 16 or not math.isfinite(axis) or not math.isfinite(phase):
        raise ValueError("use a finite axis and phase and at most 16 wavelengths of separation")
    answers = set()
    for turn in range(-16, 17):
        cosine = (_wrap(phase) / 360 + turn) / waves
        if abs(cosine) <= 1 + 1e-12:
            off = math.degrees(math.acos(max(-1, min(1, cosine))))
            for angle in (axis - off, axis + off):
                answers.add(round(angle % 360, 2) % 360)
    if not answers:
        raise ValueError("phase outside the physical baseline, check calibration and spacing")
    return sorted(answers)


def _tone(f, datatype, start, count, offset):
    size, dtype = sigmf_io.DATATYPES[datatype]
    f.seek(start * size)
    block = f.read(count * size)
    if len(block) != count * size:
        raise ValueError("incomplete sample window")
    raw = np.frombuffer(block, dtype=dtype).astype(np.float64)
    if datatype == "cu8":
        raw -= 127.5
    limit = {"cf32_le": 1, "ci16_le": 32767, "ci8": 127, "cu8": 127.5}[datatype]
    if not np.isfinite(raw).all() or np.max(np.abs(raw)) >= limit:
        raise ValueError("invalid or clipped samples")
    x = (raw[::2] + 1j * raw[1::2]).reshape(BLOCKS, -1)
    x -= x.mean(axis=1, keepdims=True)
    ref = np.exp(-2j * np.pi * offset * np.arange(count)).reshape(x.shape)
    tone = (x * ref).mean(axis=1)
    power = (np.abs(x) ** 2).mean(axis=1)
    if np.any(power <= 0) or np.any(np.abs(tone) ** 2 < 0.1 * power):
        raise ValueError("no dominant steady tone at the requested frequency in every block")
    return tone


def _relative(a, b) -> tuple[float, float]:
    cross = b * a.conj()
    unit = cross / np.abs(cross)
    centre = unit.mean()
    spread = float(np.ptp(np.angle(unit * centre.conjugate(), deg=True)))
    if abs(centre) < 0.98 or spread > MAX_PHASE_DEG:
        raise ValueError("unstable relative phase within a window")
    return float(np.angle(centre, deg=True)), spread


def _recordings(stack, files):
    """Open distinct continuous channels and check lengths before reading IQ."""
    channels = []
    for base in files:
        data_path, meta_path = sigmf_io.paths(base)
        if not data_path.is_file() or not meta_path.is_file():
            raise ValueError("each channel needs a regular SigMF data and metadata file")
        meta = sigmf_io.read_meta(base, max_bytes=256 * 1024)
        caps = meta["raw"].get("captures")
        fields = meta["raw"]["global"]
        if (
            not caps
            or len(caps) != 1
            or caps[0].get("core:sample_start") != 0
            or fields.get("core:num_channels", 1) != 1
            or fields.get("core:offset", 0)
            or caps[0].get("core:header_bytes", 0)
            or fields.get("core:trailing_bytes", 0)
            or sigmf_io.lost(fields)
        ):
            raise ValueError("need a single uninterrupted, headerless capture per channel")
        f = stack.enter_context(data_path.open("rb"))
        size = sigmf_io.DATATYPES[meta["datatype"]][0]
        length = f.seek(0, 2)
        if any(data_path.samefile(other["data"]) for other, _ in channels):
            raise ValueError("use two or more distinct channels")
        if length % size:
            raise ValueError("incomplete sample window")
        meta["samples"] = length // size
        channels.append((meta, f))
    return channels


def phase_pair(a, b, freq, spacing, axis, reference, starts, count) -> dict:
    """Three non-overlapping windows of a pair of aligned, continuous SigMF files."""
    geometry = plan(freq, spacing)
    if not (0 <= axis < 360 and 0 <= reference < 360):
        raise ValueError("axis and reference must be in [0, 360) degrees true")
    if not 1024 <= count <= MAX_SAMPLES or count % BLOCKS:
        raise ValueError("use 1024 to 262144 samples, a multiple of eight")
    if not (len(starts) == 3 and 0 <= starts[0] <= starts[1] - count <= starts[2] - 2 * count):
        raise ValueError("use three ordered non-overlapping windows")
    with ExitStack() as stack:
        channels = _recordings(stack, (a, b))
        if any(starts[2] + count > m["samples"] for m, _ in channels):
            raise ValueError("incomplete sample window")
        left, right = (ch[0] for ch in channels)
        rate, centre = left["sample_rate"], left["frequency"]
        if not (
            0 < rate <= 1e9
            and 0 < centre <= 7e9
            and rate == right["sample_rate"]
            and centre == right["frequency"]
        ):
            raise ValueError("need matching sample rates and centre frequencies")
        offset = (freq - centre) / rate
        if not 2 * BLOCKS / count <= abs(offset) < 0.5:
            raise ValueError("choose a tone inside the recording and away from DC")
        measured = [
            _relative(*(_tone(f, m["datatype"], s, count, offset) for m, f in channels))
            for s in starts
        ]
    before, test, after = (row[0] for row in measured)
    drift = _wrap(after - before)
    if abs(drift) > MAX_PHASE_DEG:
        raise ValueError("reference phase changed, repeat without retuning or restarting")
    known = 360 * spacing / geometry["wavelength_m"] * math.cos(math.radians(reference - axis))
    fraction = (starts[1] - starts[0]) / (starts[2] - starts[0])
    phase = _wrap(test - before - drift * fraction + known)
    return {
        **geometry,
        "reference_change_deg": drift,
        "max_block_span_deg": max(row[1] for row in measured),
        "phase_b_minus_a_deg": phase,
        "candidate_bearings_deg": candidates(freq, spacing, axis, phase),
        "warning": "Conditional on alignment and stable phase. Cross-check with another axis.",
    }


def _baselines(channels, freq):
    """Measured east/north coordinates, same height. One entry per physical pair."""
    sites = [(float(e), float(n)) for _, e, n in channels]
    edges = []
    for i, j in combinations(range(len(sites)), 2):
        e, n = (sites[j][k] - sites[i][k] for k in range(2))
        distance = math.hypot(e, n)
        wave = plan(freq, distance)["wavelength_m"]
        if distance > 16 * wave:
            raise ValueError("keep every baseline within 16 wavelengths")
        edges.append((i, j, 360 * e / wave, 360 * n / wave))
    if len(sites) > 2 and np.linalg.matrix_rank(np.array(sites) - sites[0]) < 2:
        raise ValueError("use a triangle rather than collinear antennas")
    return edges


def _sample_windows(meta, times, duration, phase):
    rate = meta["sample_rate"]
    if not (0 < rate <= 1e9 and 0 < meta["frequency"] <= 7e9):
        raise ValueError("invalid channel rate or centre frequency")

    def samples(ms):
        n = ms * Fraction(str(rate)) / 1000
        if n.denominator != 1:
            raise ValueError("choose elapsed times on whole sample boundaries for every channel")
        return int(n)

    count = samples(duration)
    if not 1024 <= count <= MAX_SAMPLES or (phase and count % BLOCKS):
        raise ValueError("use 1024 to 262144 samples per window, multiples of eight for phase")
    starts = [samples(t) for t in times]
    if starts[0] < 0 or starts[-1] + count > meta["samples"]:
        raise ValueError("incomplete sample window")
    return starts, count


def _array_fit(edges, tones, fractions, reference):
    # Search one horizontal circle. Keep all disjoint arcs meeting the phase
    # tolerance on every pair and every repeat. Pair errors are correlated.
    grid = np.arange(18000) / 50
    east, north = np.sin(np.radians(grid)), np.cos(np.radians(grid))
    ref = math.radians(reference)
    squares = np.zeros_like(grid)
    allowed = np.ones(len(grid), dtype=bool)
    drift_max = span_max = change_max = 0.0
    for i, j, e, n in edges:
        measured = [_relative(a, b) for a, b in zip(tones[i], tones[j], strict=True)]
        span_max = max(span_max, *(r[1] for r in measured))
        before = measured[0][0]
        drift = _wrap(measured[-1][0] - before)
        drift_max = max(drift_max, abs(drift))
        if abs(drift) > MAX_PHASE_DEG:
            raise ValueError(f"reference phase changed on channels {i + 1} and {j + 1}")
        known = e * math.sin(ref) + n * math.cos(ref)
        predicted = e * east + n * north
        phases = [
            _wrap(r[0] - before - drift * fraction + known)
            for r, fraction in zip(measured[1:-1], fractions, strict=True)
        ]
        change_max = max(change_max, *(abs(_wrap(a - b)) for a, b in combinations(phases, 2)))
        for phase in phases:
            delta = _wrap(predicted - phase)
            allowed &= np.abs(delta) <= MAX_PHASE_DEG
            squares += delta**2

    # Treat the north seam as continuous. Wide arcs represent poor geometry.
    arcs = []
    if change_max > MAX_PHASE_DEG or not allowed.any():
        status = "inconsistent"
    elif allowed.all():
        status = "ambiguous"
    else:
        cut = int(np.argmin(allowed))
        limits = np.flatnonzero(np.diff(np.roll(allowed, -cut), append=False)) + 1
        for start, end in limits.reshape(-1, 2):
            ix = (np.arange(start, end) + cut) % len(grid)
            peak = ix[np.argmin(squares[ix])]
            arcs.append((float(grid[peak]), len(ix) / 50))
        arcs.sort()
        status = (
            "consistent" if len(arcs) == 1 and arcs[0][1] <= 20 and len(tones) >= 3 else "ambiguous"
        )
    return {
        "status": status,
        "candidate_bearings_deg": [a for a, _ in arcs],
        "compatible_arc_widths_deg": [w for _, w in arcs],
        "all_headings_fit": bool(allowed.all() and status == "ambiguous"),
        "max_reference_change_deg": drift_max,
        "max_block_span_deg": span_max,
        "max_repeat_change_deg": change_max,
        "warning": "Assumes aligned, phase-stable channels. Arc widths are screening limits, not accuracy.",
    }


def _monitor(f, meta, starts, count, freq, search_hz):
    from .bearing_monitor import measure

    windows = [
        measure(
            f, meta["datatype"], s, count, meta["sample_rate"], meta["frequency"], freq, search_hz
        )
        for s in starts
    ]
    offsets = [w["offset_hz"] for w in windows if w["detected"]]
    return {
        "sample_rate": meta["sample_rate"],
        "windows": windows,
        "observed_span_hz": max(offsets) - min(offsets) if len(offsets) > 1 else None,
        "used_for_bearing": False,
    }


def phase_array(args):
    channels, monitors = args.channel or [], args.monitor or []
    n = len(channels)
    if not 1 <= n + len(monitors) <= 8 or n == 1:
        raise ValueError("use up to eight files with either zero or at least two phase channels")
    if not 3 <= args.repeats <= 12 or not 0 < args.duration_ms <= 1000:
        raise ValueError("choose 3–12 repeats and a positive window of at most one second")
    if not 1 <= args.search_hz <= 100000 or not 1e3 <= args.freq <= 7e9:
        raise ValueError("check beacon frequency and search width (1–100000 Hz each side)")
    edges = _baselines(channels, args.freq)
    duration = Fraction(str(args.duration_ms))
    offsets = [k * duration for k in range(args.repeats)]
    if n:
        if not args.starts_ms or args.reference is None or not 0 <= args.reference < 360:
            raise ValueError("phase channels require --starts-ms and --reference in [0, 360)")
        first, test, last = [Fraction(str(t)) for t in args.starts_ms]
        if first < 0 or test < first + duration or last < test + args.repeats * duration:
            raise ValueError("choose ordered, non-overlapping calibration and test windows")
        times = [first, *(test + t for t in offsets), last]
        fractions = [float((t - first) / (last - first)) for t in times[1:-1]]
    elif args.starts_ms or args.reference is not None:
        raise ValueError("use --monitor FILE TEST_MS without calibration for unaligned receivers")
    out = {
        "status": "monitor_only",
        "candidate_bearings_deg": [],
        "repeats": args.repeats,
        "duration_ms": args.duration_ms,
        "phase_channels": n,
        "monitors": [],
    }
    with ExitStack() as stack:
        opened = _recordings(stack, [c[0] for c in [*channels, *monitors]])
        layouts = []
        total = 0
        for i, (m, _) in enumerate(opened):
            if i < n:
                if m["frequency"] != opened[0][0]["frequency"]:
                    raise ValueError("phase channels require a common centre frequency")
                wanted = times
            else:
                start = Fraction(str(float(monitors[i - n][1])))
                wanted = [start + t for t in offsets]
            starts, count = _sample_windows(m, wanted, duration, i < n)
            total += count * len(starts)
            if total > 8_388_608:
                raise ValueError(
                    "reduce window duration or repeats to read at most 8388608 samples"
                )
            layouts.append((starts, count))
        tones = []
        for i, ((m, f), (starts, count)) in enumerate(zip(opened, layouts, strict=True)):
            if i < n:
                offset = (args.freq - m["frequency"]) / m["sample_rate"]
                if not 2 * BLOCKS / count <= abs(offset) < 0.5:
                    raise ValueError("choose a tone inside every phase channel and away from DC")
                tones.append([_tone(f, m["datatype"], s, count, offset) for s in starts])
            else:
                out["monitors"].append(_monitor(f, m, starts, count, args.freq, args.search_hz))
    if n:
        out.update(_array_fit(edges, tones, fractions, args.reference))
    return out


def switched(looks) -> dict:
    """Each observation brackets the rotating directional antenna B with the fixed A."""
    if not 8 <= len(looks) <= 72:
        raise ValueError("provide 8 to 72 headings around a full turn")
    levels = {}
    for az, first, directional, last in looks:
        if (
            not 0 <= az < 360
            or az in levels
            or not all(-200 <= x < 0 for x in (first, directional, last))
        ):
            raise ValueError("use distinct headings in [0, 360) and finite negative dBFS levels")
        if abs(first - last) > 2:
            raise ValueError("reference changed by more than 2 dB during switching")
        levels[az] = directional - (first + last) / 2
    angles = sorted(levels)
    gaps = [b - a for a, b in zip(angles, [*angles[1:], angles[0] + 360], strict=True)]
    if max(gaps) > 45:
        raise ValueError("cover the whole circle with gaps of 45 degrees or less")
    peak = max(levels, key=levels.get)
    if sum(math.isclose(v, levels[peak], abs_tol=1e-6) for v in levels.values()) > 1:
        raise ValueError("tied strongest headings, sweep again with smaller steps")
    margin = levels[peak] - max(v for a, v in levels.items() if abs(_wrap(a - peak)) >= 90)
    if margin < 3:
        raise ValueError("no clear directional peak over the opposite half of the sweep")
    return {
        "best_tested_heading_deg": peak,
        "max_step_deg": max(gaps),
        "opposite_margin_db": margin,
        "warning": "Repeat in reverse. A changing signal or reflections can move the peak.",
    }


def add_parser(sub):
    p = sub.add_parser("bearing", help="offline antenna trials for a steady test beacon")
    modes = p.add_subparsers(dest="method", required=True)
    planner = modes.add_parser("plan", help="check spacing")
    mode = modes.add_parser("phase", help="two aligned SigMF recordings")
    for command in (planner, mode):
        command.add_argument("--freq", type=parse_hz, required=True, help="beacon RF, e.g. 145M")
        command.add_argument(
            "--spacing", type=float, required=True, help="antenna spacing in metres"
        )
    mode.add_argument("a")
    mode.add_argument("b")
    mode.add_argument("--axis", type=float, required=True, help="A to B, degrees true")
    mode.add_argument(
        "--reference", type=float, required=True, help="known calibration bearing, degrees true"
    )
    mode.add_argument(
        "--starts",
        nargs=3,
        type=int,
        required=True,
        metavar=("BEFORE", "TEST", "AFTER"),
        help="sample offsets",
    )
    mode.add_argument("--count", type=int, default=8192, help="samples per window")
    array = modes.add_parser(
        "array", help="repeat a trial on up to eight aligned or free-running receivers"
    )
    array.add_argument("--freq", type=parse_hz, required=True, help="test beacon RF, e.g. 145M")
    array.add_argument("--reference", type=float, help="known bearing, degrees true")
    array.add_argument(
        "--channel",
        nargs=3,
        action="append",
        metavar=("FILE", "EAST_M", "NORTH_M"),
        help="qualified, aligned SigMF and antenna coordinates",
    )
    array.add_argument(
        "--starts-ms",
        nargs=3,
        type=float,
        metavar=("BEFORE", "TEST", "AFTER"),
        help="elapsed times on aligned streams",
    )
    array.add_argument("--duration-ms", type=float, required=True, help="duration per window")
    array.add_argument("--repeats", type=int, default=4, help="consecutive test windows (3–12)")
    array.add_argument(
        "--monitor",
        nargs=2,
        action="append",
        metavar=("FILE", "TEST_MS"),
        help="free-running channel, activity only",
    )
    array.add_argument(
        "--search-hz", type=parse_hz, default=2500, help="monitor search either side of beacon (Hz)"
    )
    swap = modes.add_parser("switch", help="fixed A and rotating directional B with one receiver")
    swap.add_argument(
        "--look",
        nargs=4,
        type=float,
        action="append",
        required=True,
        metavar=("DEG", "A", "B", "A2"),
        help="heading and three successive dBFS levels",
    )
    for method in (mode, array, swap):
        method.add_argument(
            "--skyline", metavar="FILE", help="saved local horizon JSON, context only"
        )
        method.add_argument(
            "--reflectors",
            nargs=3,
            metavar=("FILE", "SITE_LAT", "SITE_LON"),
            help="saved prop reflectors JSON and receiving site, context only",
        )
    p.set_defaults(fn=run)


def run(args):
    try:
        if args.method == "plan":
            result = plan(args.freq, args.spacing)
        elif args.method == "phase":
            result = phase_pair(
                args.a,
                args.b,
                args.freq,
                args.spacing,
                args.axis,
                args.reference,
                args.starts,
                args.count,
            )
        elif args.method == "array":
            result = phase_array(args)
        else:
            result = switched(args.look)
        if args.method != "plan" and (args.skyline or args.reflectors):
            from . import bearing_terrain

            headings = (
                [result["best_tested_heading_deg"]]
                if args.method == "switch"
                else result["candidate_bearings_deg"]
            )
            if args.skyline:
                result["terrain"] = bearing_terrain.hints(args.skyline, headings)
            if args.reflectors:
                file, lat, lon = args.reflectors
                result["reflections"] = bearing_terrain.reflection_hints(
                    file, headings, float(lat), float(lon)
                )
    except (ValueError, OSError, KeyError, TypeError, OverflowError, RecursionError) as exc:
        raise SystemExit(f"sdrdsp bearing: {exc}") from None
    print(json.dumps(result, allow_nan=False))
