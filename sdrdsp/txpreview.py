"""What a transmission looks like before it goes out: the same samples, measured.

`sdrdsp tx-test --preview` builds the chain that would feed the radio, runs its
first seconds into this meter instead, and prints the result as JSON: level,
occupied width, what lies outside the width the band check counts with, a
spectrum and a small waterfall around the signal. No radio is opened.

It sees the numbers handed to the radio, not what the radio makes of them:
harmonics, LO leakage and the steps of an 8-bit converter come on top.
"""

from __future__ import annotations

import math

import numpy as np

SECONDS = 10.0  # of a transmission, at most
MAX_SAMPLES = 24_000_000  # of a playback at a high rate
BINS, ROWS = 160, 48
FLOOR_DB = -100
MIN_VIEW_HZ = 10_000.0
# The resamplers' input rates (sdrdsp.tx): images sit around their multiples.
IMAGE_STEPS_HZ = (48_000.0, 240_000.0)


def _db(value: float) -> float | None:
    return round(10 * math.log10(value), 1) if value > 1e-20 else None


class Meter:
    """Feed it the samples in pieces, then ask for the result()."""

    def __init__(self, rate: float, offset: float, width: float, samples: int):
        self.rate, self.offset, self.width = float(rate), float(offset), float(width)
        self.view = min(max(4 * width, MIN_VIEW_HZ), self.rate)
        size = math.ceil(math.log2(4 * self.rate * BINS / self.view))
        # Short transmissions get a short transform: at least a few of them must fit.
        most = max(8, int(math.log2(max(samples, 1024) / 4)))
        self.size = 2 ** min(max(size, 12), 17, most)
        self.window = np.kaiser(self.size, 14)
        self.scale = float(np.sum(self.window**2)) * self.size
        self.per_row = max(1, math.ceil(samples / self.size / ROWS))
        self.rest = np.empty(0, np.complex64)
        self.total = np.zeros(self.size)
        self.rows: list[np.ndarray] = []
        self.row, self.in_row, self.count = np.zeros(self.size), 0, 0
        self.seen, self.peak, self.energy = 0, 0.0, 0.0

    def feed(self, x: np.ndarray) -> None:
        if x.size:
            power = x.real.astype(float) ** 2 + x.imag.astype(float) ** 2
            self.seen += x.size
            self.peak = max(self.peak, float(power.max()))
            self.energy += float(power.sum())
        x = np.concatenate((self.rest, x))
        for at in range(0, x.size - self.size + 1, self.size):
            self._block(x[at : at + self.size])
        self.rest = x[x.size - x.size % self.size :]

    def _block(self, x: np.ndarray) -> None:
        power = np.abs(np.fft.fft(x * self.window)) ** 2 / self.scale
        self.total += power
        self.count += 1
        self.row += power
        self.in_row += 1
        if self.in_row == self.per_row:
            self._end_row()

    def _end_row(self) -> None:
        self.rows.append(self._around(self.row / self.in_row))
        self.row, self.in_row = np.zeros(self.size), 0

    def _around(self, power: np.ndarray) -> np.ndarray:
        """The view in BINS steps, the strongest line of each."""
        hz = -self.view / 2 + (np.arange(BINS * 4) + 0.5) * self.view / BINS / 4
        at = np.round((self.offset + hz) * self.size / self.rate).astype(int) % self.size
        # Between two looked-up lines there may be others: take them in as well.
        reach = max(1, math.ceil(self.view / BINS / 4 / (self.rate / self.size) / 2))
        near = np.max([power[(at + k) % self.size] for k in range(-reach, reach + 1)], 0)
        return near.reshape(BINS, 4).max(1)

    def result(self) -> dict:
        if not self.count and self.rest.size:
            self._block(np.concatenate((self.rest, np.zeros(self.size - self.rest.size))))
        if self.in_row:
            self._end_row()
        power = self.total / max(self.count, 1)
        away = np.fft.fftfreq(self.size, 1 / self.rate) - self.offset
        away = (away + self.rate / 2) % self.rate - self.rate / 2  # from the signal
        inside = np.abs(away) <= self.width / 2
        whole = float(power.sum())
        lost = float(power[~inside].sum())
        top = float(power.max()) or 1.0
        order = np.argsort(away)
        share = np.cumsum(power[order]) / (whole or 1.0)
        low, high = np.searchsorted(share, (0.005, 0.995))
        outside = np.where(inside, 0.0, power)
        out = {
            "seconds": round(self.seen / self.rate, 3),
            "peak_dbfs": _db(self.peak),
            "mean_dbfs": _db(self.energy / max(self.seen, 1)),
            "occupied_hz": round(float(away[order][min(high, self.size - 1)] - away[order][low]))
            if whole
            else None,
            "planned_hz": round(self.width),
            "outside_db": max(_db(lost / whole) or FLOOR_DB, FLOOR_DB) if whole else None,
            "strongest_outside_hz": round(float(away[int(outside.argmax())])) if lost else None,
            "images_db": self._images(power, away, top) if whole else None,
            "spectrum": {
                "from_hz": -self.view / 2 + self.view / BINS / 2,
                "step_hz": self.view / BINS,
                "db": self._levels(self._around(power), top),
            },
        }
        loudest = max((float(r.max()) for r in self.rows), default=0.0) or 1.0
        out["waterfall"] = [self._levels(r, loudest) for r in self.rows]
        return out

    def _images(self, power: np.ndarray, away: np.ndarray, top: float) -> float:
        """The strongest line where the resamplers' images would be, against the signal's."""
        width = max(self.width, 4 * self.rate / self.size) / 2
        there = np.zeros(self.size, bool)
        for step in IMAGE_STEPS_HZ:
            order = np.round(away / step)
            there |= (order != 0) & (np.abs(away - order * step) <= width)
        return max(_db(float(np.max(power, where=there, initial=0.0)) / top) or FLOOR_DB, FLOOR_DB)

    @staticmethod
    def _levels(power: np.ndarray, top: float) -> list[int]:
        db = 10 * np.log10(np.maximum(power / top, 1e-30))
        return np.round(np.maximum(db, FLOOR_DB)).astype(int).tolist()


def run(baseband, rate: float, offset: float, width: float, seconds: float) -> dict:
    """Measure the first seconds of a transmit chain (a GNU Radio source block)."""
    from gnuradio import blocks, gr

    samples = int(min(seconds, SECONDS) * rate)
    samples = min(samples, MAX_SAMPLES)
    meter = Meter(rate, offset, width, samples)

    class Sink(gr.sync_block):
        def __init__(self):
            gr.sync_block.__init__(self, "sdrdsp_tx_preview", [np.complex64], None)

        def work(self, input_items, output_items):
            meter.feed(input_items[0])
            return len(input_items[0])

    graph = gr.top_block("sdrdsp tx preview")
    head, sink = blocks.head(gr.sizeof_gr_complex, samples), Sink()  # Python owns its blocks
    graph.connect(baseband, head, sink)
    graph.run()
    return meter.result()
