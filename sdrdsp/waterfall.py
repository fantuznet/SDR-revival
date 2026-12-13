"""Waterfall of a SigMF recording, small enough to send to a web page.

    python3 -m sdrdsp waterfall rec.sigmf-meta --rows 300 --bins 512 > wf.json

Each row is the average power spectrum (Welch: up to 8 Hann-windowed FFTs)
of one slice of the recording, quantised to 0..255 between the 5th and
99.8th percentile so weak signals stay visible. Pure numpy and a memory map:
a 10 GB recording costs the same as a small one. The dashboard's capture
browser draws it and puts decodes (annotations, replay runs) on top.
"""

from __future__ import annotations

import base64
import json
import sys

import numpy as np

from . import sigmf_io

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


def compute(base, rows=256, bins=512, start_s=0.0, seconds=None, ffts_per_row=8) -> dict:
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
    out = np.full((rows, bins), -200.0, dtype=np.float32)
    per_row = span / rows if rows else 0
    for r in range(rows):
        a = first + int(r * per_row)
        b = first + int((r + 1) * per_row)
        if b - a < bins:
            continue
        starts = np.linspace(a, b - bins, num=min(ffts_per_row, max(1, (b - a) // bins))).astype(
            int
        )
        acc = np.zeros(bins, dtype=np.float64)
        for s0 in starts:
            if meta["datatype"] == "cf32_le":
                x = np.asarray(mm[s0 : s0 + bins])
            else:
                x = _complex(np.asarray(mm[2 * s0 : 2 * (s0 + bins)]), meta["datatype"])
            acc += np.abs(np.fft.fftshift(np.fft.fft(x * win))) ** 2
        out[r] = 10 * np.log10(acc / len(starts) / bins + 1e-20)
    valid = out[out > -199]
    lo, hi = np.percentile(valid, [5, 99.8]) if valid.size else (-120.0, 0.0)
    hi = max(hi, lo + 1)
    q = np.clip((out - lo) / (hi - lo) * 255, 0, 255).astype(np.uint8)
    return {
        "rows": rows,
        "bins": bins,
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
    res = compute(args.base, args.rows, args.bins, args.start, args.seconds)
    json.dump(res, sys.stdout)
    sys.stdout.write("\n")


def add_parser(sub) -> None:
    p = sub.add_parser("waterfall", help="waterfall of a SigMF recording as JSON (dashboard)")
    p.add_argument("base", help="recording, x.sigmf-meta")
    p.add_argument("--rows", type=int, default=256)
    p.add_argument("--bins", type=int, default=512)
    p.add_argument("--start", type=float, default=0.0, help="seconds into the recording")
    p.add_argument("--seconds", type=float, help="length to show (default: all)")
    p.set_defaults(fn=cmd_waterfall)
