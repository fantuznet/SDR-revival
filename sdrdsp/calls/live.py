"""Record the clear calls and texts of some DMR and TETRA channels with one radio.

The network monitor looks at a band in blocks and leaves out what it has no time for.
Speech cannot be read that way, so this job stays on one slice without a gap, cuts up to
MAX_CHANNELS channels out of it, and follows each from burst to burst. A TETRA
carrier is four times as fast as a DMR channel and counts as two.

Every channel must be one the station may listen to (permit.py), when the job starts
and again for every call that it keeps: when test mode ends, so does the recording.
"""

from __future__ import annotations

import contextlib
import json
import queue
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

import numpy as np

from .. import fastfft
from ..units import fmt_hz, parse_hz
from . import dmr, permit, sound, store, tetra
from .dmr import RATE

READERS = {"dmr": dmr.Channel, "tetra": tetra.Channel}
WEIGHT = {"dmr": 1, "tetra": 2}
MAX_CHANNELS = 16
FFT_S = 0.5  # bins of 2 Hz, so that a channel comes out at 48 kS/s from any whole rate
HOP_S = 0.4
STATUS_S = 60.0
TIDY_S = 600.0
WAITING = 8  # pieces between the radio and the decoders: 3 s


class CallsError(ValueError):
    pass


class Wanted(NamedTuple):
    """A channel to follow."""

    hz: float
    system: str = "dmr"

    @classmethod
    def parse(cls, text: str) -> Wanted:
        """438.5125M for DMR, tetra:420.1125M for TETRA."""
        system, colon, hz = str(text).strip().rpartition(":")
        system = system.strip().lower() if colon else "dmr"
        if system not in READERS:
            raise CallsError(f"{system[:20]}: only dmr and tetra can be recorded")
        return cls(parse_hz(hz), system)


def _mask(reader, m: int, scale: float) -> np.ndarray:
    """What one channel keeps of the band around it, for bins of 2 Hz."""
    f = np.abs(np.fft.fftfreq(m, 1 / RATE))
    fall = np.clip((reader.STOP_HZ - f) / (reader.STOP_HZ - reader.KEEP_HZ), 0, 1)
    return (np.sin(np.pi / 2 * fall) ** 2 * scale).astype(np.float32)


class Channelizer:
    """Cut channels out of a wide stream by overlap-save, HOP_S at a time."""

    def __init__(self, rate: float, channels: Iterable[Wanted], centre_hz: float = 0.0):
        channels = list(channels)
        self.rate = float(rate)
        self.n = round(rate * FFT_S)
        self.hop = round(rate * HOP_S)
        if self.n != rate * FFT_S or self.hop != rate * HOP_S or self.n % 10:
            raise CallsError(f"cannot cut channels out of {rate:g} S/s: use a multiple of 20 S/s")
        self.m, self.out_hop = int(RATE * FFT_S), int(RATE * HOP_S)
        if rate < RATE:
            raise CallsError(f"the rate must be at least {RATE} S/s")
        self.edge = (self.n - self.hop) // 2
        self.shifts = [round((c.hz - centre_hz) * FFT_S) for c in channels]
        for c in channels:
            if abs(c.hz - centre_hz) + READERS[c.system].HALF_HZ > rate / 2:
                raise CallsError("a channel lies outside what the radio hears at once")
        masks = {
            s: _mask(READERS[s], self.m, self.m / self.n) for s in {c.system for c in channels}
        }
        self.masks = [masks[c.system] for c in channels]
        bins = np.fft.ifftshift(np.arange(self.m) - self.m // 2)
        self.picks = [(bins + k) % self.n for k in self.shifts]
        self.reset()

    def reset(self) -> None:
        self.tail = np.zeros(self.n - self.hop, np.complex64)
        self.at = self.hop - self.n  # the first block begins with silence

    def push(self, x: np.ndarray) -> list[np.ndarray]:
        """`hop` new samples in, 0.4 s of every channel out."""
        block = np.concatenate([self.tail, x]).astype(np.complex64, copy=False)
        self.tail = block[self.hop :].copy()
        whole = fastfft.fft(block[None])[0]
        first = self.m * self.edge // self.n
        out = []
        for k, pick, mask in zip(self.shifts, self.picks, self.masks, strict=True):
            y = fastfft.ifft((whole[pick] * mask)[None])[0][first : first + self.out_hop]
            # Shifting by whole bins starts anew with every block: turn it on.
            turn = np.exp(-2j * np.pi * (k * self.at % self.n) / self.n)
            out.append(y * np.complex64(turn))
        self.at += self.hop
        return out


class Pieces:
    """What the radio hears, HOP_S at a time, read in a thread so that nothing is missed."""

    def __init__(self, radio, hop: int, seconds: float | None = None):
        self.radio, self.hop = radio, hop
        self.left = None if seconds is None else max(1, round(seconds / HOP_S))
        self.ready: queue.Queue = queue.Queue(maxsize=WAITING)
        self.stopping = getattr(radio, "stopping", None) or threading.Event()
        self.left_out = 0
        self.thread = threading.Thread(target=self._run, name="calls capture", daemon=True)

    def _lost(self) -> int:
        loss = getattr(self.radio, "loss", None)
        return int(loss.counts().get("overflows", 0)) if loss is not None else 0

    def _read(self) -> None:
        lost, broken = self._lost(), False
        while not self.stopping.is_set() and self.left != 0:
            x, now = self.radio.read(self.hop), time.time()
            if (count := self._lost()) != lost:
                lost, broken = count, True
            try:
                self.ready.put_nowait((x, now, broken))
                broken = False
            except queue.Full:  # the computer is too slow: say so, and go on
                self.left_out, broken = self.left_out + 1, True
            if self.left:
                self.left -= 1

    def _run(self) -> None:
        end: object = None
        try:
            self._read()
        except Exception as exc:  # the main thread reports it and ends the job
            end = exc
        while not self.stopping.is_set():
            with contextlib.suppress(queue.Full):
                self.ready.put(end, timeout=0.2)
                break

    def __iter__(self) -> Iterator[tuple[np.ndarray, float, bool]]:
        self.thread.start()
        try:
            while isinstance(item := self.ready.get(), tuple):
                yield item
            if item is not None:
                raise item
        finally:
            self.stopping.set()
            self.thread.join(timeout=6)
            self.radio.close()


def pieces_of(x: np.ndarray, hop: int, began: float) -> Iterator[tuple[np.ndarray, float, bool]]:
    """A recording in the same pieces, the last one filled up with silence."""
    for i in range(0, len(x), hop):
        part = x[i : i + hop]
        if len(part) < hop:
            part = np.concatenate([part, np.zeros(hop - len(part), part.dtype)])
        yield part, began + (i + hop) / hop * HOP_S, False


class SoundMaker:
    """Makes the sound of finished calls in a thread, so that the radio never waits for it."""

    WAITING = 64  # calls. More than that stay without sound until somebody asks for it

    def __init__(self, folder: Path, emit: Callable[[dict], None]):
        self.folder, self.emit = folder, emit
        self.todo: queue.Queue = queue.Queue(maxsize=self.WAITING)
        self.thread = threading.Thread(target=self._run, name="calls sound", daemon=True)
        self.thread.start()

    def add(self, line: dict) -> None:
        try:
            self.todo.put_nowait(line)
        except queue.Full:
            self.emit(line)

    def _run(self) -> None:
        while (line := self.todo.get()) is not None:
            try:
                made = sound.make(self.folder, line["id"])
                line |= {"frames": made["frames"], "bad_frames": made["bad_frames"]}
            except Exception as exc:  # the call is on the disk, only its sound is missing
                line["sound_error"] = str(exc)[:200]
            self.emit(line)

    def close(self, timeout: float = 30.0) -> None:
        with contextlib.suppress(queue.Full):
            self.todo.put(None, timeout=1)
        self.thread.join(timeout)


def channels_of(asked: Iterable[Wanted]) -> list[Wanted]:
    """A list of channels that one job can follow."""
    channels = list(asked)
    if not 1 <= sum(WEIGHT[c.system] for c in channels) <= MAX_CHANNELS:
        raise CallsError(
            f"name 1 to {MAX_CHANNELS} channels, of which a TETRA carrier counts as two"
        )
    if len({round(c.hz) for c in channels}) != len(channels):
        raise CallsError("a channel is named twice")
    return channels


def readers_of(channels: list[Wanted]) -> list:
    """What follows each. The TETRA carriers tell each other which slots the calls get."""
    assigned = tetra.Assigned()
    return [
        tetra.Channel(c.hz, assigned) if c.system == "tetra" else READERS[c.system]()
        for c in channels
    ]


class Recorder:
    """Channels of one slice, and what happens to their calls."""

    def __init__(
        self,
        folder: Path,
        rate: float,
        centre_hz: float,
        channels: Iterable[Wanted],
        emit: Callable[[dict], None],
        with_sound: bool = True,
        clock: Callable[[], float] = time.time,
    ):
        channels = channels_of(channels)
        self.folder, self.emit, self.clock = Path(folder), emit, clock
        self.names = [c.hz for c in channels]
        self.systems = [c.system for c in channels]
        for hz in self.names:
            permit.grant(hz, clock())  # raises where it is not allowed
        self.cutter = Channelizer(rate, channels, centre_hz)
        self.channels = readers_of(channels)
        self.sounds = None
        if with_sound and any(sound.installed(system) for system in self.systems):
            self.sounds = SoundMaker(self.folder, emit)
        self.totals = {"kept": 0, "not_allowed": 0}
        self.told = self.tidied = -1e18

    def _keep(self, hz: float, call, now: float, stream_now: float) -> None:
        began = now - (stream_now - call.start)
        try:
            grant = permit.grant(hz, self.clock())
        except permit.NotAllowed:
            self.totals["not_allowed"] += 1
            return
        about = store.keep(self.folder, call, hz, began, grant)
        self.totals["kept"] += 1
        # A text stays in the folder: the box's message log keeps this line for longer, and
        # shows it to everybody who sees the dashboard.
        line = {k: about[k] for k in about.keys() - {"allowed", "until", "version", "text"}}
        line = {"event": "call", **line, "allowed": grant.kind}
        if self.sounds and about["kind"] == "speech" and sound.installed(call.system):
            self.sounds.add(line)
        else:
            self.emit(line)

    def _status(self, now: float, left_out: int) -> None:
        stats = [c.stats() for c in self.channels]
        self.emit(
            {
                "event": "calls",
                "t": round(now, 1),
                "channels": [
                    {
                        "system": system,
                        "frequency_hz": round(hz),
                        "colour_code": c.colour,
                        "speech_s": round(c.bursts["speech"] * store.PIECE_S, 1),
                        "encrypted": s["encrypted"],
                        "unconfirmed": s["unconfirmed"],
                        "closed_data": s["closed_data"],
                    }
                    for system, hz, c, s in zip(
                        self.systems, self.names, self.channels, stats, strict=True
                    )
                ],
                **self.totals,
                "left_out": left_out,
            }
        )

    def _open(self) -> bool:
        """Whether any channel may still be listened to."""
        for hz in self.names:
            with contextlib.suppress(permit.NotAllowed):
                permit.grant(hz, self.clock())
                return True
        return False

    def run(self, pieces: Iterable, left_out: Callable[[], int] = lambda: 0) -> dict:
        now = self.clock()
        for x, now, broken in pieces:
            if broken:
                self.cutter.reset()
                for hz, channel in zip(self.names, self.channels, strict=True):
                    at = channel.now
                    for call in channel.gap():
                        self._keep(hz, call, now - HOP_S, at)
            cut = self.cutter.push(x)
            for hz, channel, iq in zip(self.names, self.channels, cut, strict=True):
                for call in channel.push(iq):
                    self._keep(hz, call, now, channel.now)
            if now - self.tidied > TIDY_S or now < self.tidied:
                store.tidy(self.folder, self.clock())
                self.tidied = now
            if now - self.told > STATUS_S or now < self.told:
                if not self._open():
                    why = "listening is no longer allowed on any of the channels"
                    self.emit({"event": "calls", "state": "ended", "why": why})
                    break
                self._status(now, left_out())
                self.told = now
        for hz, channel in zip(self.names, self.channels, strict=True):
            at = channel.now
            for call in channel.end():
                self._keep(hz, call, now, at)
        if self.sounds:
            self.sounds.close()
        self._status(now, left_out())
        return dict(self.totals)


def middle(channels: list[float], rate: float) -> float:
    """Where to tune: between the channels, and never on one (many radios have a spike there)."""
    low, high = min(channels), max(channels)
    if high - low > 0.8 * rate:
        raise CallsError(
            f"{fmt_hz(low)} to {fmt_hz(high)} is more than the radio hears at once "
            f"({fmt_hz(0.8 * rate)})"
        )
    centre = (low + high) / 2
    for step in range(0, int(0.1 * rate), 6_250):
        for at in (centre + step, centre - step):
            if all(abs(at - c) >= 25_000 for c in channels):
                return at
    return centre + min(100_000, 0.1 * rate)


def print_line(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False, allow_nan=False), flush=True)
