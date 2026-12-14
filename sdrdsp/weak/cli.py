"""`sdrdsp weak`: find signals at or below the noise floor.

python3 -m sdrdsp weak demo all                          # every method, simulated, self-checked
python3 -m sdrdsp weak scan rec.sigmf-meta               # carrier, cycles, kurtosis, impulses
python3 -m sdrdsp weak scan rec.sigmf-meta --blank --excise
python3 -m sdrdsp weak match rec.sigmf-meta --template sync.sigmf-meta
python3 -m sdrdsp weak fold rec.sigmf-meta --period 0.5  # seconds between repeats
python3 -m sdrdsp weak coherence a.sigmf-meta b.sigmf-meta
python3 -m sdrdsp weak combine a.sigmf-meta b.sigmf-meta c.sigmf-meta --out /tmp/sum
python3 -m sdrdsp weak coincide box.jsonl pi.jsonl --window 0.02
"""

from __future__ import annotations

import json
import sys
import time

import numpy as np

from ..inventions._common import read_iq, read_jsonl, rounded
from . import detect
from .scene import DEMOS


def _print(obj) -> None:
    print(json.dumps(rounded(obj), indent=2, ensure_ascii=False))


def _load(path, seconds=None):
    x, rate, freq = read_iq(path)
    if seconds:
        x = x[: int(seconds * rate)]
    return x, rate, freq


def scan(
    x: np.ndarray, rate: float, nfft: int = 8192, blank: bool = False, excise: bool = False
) -> dict:
    """Everything that needs no prior knowledge of the signal, in one report."""
    out: dict = {"samples": len(x), "rate": rate, "noise_power": detect.noise_power(x)}
    if blank:
        x, frac = detect.blank_impulses(x)
        out["blanked_fraction"] = frac
    else:
        _, frac = detect.blank_impulses(x)
        out["impulse_fraction"] = frac
    if excise:
        x, frac = detect.excise(x, 256)
        out["excised_fraction"] = frac
    c = detect.carrier_search(x, rate, nfft)
    out["carrier"] = {
        "detected": c.detected,
        "offset_hz": c.freq_hz,
        "bin_snr_db": c.snr_db,
        "frames": c.frames,
    }
    if len(x) >= 4 * 256:
        k = detect.spectral_kurtosis(x, rate, 256)
        out["kurtosis"] = {
            "steady_bins_hz": k.freqs[k.low][:20].tolist(),
            "bursty_bins_hz": k.freqs[k.high][:20].tolist(),
            "frames": k.frames,
        }
    n = min(len(x), 1 << 20)
    _, _, cyc = detect.cyclic_spectrum(x[:n], rate, (1, 2, 3, 4, 6, 8))
    out["cycles_hz"] = sorted({round(abs(p.alpha_hz), 1) for p in cyc})[:10]
    return out


def _times(path, field: str) -> list[float]:
    """Event times from JSON lines (field t, or ts / time; ISO strings accepted)."""
    from datetime import datetime

    out = []
    for ev in read_jsonl(path):
        v = ev.get(field, ev.get("ts", ev.get("time")))
        if v is None:
            continue
        if isinstance(v, str):
            try:
                v = datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
        out.append(float(v))
    return out


def cmd_weak(args) -> int:
    a = args.action
    if a == "demo":
        names = list(DEMOS) if args.inputs in ([], ["all"]) else args.inputs
        unknown = [n for n in names if n not in DEMOS]
        if unknown:
            print(f"unknown demo {unknown[0]!r}; try: {', '.join(DEMOS)}", file=sys.stderr)
            return 2
        failed = 0
        for n in names:
            t = time.monotonic()
            res = DEMOS[n](args.seed)
            failed += not res["ok"]
            if len(names) == 1:
                _print(res)
            else:
                print(f"{'ok ' if res['ok'] else 'FAIL'} {n:12} {time.monotonic() - t:5.2f} s")
        return 1 if failed else 0
    need = {"scan": 1, "match": 1, "fold": 1, "coherence": 2, "combine": 2, "coincide": 2}[a]
    if len(args.inputs) < need:
        print(f"{a} needs {need} input file(s) or more", file=sys.stderr)
        return 2
    if a == "scan":
        x, rate, freq = _load(args.inputs[0], args.seconds)
        res = scan(x, rate, args.nfft, args.blank, args.excise)
        res["frequency"] = freq
        _print(res)
        return 0
    if a == "match":
        x, rate, _ = _load(args.inputs[0], args.seconds)
        if not args.template:
            print("match needs --template file.sigmf-meta", file=sys.stderr)
            return 2
        t, _, _ = read_iq(args.template)
        _, dets = detect.matched_filter(x, t, args.pfa)
        _print(
            {
                "template_samples": len(t),
                "detections": [
                    {"t_s": d.index / rate, "sample": d.index, "snr_db": d.snr_db} for d in dets
                ],
                "threshold": dets[0].threshold if dets else detect.pfa_threshold(args.pfa, len(x)),
            }
        )
        return 0
    if a == "fold":
        x, rate, _ = _load(args.inputs[0], args.seconds)
        if not args.period:
            print("fold needs --period SECONDS", file=sys.stderr)
            return 2
        prof, count = detect.fold(x, args.period * rate, coherent=not args.incoherent)
        p = np.abs(prof) ** 2 if not args.incoherent else prof
        norm = p / max(float(np.median(p)), 1e-30)
        i = int(np.argmax(norm))
        _print(
            {
                "repeats": count,
                "peak_s": i / rate,
                "peak_over_median": float(norm[i]),
                "coherent": not args.incoherent,
            }
        )
        return 0
    if a == "coherence":
        xa, rate, _ = _load(args.inputs[0], args.seconds)
        xb, _, _ = _load(args.inputs[1], args.seconds)
        c = detect.coherence(xa, xb, rate, args.nfft if args.nfft <= 4096 else 1024, args.pfa)
        _print(
            {
                "frames": c.frames,
                "threshold": c.threshold,
                "common_bins_hz": c.freqs[c.bins][:50].tolist(),
                "max_coherence": float(c.coh.max()),
            }
        )
        return 0
    if a == "combine":
        chans, rate, freq = [], 0.0, 0.0
        for p in args.inputs:
            x, rate, freq = _load(p, args.seconds)
            chans.append(x)
        out = detect.align_and_combine(chans, rate, max_lag=args.max_lag)
        res = {
            "delays_us": [d * 1e6 for d in out.delays_s],
            "quality": [q if q != float("inf") else None for q in out.quality],
            "weights": [abs(w) for w in out.weights],
        }
        if args.out:
            from .. import sigmf_io

            res["written"] = str(
                sigmf_io.write_samples(
                    args.out, out.samples, rate, freq, description="weak combine"
                )
            )
        _print(res)
        return 0
    # coincide
    chans = [_times(p, args.field) for p in args.inputs]
    res = detect.coincidence(chans, args.window, None, args.min_channels)
    _print(
        {
            "events": [len(c) for c in chans],
            "matches": len(res.matches),
            "expected_by_chance": res.expected,
            "p_value": res.p_value,
            "first": [[{"channel": ch, "t": t} for ch, t in m] for m in res.matches[:10]],
        }
    )
    return 0


def _entry(args) -> None:
    rc = cmd_weak(args)
    if rc:
        raise SystemExit(rc)


def add_parser(sub) -> None:
    p = sub.add_parser("weak", help="weak signals in heavy noise (docs/weak-signals.md)")
    p.add_argument(
        "action", choices=["demo", "scan", "match", "fold", "coherence", "combine", "coincide"]
    )
    p.add_argument("inputs", nargs="*", help="recordings (.sigmf-meta) or event logs (.jsonl)")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--seconds", type=float, help="use only the first SECONDS of each recording")
    p.add_argument("--nfft", type=int, default=8192)
    p.add_argument("--pfa", type=float, default=1e-3, help="false-alarm probability per search")
    p.add_argument("--blank", action="store_true", help="scan: remove impulses first")
    p.add_argument(
        "--excise", action="store_true", help="scan: zero bursty cells (spectral kurtosis)"
    )
    p.add_argument("--template", help="match: the known waveform as SigMF")
    p.add_argument("--period", type=float, help="fold: seconds between repeats")
    p.add_argument("--incoherent", action="store_true", help="fold: average power, not samples")
    p.add_argument("--max-lag", type=float, help="combine: largest delay to search (s)")
    p.add_argument("--out", help="combine: write the combined samples to this SigMF base")
    p.add_argument("--window", type=float, default=0.01, help="coincide: seconds")
    p.add_argument("--min-channels", type=int, default=2)
    p.add_argument("--field", default="t", help="coincide: time field in the JSON lines")
    p.set_defaults(fn=_entry)
