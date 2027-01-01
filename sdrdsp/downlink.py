"""Everything an amateur satellite sent during a recorded pass.

    sdrdsp downlink pass.sigmf-meta out --freq 437.625M --mode sstv
    sdrdsp downlink pass.sigmf-meta out --plan plan.json

`plan.json`, written by sdrbox from the satellite's orbit, holds the Doppler
shift through the recording and one or more transmitters:

    {"doppler": {"step": 5, "share": [2.1e-05, ...]},
     "downlinks": [{"freq": 437625000, "modes": ["sstv"]},
                   {"freq": 437625000, "modes": ["fsk"], "baud": 9600}]}

A transmitter with `"modes": []` is only listened for. `share` is the shift as a part of the frequency (received = sent * (1 + share)),
every `step` seconds from the start of the recording. Without it the frequency
is taken as steady, which is right for a signal on the ground only.

For each transmitter:

1. The recording is cut down to 48 kS/s around the frequency that the satellite
   has at that moment, so the Doppler shift is gone. The file is kept on
   request: gr-satellites and other programs read it too.
2. Every LOOK_S seconds: is a signal there, how strong, and how far from the
   middle? A line that stands still in the recording while the Doppler shift
   moves is a local carrier and does not count.
3. The decoders of its modes: SSTV pictures (sstv.py), AX.25 packets at 1200
   baud in tones (afsk_rx.py) or 1200 to 9600 baud FSK (g3ruh.py), and Morse
   beacons (cw.py).

Results: PNG pictures, packets.jsonl and packets.kss (KISS, read by
`gr_satellites NAME --kiss_in`), and one JSON document on the output.
numpy only; memory follows the length of the pass (about 0.1 MB a second).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import afsk_rx, cw, fastfft, g3ruh, iqscan, sigmf_io, sstv
from .gadgets.common import fm_demod

RATE = 48_000.0
KEEP_HZ, STOP_HZ = 15e3, 22e3  # of the cut: room for an offset of the transmitter
BLOCK_HZ = 16.0  # one FFT block lasts about this fraction of a second
MODES = ("sstv", "afsk", "fsk", "cw")
FM_HZ = {"sstv": 14e3, "afsk": 14e3}  # width before the FM demodulator
LOOK_S = 2.0
NFFT = 512
CHANNEL_HZ = 12.5e3  # the strength is given over the noise in this width
NARROW, WIDE = 2.5, 0.25  # a line this many times the noise, or a channel this much over it
MAX_OFFSET_HZ = 6e3
PIECE_S = 30.0
OVERLAP_S = 3.5
SAME_S = 0.3
MAX_S = 45 * 60.0
MAX_PLAN = 256 * 1024
MAX_DOWNLINKS = 8
MAX_ROWS = 5000
LEVEL = 0.1
KISS_END, KISS_ESC = b"\xc0", b"\xdb"


@dataclass(frozen=True)
class Downlink:
    freq: float
    modes: tuple[str, ...] = MODES
    baud: float = 9600.0
    deviation: float | None = None  # of fsk, Hz; a quarter of the baud rate if not known
    pictures: tuple[str, ...] = sstv.HEADERLESS  # looked for where no header was heard

    def __post_init__(self):
        if not self.freq > 0:
            raise ValueError("A transmitter needs its frequency")
        if unknown := set(self.modes) - set(MODES):
            what = ", ".join(sorted(unknown))
            raise ValueError(f"Unknown mode: {what} (known: {', '.join(MODES)})")
        if not 1200 <= self.baud <= 9600:
            raise ValueError("FSK packets are read at 1200 to 9600 baud")
        if self.deviation is not None and not 100 <= self.deviation <= 10_000:
            raise ValueError("The deviation of FSK packets is 100 Hz to 10 kHz")
        for name in self.pictures:
            sstv.mode_named(name)

    @property
    def fsk_width(self) -> float:
        """Of the filter before the FM demodulator (Carson, a little less)."""
        return 2 * (self.deviation or self.baud / 4) + 0.85 * self.baud


@dataclass(frozen=True)
class Doppler:
    """The frequency's change through a recording, as a part of the frequency."""

    step: float = 1.0
    share: np.ndarray = field(default_factory=lambda: np.zeros(1))

    def __post_init__(self):
        share = np.asarray(self.share, np.float64)
        object.__setattr__(self, "share", share)
        if not self.step > 0 or share.ndim != 1 or not 1 <= share.size <= 100_000:
            raise ValueError("The Doppler table needs a step and its values")
        if not np.all(np.abs(share) <= 1e-4):  # 30 km/s: no satellite of the Earth
            raise ValueError("The Doppler table holds impossible values")

    def at(self, t):
        return np.interp(t, np.arange(self.share.size) * self.step, self.share)

    def path(self, t: np.ndarray) -> np.ndarray:
        """The sum of the share over time, from 0 to each moment (seconds)."""
        knots = np.arange(self.share.size) * self.step
        steps = (self.share[1:] + self.share[:-1]) / 2 * self.step
        total = np.concatenate(([0.0], np.cumsum(steps)))
        k = np.clip((t / self.step).astype(np.int64), 0, self.share.size - 1)
        # Straight between two values, and level after the last one.
        return total[k] + (t - knots[k]) * (self.share[k] + self.at(t)) / 2


def _cut(
    f, datatype: str, rate: float, count: int, offset, turns, constant
) -> Iterator[np.ndarray]:
    """The channel around a moving frequency, at about RATE, piece by piece.

    `offset(t)` is where the channel's middle is (Hz from the recording's),
    `turns(t)` how often the carrier has turned since the start. Overlap-save as
    in iqscan.cuts, with the pick of bins following the frequency from block to
    block and the small rest turned off sample by sample."""
    n = 1 << max(9, round(math.log2(rate / BLOCK_HZ)))
    m = min(n, 8 * round(RATE / 8 * n / rate))
    edge, hop, keep = n // 8, n - n // 4, 3 * m // 4
    f_bins = np.fft.fftfreq(m, n / rate / m)
    stop = min(STOP_HZ, rate * m / n / 2)
    fall = np.clip((stop - np.abs(f_bins)) / (stop - min(KEEP_HZ, 0.7 * stop)), 0, 1)
    mask = (np.sin(np.pi / 2 * fall) ** 2 * (m / n)).astype(np.float32)
    bins = np.fft.ifftshift(np.arange(m) - m // 2)
    part = np.arange(keep) / m
    x = np.zeros(n, np.complex64)
    f.seek(0)
    left = count
    for b in range(iqscan.blocks(count, n)):
        have = 2 * edge if b else edge
        x[:have] = x[n - have :] if b else 0
        fresh = min(left, n - have)
        x[have : have + fresh] = iqscan.read_samples(f, fresh, datatype) - constant
        x[have + fresh :] = 0
        left -= fresh
        t = (b * hop + part * n) / rate
        k = round(float(offset(t[keep // 2])) * n / rate)
        y = fastfft.ifft(fastfft.fft(x)[(bins + k) % n] * mask)[m // 8 : m // 8 + keep]
        back = turns(t) - k * (edge / n + part)
        yield (y * np.exp(-2j * np.pi * np.mod(back, 1.0))).astype(np.complex64)


def noise_shape(looks: np.ndarray, bin_hz: float) -> tuple[np.ndarray, np.ndarray]:
    """(Hz from the middle, share of the noise) of a recording, from spectra spread over
    it: 1 where the noise is flat, less towards the edges, where the recorder's filter
    takes it away.

    The median leaves out what is there for less than half of the time. From the middle
    outwards the share only falls, so a signal that stays is not taken for noise either."""
    power = np.median(looks, axis=0).astype(np.float64)
    n = power.size
    level = np.convolve(power, np.ones(3) / 3, "same")
    level = np.minimum(level / (float(np.median(level[n // 4 : 3 * n // 4])) or 1.0), 1.0)
    low, high = level[: n // 2][::-1], level[n // 2 :]
    share = np.concatenate((np.minimum.accumulate(low)[::-1], np.minimum.accumulate(high)))
    return (np.arange(n) - n // 2) * bin_hz, np.maximum(share, 1e-4)


def centre(source, out, freq: float, doppler: Doppler | None = None) -> dict:
    """Cut the transmitter's channel out of a recording into `out` (ci16, about
    48 kS/s), its Doppler shift taken off. Returns {path, rate, samples, noise}, with
    `noise(hz)` the share of the noise that the recorder let through at a frequency."""
    doppler = doppler or Doppler()
    data, meta = sigmf_io.paths(Path(out).absolute())
    if data.exists() or meta.exists():
        raise ValueError(f"{data.name} is there already")
    with iqscan.open_pair(source) as (mf, iq, size):
        raw = json.loads(mf.read(iqscan.MAX_METADATA + 1))
        mf.seek(0)
        datatype, rate, middle = iqscan.read_metadata(mf)
        count = iqscan.sample_count(size, datatype)
        if not count:
            raise ValueError("The recording is empty")
        if count / rate > MAX_S:
            raise ValueError(f"The recording is longer than {MAX_S / 60:.0f} minutes")
        far = abs(freq - middle) + freq * float(np.abs(doppler.share).max())
        if far + CHANNEL_HZ / 2 > rate / 2:
            raise ValueError(
                f"{freq / 1e6:.4f} MHz lies outside the recording "
                f"({middle / 1e6:.4f} MHz, {rate / 1e3:.0f} kHz wide)"
            )
        bps = sigmf_io.DATATYPES[datatype][0]
        looks, means = zip(*iqscan.looks(iq, 0, count, bps, datatype, rate), strict=True)
        constant = np.complex64(np.mean(means))
        away, share = noise_shape(np.array(looks), rate / looks[0].size)

        def noise(hz):
            return np.interp(np.asarray(hz) - middle, away, share)

        def pieces(limit):
            return _cut(
                iq,
                datatype,
                rate,
                limit,
                lambda t: freq * (1 + doppler.at(t)) - middle,
                lambda t: (freq - middle) * t + freq * doppler.path(t),
                constant,
            )

        # One factor for the whole file, with 20 dB of room above the first part.
        n = 1 << max(9, round(math.log2(rate / BLOCK_HZ)))
        out_rate = rate * min(n, 8 * round(RATE / 8 * n / rate)) / n
        length = math.floor(count * out_rate / rate)
        first = np.concatenate(list(pieces(min(count, 8 * n))))
        rms = float(np.sqrt(np.mean(np.abs(first) ** 2)))
        scale = LEVEL * 32767 / rms if rms else 1.0
        data.parent.mkdir(parents=True, exist_ok=True)
        left = length
        try:
            with open(data, "xb") as f:
                for y in pieces(count):
                    v = np.rint(y[:left].view(np.float32) * scale)
                    np.clip(v, -32767, 32767).astype("<i2").tofile(f)
                    left -= min(left, y.size)
            capture = raw["captures"][0]
            doc = {
                "global": {
                    "core:datatype": "ci16_le",
                    "core:sample_rate": out_rate,
                    "core:version": raw["global"].get("core:version", "1.0.0"),
                    "core:recorder": "sdrdsp downlink",
                    "sdrbox:doppler_removed": bool(np.any(doppler.share)),
                    "core:extensions": [sigmf_io.EXTENSION],
                },
                "captures": [{**capture, "core:sample_start": 0, "core:frequency": freq}],
                "annotations": [],
            }
            meta.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        except BaseException:
            data.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            raise
    return {"path": str(meta), "rate": out_rate, "samples": length, "noise": noise}


class Channel:
    """A recording that `centre` wrote."""

    def __init__(self, path):
        meta = sigmf_io.read_meta(path)
        if meta["datatype"] != "ci16_le":
            raise ValueError("Expected a file of sdrdsp downlink")
        self.rate = float(meta["sample_rate"])
        self.data = np.memmap(meta["data"], "<i2", "r").reshape(-1, 2)
        self.size = self.data.shape[0]

    @property
    def seconds(self) -> float:
        return self.size / self.rate

    def read(self, start: int, stop: int, offset: float = 0.0) -> np.ndarray:
        start, stop = max(0, start), min(self.size, stop)
        x = self.data[start:stop].astype(np.float32).view(np.complex64)[:, 0]
        if offset:
            turn = np.mod(offset / self.rate * np.arange(start, stop), 1.0)
            x = (x * np.exp(-2j * np.pi * turn)).astype(np.complex64)
        return x

    def close(self) -> None:
        self.data._mmap.close()  # Windows cannot delete a file that is still mapped


@dataclass
class Signal:
    """What was there, whether or not it could be read."""

    seconds: float  # how long a signal was there
    db: float | None  # its strength over the noise in CHANNEL_HZ, best moment
    offset: float  # of the transmitter from its frequency
    first: float | None
    last: float | None
    levels: list[float]  # one value every LOOK_S seconds


def listen(channel: Channel, freq: float, doppler: Doppler, noise=None) -> Signal:
    """Every LOOK_S seconds: is there a signal, how strong and where?

    `noise` as from `centre`: noise that falls towards the edge of the recording would
    count as a signal on its other side (#626)."""
    size = round(LOOK_S * channel.rate)
    window = np.hanning(NFFT).astype(np.float32)
    hz = np.fft.fftshift(np.fft.fftfreq(NFFT, 1 / channel.rate))
    inside = np.abs(hz) <= KEEP_HZ
    hz = hz[inside]
    width = CHANNEL_HZ / (channel.rate / NFFT)
    levels, offs, seen = [], [], []
    for a in range(0, channel.size - size // 2, size):
        x = channel.read(a, a + size)
        rows = x.size // NFFT
        p = fastfft.power(x[: rows * NFFT].reshape(rows, NFFT) * window).mean(axis=0)
        p = np.fft.fftshift(p)[inside].astype(np.float64)
        if noise is not None:
            p /= noise(freq * (1 + doppler.at(a / channel.rate + LOOK_S / 2)) + hz)
        floor = float(np.percentile(p, 30)) or 1e-20
        over = np.maximum(p / floor - 1, 0)
        over[over < 0.35] = 0  # the average of 2 s of noise varies less than this
        total = float(over.sum()) / width
        levels.append(round(10 * math.log10(max(total, 1e-2)), 1))
        seen.append(total > WIDE or float(over.max()) > NARROW)
        offs.append(float((over * hz).sum() / over.sum()) if total else 0.0)
    seen = np.asarray(seen, bool)
    offs = np.asarray(offs)
    if not seen.any():
        return Signal(0.0, None, 0.0, None, None, levels)
    t = (np.arange(seen.size) + 0.5) * LOOK_S
    fixed = offs + freq * doppler.at(t)  # where it would be without the correction
    if np.ptp(fixed[seen] - offs[seen]) > 1000 and _wide(fixed[seen]) < 0.3 * _wide(offs[seen]):
        return Signal(0.0, None, 0.0, None, None, levels)  # it stood still: from the ground
    strength = np.asarray(levels)
    loud = seen & (strength >= np.percentile(strength[seen], 50))
    offset = float(np.median(offs[loud]))
    at = np.flatnonzero(seen)
    return Signal(
        round(float(seen.sum()) * LOOK_S, 1),
        float(strength[seen].max()),
        max(-MAX_OFFSET_HZ, min(MAX_OFFSET_HZ, offset)),
        round(float(at[0]) * LOOK_S, 1),
        round(float(at[-1] + 1) * LOOK_S, 1),
        levels,
    )


def _wide(x: np.ndarray) -> float:
    return float(np.median(np.abs(x - np.median(x)))) + 1.0


def lowpass(x: np.ndarray, rate: float, width: float) -> np.ndarray:
    """`width` Hz around the middle, with edges a tenth of it wide."""
    n = fastfft.good_size(x.size)
    away = np.abs(np.fft.fftfreq(n, 1 / rate))
    mask = np.clip(6 - 10 * away / width, 0, 1).astype(np.float32)
    padded = np.concatenate((x, np.zeros(n - x.size, np.complex64)))
    return fastfft.ifft(fastfft.fft(padded) * mask)[: x.size]


def _pieces(channel: Channel, offset: float, width: float) -> Iterator[tuple[float, np.ndarray]]:
    """(start in seconds, FM audio) of overlapping pieces."""
    size, over = round(PIECE_S * channel.rate), round(OVERLAP_S * channel.rate)
    for a in range(0, channel.size, size):
        x = channel.read(a, a + size + over, offset)
        if x.size < channel.rate * 0.05:
            return
        yield a / channel.rate, fm_demod(lowpass(x, channel.rate, width))


def _pictures(channel: Channel, offset: float, wanted) -> list[sstv.Picture]:
    """The whole pass at once: one picture may take minutes."""
    step = max(1, round(channel.rate / sstv.RATE))
    size, side = round(PIECE_S * channel.rate) // step * step, 256 * step
    out = []
    for a in range(0, channel.size, size):
        lo = max(0, a - side)
        x = channel.read(lo, a + size + side, offset)
        y = fm_demod(lowpass(x, channel.rate, FM_HZ["sstv"]))
        y = g3ruh.lowpass(y, channel.rate, 0.35 * channel.rate / step)
        out.append(y[a - lo : a - lo + size][::step])
    audio = np.concatenate(out) if out else np.zeros(0, np.float32)
    if audio.size < 5 * sstv.RATE:
        return []
    return sstv.decode(audio, channel.rate / step, wanted)


def _packets(channel: Channel, offset: float, link: Downlink, kind: str) -> list[dict]:
    width = FM_HZ["afsk"] if kind == "afsk" else link.fsk_width
    out: list[dict] = []
    for start, audio in _pieces(channel, offset, width):
        if kind == "afsk":
            got = afsk_rx.decode_audio(audio, channel.rate, start, frames=True)
        else:
            got = g3ruh.decode_audio(audio, channel.rate, link.baud, start)
        for row in got:
            again = (
                abs(row["time"] - o["time"]) < SAME_S and row["frame"] == o["frame"]
                for o in out[-50:]
            )
            if not any(again):
                out.append(row)
        if len(out) >= MAX_ROWS:
            break
    return out[:MAX_ROWS]


def _beacons(channel: Channel, offset: float) -> list[dict]:
    step = max(1, round(channel.rate / cw.RATE))
    rate = channel.rate / step
    size, side = round(PIECE_S * channel.rate) // step * step, 256 * step
    out = []
    for a in range(0, channel.size, size):
        lo = max(0, a - side)
        x = lowpass(channel.read(lo, a + size + side, offset), channel.rate, 0.8 * rate)
        out.append(x[a - lo : a - lo + size][::step])
    return cw.decode(np.concatenate(out), rate) if out else []


def kiss(frame: bytes) -> bytes:
    """One frame as TNCs and gr-satellites exchange it."""
    body = frame.replace(KISS_ESC, b"\xdb\xdd").replace(KISS_END, b"\xdb\xdc")
    return KISS_END + b"\x00" + body + KISS_END


def _printable(text: str) -> str:
    """The text of a packet, or nothing when it is binary telemetry."""
    clean = text.rstrip("\r\n\0")
    good = sum(c.isprintable() and ord(c) < 127 for c in clean)
    return re.sub(r"[^\x20-\x7e]", ".", clean) if clean and good >= 0.8 * len(clean) else ""


def decode(source, out, links, doppler: Doppler | None = None, keep: bool = False) -> dict:
    """Run every decoder of every transmitter; files go into the folder `out`."""
    links = list(links)
    if not 1 <= len(links) <= MAX_DOWNLINKS:
        raise ValueError(f"One to {MAX_DOWNLINKS} transmitters can be read at once")
    doppler = doppler or Doppler()
    folder = Path(out)
    folder.mkdir(parents=True, exist_ok=True)
    began = _began(source)
    results, rows = [], []
    done: dict[int, tuple] = {}
    try:
        for link in links:
            key = round(link.freq)
            if key not in done:
                base = folder / f"channel-{key / 1e3:.0f}k"
                cut = centre(source, base, link.freq, doppler)
                channel = Channel(cut["path"])
                done[key] = (channel, listen(channel, link.freq, doppler, cut["noise"]), cut)
            channel, signal, _ = done[key]
            results.append(_one(channel, signal, link, folder, began, rows))
    finally:
        for channel, _, cut in done.values():
            channel.close()
            if not keep:
                for path in sigmf_io.paths(cut["path"]):
                    path.unlink(missing_ok=True)
    rows.sort(key=lambda r: r["time"])
    if rows:
        with open(folder / "packets.jsonl", "w", encoding="utf-8", newline="\n") as f:
            f.writelines(json.dumps(row) + "\n" for row in rows)
        (folder / "packets.kss").write_bytes(b"".join(kiss(bytes.fromhex(r["hex"])) for r in rows))
    seconds = max((c.seconds for c, _, _ in done.values()), default=0.0)
    return {
        "event": "downlink",
        "recording": Path(source).name,
        "seconds": round(seconds, 1),
        "began": began.isoformat() if began else None,
        "packets": len(rows),
        "pictures": sum(len(r["pictures"]) for r in results),
        "downlinks": results,
        **({"channels": [Path(cut["path"]).name for _, _, cut in done.values()]} if keep else {}),
    }


def _began(source) -> dt.datetime | None:
    raw = sigmf_io.read_meta(source, max_bytes=iqscan.MAX_METADATA)["raw"]
    text = (raw.get("captures") or [{}])[0].get("core:datetime")
    try:
        when = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.UTC)


def _one(channel, signal: Signal, link: Downlink, folder: Path, began, rows: list) -> dict:
    def when(t: float) -> str | None:
        if began is None:
            return None
        return (began + dt.timedelta(seconds=t)).isoformat(timespec="milliseconds")

    pictures, packets, beacons = [], 0, []
    for mode in link.modes:
        if mode == "sstv":
            for p in _pictures(channel, signal.offset, link.pictures):
                stamp = (began + dt.timedelta(seconds=p.time)) if began else None
                name = f"{stamp:%H%M%S}" if stamp else f"{p.time:05.0f}s"
                path = folder / f"sstv-{link.freq / 1e3:.0f}k-{name}.png"
                path.write_bytes(sstv.png(p.pixels))
                pictures.append(
                    {
                        "file": path.name,
                        "mode": p.mode.name,
                        "time": round(p.time, 1),
                        "at": when(p.time),
                        "rows": p.rows,
                        "height": p.mode.height,
                        "header": p.header,
                    }
                )
        elif mode == "cw":
            beacons += [{**b, "at": when(b["time"])} for b in _beacons(channel, signal.offset)]
        else:
            for p in _packets(channel, signal.offset, link, mode):
                packets += 1
                rows.append(
                    {
                        "time": p["time"],
                        "at": when(p["time"]),
                        "freq": link.freq,
                        "mode": mode,
                        "src": p["src"],
                        "dst": p["dst"],
                        "path": p["path"],
                        "text": _printable(p["info"]),
                        "repaired": p["repaired"],
                        "hex": p["frame"].hex(),
                    }
                )
    return {
        "freq": link.freq,
        "modes": list(link.modes),
        "signal_s": signal.seconds,
        "peak_db": signal.db,
        "offset_hz": round(signal.offset),
        "first_s": signal.first,
        "last_s": signal.last,
        "levels": signal.levels,
        "levels_step": LOOK_S,
        "pictures": pictures,
        "packets": packets,
        "beacons": beacons,
    }


# -- command line ---------------------------------------------------------------


def read_plan(path) -> tuple[list[Downlink], Doppler]:
    with open(path, "rb") as f:
        text = f.read(MAX_PLAN + 1)
    if len(text) > MAX_PLAN:
        raise ValueError("The plan exceeds 256 KiB")
    try:
        doc = json.loads(text)
        links = [
            Downlink(
                float(d["freq"]),
                MODES if d.get("modes") is None else tuple(d["modes"]),
                float(d.get("baud") or 9600),
                float(d["deviation"]) if d.get("deviation") else None,
                tuple(d.get("pictures") or sstv.HEADERLESS),
            )
            for d in doc["downlinks"]
        ]
        table = doc.get("doppler")
        doppler = Doppler(float(table["step"]), table["share"]) if table else Doppler()
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"The plan is not complete: {exc!r}") from None
    return links, doppler


def main(args) -> None:
    try:
        if args.plan:
            links, doppler = read_plan(args.plan)
        elif args.freq:
            modes = tuple(m.strip() for m in args.mode.split(",")) if args.mode else MODES
            links, doppler = [Downlink(args.freq, modes, args.baud)], Doppler()
        else:
            raise SystemExit("sdrdsp downlink needs --freq or --plan")
        got = decode(args.recording, args.out, links, doppler, args.keep_channel)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"sdrdsp downlink: {exc}") from None
    if args.json:
        print(json.dumps(got))
        return
    for r in got["downlinks"]:
        print(f"{r['freq'] / 1e6:.4f} MHz ({', '.join(r['modes'])})")
        if r["peak_db"] is None:
            print("  no signal")
        else:
            print(
                f"  signal for {r['signal_s']:.0f} s, up to {r['peak_db']:.0f} dB, "
                f"{r['offset_hz']:+d} Hz from its frequency"
            )
        for p in r["pictures"]:
            print(f"  {p['file']}: {p['mode']}, {p['rows']} of {p['height']} lines")
        for b in r["beacons"]:
            print(f"  Morse at {b['time']:.0f} s, {b['wpm']} words a minute: {b['text']}")
        if r["packets"]:
            print(f"  {r['packets']} packets in {Path(args.out) / 'packets.jsonl'}")
