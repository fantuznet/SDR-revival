"""Waterfall of a SigMF recording, small enough to send to a web page.

    python3 -m sdrdsp waterfall rec.sigmf-meta --rows 300 --bins 512 > wf.json

Each row is the average power spectrum (Welch: up to 8 Hann-windowed FFTs)
of one slice of the recording in dBFS per bin (a full-scale tone reads 0 dB,
as in the live spectrum), quantised to 0..255 between the 5th and
99.8th percentile so weak signals stay visible. Pure numpy and a memory map:
a 10 GB recording costs the same as a small one. The dashboard's capture
browser draws it and puts decodes (annotations, replay runs) on top.

With a Vulkan GPU (sdrdsp.accel, docs/gpu.md) the FFTs run there, 64 rows
per submission; --accel off keeps everything in numpy.
"""

from __future__ import annotations

import base64
import json
import sys

import numpy as np

from . import sigmf_io
from .spectrum import enbw_bins, levels

MAX_BINS = 4096
MAX_ROWS = 2000


def _complex(raw: np.ndarray, datatype: str) -> np.ndarray:
    if datatype == "cf32_le":
        return raw
    f = raw.astype(np.float32)
    if datatype == "cu8":
        f = (f - 127.5) / 127.5
    elif datatype == "ci8":
        f /= 128.0
    else:
        f /= 32768.0
    return f[0::2] + 1j * f[1::2]


GPU_ROWS = 64


def _gpu_spectrum(bins, counts, win, mode):
    """A Vulkan spectrum plan when mode allows and a GPU works, else None."""
    from . import accel

    mode = accel.resolve_mode(mode)
    # Waterfall FFTs are small: only the Vulkan path is worth a GPU round trip.
    if mode in ("off", "cpu", "cuda") or bins & (bins - 1) or not accel.probe().get("selected"):
        return None
    from .accel.vulkan import Spectrum, VulkanError

    try:
        return Spectrum(bins, GPU_ROWS, next(iter(counts)), win)
    except VulkanError as e:
        print(f"sdrdsp: GPU waterfall unavailable ({e}); using the CPU", file=sys.stderr)
        return None


def compute(
    base, rows=256, bins=512, start_s=0.0, seconds=None, ffts_per_row=8, accel=None
) -> dict:
    meta = sigmf_io.read_meta(base)
    rows = max(1, min(int(rows), MAX_ROWS))
    bins = max(16, min(int(bins), MAX_BINS))
    bps, comp = sigmf_io.DATATYPES[meta["datatype"]]
    rate = meta["sample_rate"]
    path = meta["data"]
    total = path.stat().st_size // bps
    first = min(total, max(0, int(start_s * rate)))
    last = total if seconds is None else min(total, first + int(seconds * rate))
    span = last - first
    if meta["datatype"] == "cf32_le":
        mm = np.memmap(path, dtype=np.complex64, mode="r")
    else:
        mm = np.memmap(path, dtype=comp, mode="r")
    win = np.hanning(bins).astype(np.float32)
    # Scale like sdrdsp.spectrum.power_db: a tone on a bin reads its power in dBFS.
    scale = float(np.sum(win, dtype=np.float64)) ** 2
    out = np.full((rows, bins), -200.0, dtype=np.float32)
    per_row = span / rows if rows else 0

    def frame(s0):
        if meta["datatype"] == "cf32_le":
            return np.asarray(mm[s0 : s0 + bins])
        return _complex(np.asarray(mm[2 * s0 : 2 * (s0 + bins)]), meta["datatype"])

    plan = []  # (row, frame starts)
    for r in range(rows):
        a = first + int(r * per_row)
        b = first + int((r + 1) * per_row)
        if b - a < bins:
            continue
        n = min(ffts_per_row, max(1, (b - a) // bins))
        plan.append((r, np.linspace(a, b - bins, num=n).astype(int)))
    counts = {len(st) for _, st in plan}
    frame_counts = [(r, len(st)) for r, st in plan]
    spectrum = _gpu_spectrum(bins, counts, win, accel) if len(counts) == 1 else None
    if spectrum is not None:
        nf = counts.pop()
        for i in range(0, len(plan), GPU_ROWS):
            chunk = plan[i : i + GPU_ROWS]
            frames = np.zeros((GPU_ROWS * nf, bins), dtype=np.complex64)
            for j, (_, starts) in enumerate(chunk):
                for f, s0 in enumerate(starts):
                    frames[j * nf + f] = frame(s0)
            try:
                power = spectrum.run(frames)
            except Exception as e:
                print(f"sdrdsp: GPU waterfall failed ({e}); using the CPU", file=sys.stderr)
                spectrum.close()
                spectrum = None
                plan = plan[i:]
                break
            for j, (r, _) in enumerate(chunk):
                out[r] = 10 * np.log10(np.fft.fftshift(power[j]) / nf / scale + 1e-20)
        else:
            plan = []
            spectrum.close()
    for r, starts in plan:
        acc = np.zeros(bins, dtype=np.float64)
        for s0 in starts:
            acc += np.abs(np.fft.fftshift(np.fft.fft(frame(s0) * win))) ** 2
        out[r] = 10 * np.log10(acc / len(starts) / scale + 1e-20)
    valid = out[out > -199]
    lo, hi = np.percentile(valid, [5, 99.8]) if valid.size else (-120.0, 0.0)
    hi = max(hi, lo + 1)
    q = np.clip((out - lo) / (hi - lo) * 255, 0, 255).astype(np.uint8)
    # Use the original rows, including those processed on the GPU. Empty
    # slices have no measurement. Percentile clipping only affects colours.
    enbw = enbw_bins(win)
    readings = [
        levels(out[r], rate, bins, enbw, count)
        for r, count in frame_counts
        if np.any(out[r] > -199)
    ]
    return {
        "rows": rows,
        "bins": bins,
        "units": "dBFS",
        "enbw_bins": round(enbw, 4),
        "floor_dbfs_hz": round(float(np.median([v["floor_dbfs_hz"] for v in readings])), 2)
        if readings
        else None,
        "peak_dbfs": round(max(v["peak_dbfs"] for v in readings), 2) if readings else None,
        "sample_rate": rate,
        "frequency": meta["frequency"],
        "start_s": first / rate,
        "seconds": span / rate,
        "total_seconds": total / rate,
        "row_seconds": per_row / rate,
        "min_db": round(float(lo), 1),
        "max_db": round(float(hi), 1),
        "data": base64.b64encode(q.tobytes()).decode(),
    }


def cmd_waterfall(args) -> None:
    res = compute(args.base, args.rows, args.bins, args.start, args.seconds, accel=args.accel)
    json.dump(res, sys.stdout)
    sys.stdout.write("\n")


def add_parser(sub) -> None:
    p = sub.add_parser("waterfall", help="waterfall of a SigMF recording as JSON (dashboard)")
    p.add_argument("base", help="recording, x.sigmf-meta")
    p.add_argument("--rows", type=int, default=256)
    p.add_argument("--bins", type=int, default=512)
    p.add_argument("--start", type=float, default=0.0, help="seconds into the recording")
    p.add_argument("--seconds", type=float, help="length to show (default: all)")
    p.add_argument(
        "--accel",
        choices=["auto", "cuda", "vulkan", "cpu", "off"],
        help="FFTs on a Vulkan GPU when there is one (auto)",
    )
    p.set_defaults(fn=cmd_waterfall)
