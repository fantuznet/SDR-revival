"""Signal hunter (Mayhem's Signal Hunter, Flipper's Frequency Analyzer).

Watches a band in short FFT frames. Each bin keeps its own noise floor,
which follows slowly (a few seconds), so steady carriers fade into the
floor while short bursts stand out. When any bin rises `threshold` dB over
its floor, recording starts (with a few ms from before the trigger) and
goes on until the band has been quiet for `hold`. Each catch becomes a small
SigMF recording plus one line in hunt.jsonl: when, where (frequency), how
long, how strong, and the pulse analyzer's guess of what it was.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .. import sigmf_io
from . import pulses
from .captures import iq_to_pulses

BANDS = {  # name: (centre Hz, default rate)
    "433": (433.92e6, 2e6),
    "868": (868.5e6, 2e6),
    "315": (315.0e6, 2e6),
    "915": (915.0e6, 2.4e6),
}


@dataclass
class Catch:
    start: int
    end: int
    offset: float
    peak_db: float
    snr_db: float
    cut: bool = False


class Hunter:
    def __init__(
        self,
        rate: float,
        freq: float = 0.0,
        threshold_db: float = 12.0,
        nfft: int = 512,
        avg: int = 4,
        pre_ms: float = 5.0,
        hold_ms: float = 30.0,
        max_ms: float = 3000.0,
        min_ms: float = 0.5,
        floor_s: float = 4.0,
        on_catch: Callable[[np.ndarray, Catch], None] | None = None,
    ):
        self.rate, self.freq, self.nfft, self.avg = rate, freq, nfft, avg
        self.threshold = threshold_db
        self.pre = int(pre_ms * 1e-3 * rate)
        self.hold = int(hold_ms * 1e-3 * rate)
        self.max = int(max_ms * 1e-3 * rate)
        self.min = int(min_ms * 1e-3 * rate)
        self.alpha = min(1.0, (nfft * avg / rate) / floor_s)
        self.frame = nfft * avg
        self.win = np.hanning(nfft).astype(np.float32)
        self.freqs = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
        dc = np.abs(self.freqs) < 2.5 * rate / nfft
        self.mask = ~dc  # the DC spike of cheap radios is never a signal
        self.floor: np.ndarray | None = None
        self.warm: list[np.ndarray] = []
        self.on_catch = on_catch
        self.catches: list[Catch] = []
        self.buf = np.zeros(0, np.complex64)
        self.buf_start = 0
        self.rec: Catch | None = None
        self.last_active = 0
        self.leftover = np.zeros(0, np.complex64)
        self.pos = 0  # sample index of leftover[0]

    def feed(self, block: np.ndarray) -> None:
        block = block.astype(np.complex64, copy=False)
        x = np.concatenate((self.leftover, block))
        start = self.pos
        self.buf = np.concatenate((self.buf, block))
        step = self.nfft * self.avg
        nf = x.size // step
        if nf:
            seg = x[: nf * step].reshape(nf * self.avg, self.nfft) * self.win
            p = np.abs(np.fft.fftshift(np.fft.fft(seg, axis=1), axes=1)) ** 2
            p = p.reshape(nf, self.avg, self.nfft).mean(axis=1)
            # Three neighbouring bins together: a burst is never one bin wide,
            # noise spikes usually are.
            p = (p + np.roll(p, 1, axis=1) + np.roll(p, -1, axis=1)) / 3
            pdb = 10 * np.log10(p + 1e-20)
            for i in range(nf):
                self._frame(start + i * step, pdb[i])
        # Keep only the samples a catch may still need.
        keep_from = self.rec.start if self.rec else start + x.size - self.pre - step
        drop = max(0, keep_from - self.buf_start)
        if drop:
            self.buf = self.buf[drop:]
            self.buf_start += drop
        used = nf * step
        self.leftover = x[used:]
        self.pos = start + used

    def _frame(self, s0: int, pdb: np.ndarray) -> None:
        if self.floor is None:
            self.warm.append(pdb)
            if len(self.warm) >= 8:
                self.floor = np.median(np.array(self.warm), axis=0)
            return
        excess = np.where(self.mask, pdb - self.floor, -99.0)
        k = int(np.argmax(excess))
        active = excess[k] > self.threshold
        if self.rec is None:
            self.floor += self.alpha * (pdb - self.floor)
            if active:
                self.rec = Catch(
                    max(self.buf_start, s0 - self.pre),
                    0,
                    float(self.freqs[k]),
                    float(pdb[k]),
                    float(excess[k]),
                )
                self.last_active = s0 + self.frame
            return
        # Recording: the floor still creeps up a little (a new steady carrier).
        self.floor += 0.1 * self.alpha * (pdb - self.floor)
        if active:
            self.last_active = s0 + self.frame
            if excess[k] > self.rec.snr_db:
                self.rec.offset, self.rec.peak_db, self.rec.snr_db = (
                    float(self.freqs[k]),
                    float(pdb[k]),
                    float(excess[k]),
                )
        end_quiet = s0 - self.last_active >= self.hold
        too_long = s0 + self.frame - self.rec.start >= self.max
        if end_quiet or too_long:
            self.rec.end = min(s0 + self.frame, self.last_active + self.hold)
            if too_long:
                self.rec.cut = True
                # Something steady keyed up: make it part of the floor.
                self.floor = np.maximum(self.floor, pdb - 1.0)
            self._finish()

    def _finish(self) -> None:
        rec, self.rec = self.rec, None
        if rec is None or rec.end - rec.start < self.min + self.pre:
            return
        a = rec.start - self.buf_start
        snippet = self.buf[a : a + (rec.end - rec.start)].copy()
        self.catches.append(rec)
        if self.on_catch:
            self.on_catch(snippet, rec)

    def flush(self) -> None:
        if self.rec is not None:
            self.rec.end = self.buf_start + self.buf.size
            self._finish()


def describe(snippet: np.ndarray, rate: float, offset: float, mode: str = "auto") -> dict:
    """The analyzer's view of a catch. auto: OOK first, FSK when the envelope
    shows no frames (an FSK burst is one long, steady carrier)."""
    res: dict = {"distinct": [], "frames": 0}
    used = mode
    for m in ("ook", "fsk") if mode == "auto" else (mode,):
        durs = iq_to_pulses(snippet, rate, m, offset=offset)
        res = pulses.analyse(durs) if durs else {"distinct": [], "frames": 0}
        used = m
        if res["distinct"]:
            break
    best = res["distinct"][0] if res["distinct"] else None
    return {
        "modulation": used if best else None,
        "summary": pulses.summary(res) if best else "no pulse frames",
        "families": best["families"] if best else [],
        "encoding": best["encoding"] if best else None,
        "hex": best["hex"] if best else "",
    }


class Saver:
    """on_catch for Hunter: SigMF snippet + a line in hunt.jsonl."""

    def __init__(
        self,
        out: Path,
        rate: float,
        freq: float,
        mode: str = "auto",
        keep: bool = True,
        clock=time.time,
        echo: Callable[[dict], None] | None = None,
    ):
        self.out, self.rate, self.freq, self.mode, self.keep = Path(out), rate, freq, mode, keep
        self.out.mkdir(parents=True, exist_ok=True)
        self.clock, self.echo = clock, echo
        self.count = 0

    def __call__(self, snippet: np.ndarray, c: Catch) -> None:
        self.count += 1
        now = self.clock()
        stamp = datetime.fromtimestamp(now, UTC)
        f = self.freq + c.offset
        info = {
            "time": round(now, 3),
            "freq": round(f),
            "offset": round(c.offset),
            "duration_ms": round((c.end - c.start) / self.rate * 1e3, 2),
            "peak_db": round(c.peak_db, 1),
            "snr_db": round(c.snr_db, 1),
            "cut": c.cut,
        }
        info.update(describe(snippet, self.rate, c.offset, self.mode))
        if self.keep:
            base = self.out / f"hunt-{stamp:%Y%m%dT%H%M%S}-{self.count:04d}-{f / 1e6:.3f}M"
            sigmf_io.write_samples(
                base,
                snippet,
                self.rate,
                self.freq,
                datatype="ci16_le",
                description=f"signal hunter catch at {f / 1e6:.4f} MHz: {info['summary']}",
                recorder="sdrdsp gadget hunt",
                start=stamp,
                extra=sigmf_io.namespaced(
                    {"hunt_offset": info["offset"], "hunt_snr_db": info["snr_db"]}
                ),
            )
            info["file"] = base.name + ".sigmf-meta"
        with (self.out / "hunt.jsonl").open("a") as fh:
            fh.write(json.dumps(info) + "\n")
        if self.echo:
            self.echo(info)


def read_log(path: Path, limit: int = 50) -> list[dict]:
    try:
        lines = Path(path).read_text().splitlines()[-limit:]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out[::-1]
