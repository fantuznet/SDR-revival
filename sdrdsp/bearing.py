"""Offline bearing trials for a steady test beacon. See docs/bearing.md."""

from __future__ import annotations

import json
import math
from contextlib import ExitStack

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
        channels = []
        for base in (a, b):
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
            if length % size or starts[2] + count > length // size:
                raise ValueError("incomplete sample window")
            channels.append((meta, f))
        left, right = (ch[0] for ch in channels)
        if left["data"].samefile(right["data"]):
            raise ValueError("use two distinct channels")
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
    p = sub.add_parser("bearing", help="offline two-antenna trials for a steady test beacon")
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
        else:
            result = switched(args.look)
    except (ValueError, OSError, KeyError, TypeError, OverflowError, RecursionError) as exc:
        raise SystemExit(f"sdrdsp bearing: {exc}") from None
    print(json.dumps(result, allow_nan=False))
