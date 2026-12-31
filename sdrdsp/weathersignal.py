"""Made-up signals of weather satellites, to try the decoding without a dish.

    sdrdsp weathersignal metop out/test --rate 10M --seconds 4 --snr 8
    sdrdsp weathersignal apt out/test.wav

The frames are what the satellites send: synchronisation mark, Reed-Solomon
check bytes, scrambling, convolutional code and pulse shape as in the CCSDS
recommendations 131.0-B and the pipelines of SatDump 1.2.2. Their content is
empty (idle frames), so a decoder counts frames and draws no picture. APT is
the exception: a grey test card with both synchronisation marks.

Nothing here transmits. The files are for a decoder.
"""

from __future__ import annotations

import json
import math
import wave
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import sigmf_io
from .units import parse_hz

ASM = bytes.fromhex("1acffc1d")
MAX_SECONDS = 60.0
MAX_BYTES = 2_500_000_000
CHUNK = 1 << 19  # output samples made at once
REACH = 10  # symbols of the pulse on each side
TABLE = 256  # points of the pulse in one symbol


@dataclass(frozen=True)
class Kind:
    about: str
    freq: float
    baud: float
    mode: str  # bpsk, qpsk, oqpsk, or pm: Manchester on a carrier that stays
    alpha: float = 0.5
    rate: str = "1/2"  # of the convolutional code; "" for none
    codewords: int = 4  # Reed-Solomon words side by side in a frame; 0: no check bytes
    sample_rate: float = 2.5e6


KINDS = {
    "metop": Kind("MetOp AHRPT", 1701.3e6, 7e6 / 3, "qpsk", rate="3/4", sample_rate=10e6),
    "aws": Kind(
        "Arctic Weather Satellite", 1707e6, 1.785e6, "qpsk", 0.45, codewords=5, sample_rate=10e6
    ),
    "lrit": Kind("Elektro-L LRIT", 1691e6, 294e3, "bpsk"),
    "hrit": Kind("Elektro-L HRIT", 1691e6, 1.15e6, "oqpsk"),
    "hrpt": Kind("Meteor-M HRPT", 1700e6, 665.4e3, "pm", rate="", sample_rate=10e6),
}


# -- the frames ----------------------------------------------------------------------


@lru_cache(maxsize=1)
def _tables() -> tuple[np.ndarray, ...]:
    """Powers and logarithms of the field, and the two ways between its bases."""
    exp, log, x = np.zeros(512, np.int64), np.zeros(256, np.int64), 1
    for i in range(255):
        exp[i] = exp[i + 255] = x
        log[x] = i
        x = x << 1 ^ (0x187 if x & 0x80 else 0)
    rows = (0x8D, 0xEF, 0xEC, 0x86, 0xFA, 0x99, 0xAF, 0x7B)
    dual, plain = np.zeros(256, np.uint8), np.zeros(256, np.uint8)
    for i in range(256):
        value = 0
        for bit in range(8):
            if i >> bit & 1:
                value ^= rows[7 - bit]
        dual[i], plain[value] = value, i
    return exp, log, dual, plain


@lru_cache(maxsize=1)
def _generator() -> np.ndarray:
    """Logarithms of the check polynomial, highest power first, without its leading 1."""
    exp, log, *_ = _tables()
    poly = [1]
    for i in range(32):
        root = int(exp[11 * (112 + i) % 255])
        times = [int(exp[log[c] + log[root]]) if c else 0 for c in poly]
        poly = [a ^ b for a, b in zip([*poly, 0], [0, *times], strict=True)]
    return np.array([log[c] for c in poly[1:]])


def check_bytes(data: bytes) -> bytes:
    """The 32 Reed-Solomon bytes of 223 (CCSDS, dual basis)."""
    exp, log, dual, plain = _tables()
    gen, rest = _generator(), np.zeros(32, np.int64)
    for byte in plain[np.frombuffer(data, np.uint8)]:
        lead = int(byte) ^ int(rest[0])
        rest = np.append(rest[1:], 0)
        if lead:
            rest ^= exp[gen + log[lead]]
    return dual[rest].tobytes()


@lru_cache(maxsize=1)
def scramble() -> np.ndarray:
    """The 255 bytes that every frame is mixed with."""
    state, bits = [1] * 8, []
    for _ in range(255 * 8):
        bits.append(state[0])
        state = [*state[1:], state[0] ^ state[3] ^ state[5] ^ state[7]]
    return np.packbits(np.array(bits, np.uint8))


def frame(number: int, codewords: int) -> bytes:
    """One frame of the idle channel, with its synchronisation mark."""
    size = 1020 if not codewords else 223 * codewords
    header = bytes((0x40, 0x3F)) + (number % (1 << 24)).to_bytes(3, "big") + bytes(1)
    body = np.frombuffer((header + bytes([0x55]) * size)[:size], np.uint8)
    if codewords:
        parts = body.reshape(-1, codewords)
        checks = [check_bytes(parts[:, i].tobytes()) for i in range(codewords)]
        extra = np.stack([np.frombuffer(c, np.uint8) for c in checks], axis=1).ravel()
        body = np.concatenate([body, extra])
    return ASM + (body ^ np.resize(scramble(), len(body))).tobytes()


def encode(bits: np.ndarray, rate: str) -> np.ndarray:
    """The convolutional code of length 7. Unlike the CCSDS recommendation, these
    satellites do not invert the second output."""
    padded = np.concatenate([np.zeros(6, np.uint8), bits])
    n = len(bits)
    # taps: how many bits back; 171 and 133 octal
    first = sum(padded[6 - k : 6 - k + n] for k in (0, 1, 2, 3, 6)) & 1
    second = sum(padded[6 - k : 6 - k + n] for k in (0, 2, 3, 5, 6)) & 1
    if rate == "1/2":
        return np.stack([first, second], axis=1).ravel()
    n -= n % 3
    a, b = first[:n].reshape(-1, 3), second[:n].reshape(-1, 3)
    return np.stack([a[:, 0], b[:, 0], a[:, 2], b[:, 1]], axis=1).ravel()  # MetOp's order


def symbols(kind: Kind, count: int) -> np.ndarray:
    """`count` symbols as complex numbers of size 1 (real ones for BPSK and PM)."""
    per = {"3/4": 4 / 3, "1/2": 2.0, "": 1.0}[kind.rate]
    need = count * (2 if "qpsk" in kind.mode else 1) / per
    size = 8 * len(frame(0, kind.codewords))
    frames = b"".join(frame(i, kind.codewords) for i in range(math.ceil(need / size) + 1))
    bits = np.unpackbits(np.frombuffer(frames, np.uint8))
    if kind.rate:
        bits = encode(bits, kind.rate)
    level = 1.0 - 2.0 * bits.astype(np.float32)
    if "qpsk" in kind.mode:
        level = level[: len(level) // 2 * 2]
        return (level[::2] + 1j * level[1::2])[:count] / math.sqrt(2)
    return level[:count]


# -- the wave --------------------------------------------------------------------------


def _pulse(alpha: float) -> np.ndarray:
    """Root raised cosine, TABLE points a symbol, energy 1 a symbol."""
    t = np.arange(-REACH * TABLE, REACH * TABLE + 1) / TABLE + 1e-9
    top = np.sin(np.pi * t * (1 - alpha)) + 4 * alpha * t * np.cos(np.pi * t * (1 + alpha))
    under = np.pi * t * (1 - (4 * alpha * t) ** 2)
    p = np.divide(top, under, out=np.zeros_like(t), where=np.abs(under) > 1e-7)
    return (p / math.sqrt(np.sum(p**2) / TABLE)).astype(np.float32)


def _shaped(values: np.ndarray, pulse: np.ndarray, at: np.ndarray) -> np.ndarray:
    """The pulses of all `values` (one each at 0, 1, 2 ...) added up at the times `at`."""
    base = np.floor(at).astype(np.int64)
    out = np.zeros(len(at), values.dtype)
    fine = np.rint((at - base) * TABLE).astype(np.int64)
    for k in range(1 - REACH, REACH + 1):
        out += values[base + k + REACH] * pulse[fine - k * TABLE + REACH * TABLE]
    return out


def wave_of(kind: Kind, rate: float, seconds: float, snr: float, offset: float, slope: float, seed):
    """The samples in pieces, complex, noise and all. `snr` is the signal's energy a
    symbol over the noise density, in dB; `offset` and `slope` (Hz, Hz/s) are the
    Doppler shift."""
    rng = np.random.default_rng(seed)
    total = round(rate * seconds)
    count = math.ceil(kind.baud * seconds) + 2 * REACH + 4
    data = symbols(kind, count)
    pulse = _pulse(kind.alpha)
    # Noise power 1 a sample: energy a symbol = amplitude^2 * rate / baud.
    size = math.sqrt(10 ** (snr / 10) * kind.baud / rate)
    for first in range(0, total, CHUNK):
        n = np.arange(first, min(total, first + CHUNK))
        at = n * (kind.baud / rate)
        if kind.mode == "pm":  # a bit is up then down, or down then up; 67 degrees each way
            half = np.where(at % 1 < 0.5, 1.0, -1.0)
            y = np.exp(1j * math.radians(67) * data[at.astype(np.int64)] * half)
        elif kind.mode == "oqpsk":
            y = _shaped(data.real, pulse, at) + 1j * _shaped(data.imag, pulse, at + 0.5)
        else:
            y = _shaped(data, pulse, at)
        t = n / rate
        turn = np.exp(2j * np.pi * (offset * t + slope * t * t / 2))
        noise = rng.standard_normal((len(n), 2)) @ np.array([1, 1j]) / math.sqrt(2)
        yield size * y * turn + noise


def write(kind_name: str, out, rate=None, seconds=4.0, snr=10.0, offset=0.0, slope=0.0, seed=1):
    """A SigMF recording of the signal. Returns its .sigmf-meta."""
    kind = KINDS[kind_name]
    rate = float(rate or kind.sample_rate)
    if not 0 < seconds <= MAX_SECONDS:
        raise ValueError(f"seconds must be up to {MAX_SECONDS:g}")
    wide = 2 * kind.baud if kind.mode == "pm" else kind.baud
    if not wide <= rate <= 40e6:
        raise ValueError(f"the sample rate must be {wide / 1e6:g} to 40 MS/s")
    if 4 * rate * seconds > MAX_BYTES:
        raise ValueError(f"that would be more than {MAX_BYTES / 1e9:g} GB: fewer seconds")
    data, meta = sigmf_io.paths(out)
    data.parent.mkdir(parents=True, exist_ok=True)
    with open(data, "xb") as f:
        for y in wave_of(kind, rate, seconds, snr, offset, slope, seed):
            v = np.rint(y.astype(np.complex64).view(np.float32) * 2000)
            np.clip(v, -32767, 32767).astype("<i2").tofile(f)
    doc = {
        "global": {
            "core:datatype": "ci16_le",
            "core:sample_rate": rate,
            "core:version": "1.0.0",
            "core:recorder": "sdrdsp weathersignal",
            "core:description": f"made-up signal: {kind.about}, idle frames, {snr:g} dB",
        },
        "captures": [
            {
                "core:sample_start": 0,
                "core:frequency": kind.freq,
                "core:datetime": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        ],
        "annotations": [],
    }
    meta.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return meta


# -- APT -------------------------------------------------------------------------------

WORDS = 2080  # of a line, two lines a second
AUDIO_RATE = 20_800


def test_card(lines: int) -> np.ndarray:
    """Both halves of a line, 0 to 255: marks, space, picture and telemetry."""
    card = np.zeros((lines, WORDS), np.uint8)
    for start, tone, pulses in ((0, 4, 7), (1040, 5, 7)):  # 1040 Hz, then 832 Hz
        mark = np.zeros(39, np.uint8)
        for i in range(pulses):
            up = 4 + i * tone
            mark[up : up + (tone + 1) // 2] = 255
        card[:, start : start + 39] = mark
        card[:, start + 39 : start + 86] = 0 if start == 0 else 255
        ramp = np.linspace(20, 235, 909).astype(np.uint8)
        card[:, start + 86 : start + 995] = ramp if start == 0 else ramp[::-1]
        steps = np.resize(np.array([31, 63, 95, 127, 159, 191, 223, 255, 0]), lines // 8 + 1)
        card[:, start + 995 : start + 1040] = np.repeat(steps, 8)[:lines, None]
    boxes = (np.arange(lines)[:, None] // 40 + np.arange(909)[None, :] // 101) % 2 == 0
    card[:, 86:995][boxes] //= 2
    return card


def write_apt(out, seconds=60.0, snr=30.0, seed=1) -> Path:
    """The sound of an APT pass, as programs for NOAA satellites wrote it."""
    if not 0 < seconds <= 20 * 60:
        raise ValueError("seconds must be up to 1200")
    path = Path(out)
    if path.suffix.lower() != ".wav":
        path = path.with_name(path.name + ".wav")
    card = test_card(max(1, round(2 * seconds))).ravel().astype(np.float32) / 255
    t = np.arange(round(len(card) / 4160 * AUDIO_RATE)) / AUDIO_RATE
    level = np.interp(t * 4160, np.arange(len(card)) + 0.5, card)
    y = (0.1 + 0.85 * level) * np.sin(2 * np.pi * 2400 * t)
    y += np.random.default_rng(seed).normal(0, 0.6 * 10 ** (-snr / 20), len(y))
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "xb") as f, wave.open(f, "wb") as w:
        w.setparams((1, 2, AUDIO_RATE, 0, "NONE", ""))
        w.writeframes((np.clip(y, -1, 1) * 30000).astype("<i2").tobytes())
    return path


def add_arguments(p) -> None:
    p.add_argument("kind", choices=[*KINDS, "apt"], help="which satellite's signal")
    p.add_argument("out", help="the recording to write (apt: a .wav file)")
    p.add_argument("--rate", type=parse_hz, help="sample rate (default: what a radio would use)")
    p.add_argument("--seconds", type=float, help="length (default 4, apt 60)")
    p.add_argument("--snr", type=float, help="dB: energy a symbol over the noise (default 10)")
    p.add_argument("--offset", type=parse_hz, default=0.0, help="Hz beside the middle")
    p.add_argument("--slope", type=float, default=0.0, help="Hz a second, as the Doppler shift")


def main(args) -> None:
    try:
        if args.kind == "apt":
            path = write_apt(args.out, args.seconds or 60.0, 30.0 if args.snr is None else args.snr)
        else:
            path = write(
                args.kind, args.out, args.rate, args.seconds or 4.0,
                10.0 if args.snr is None else args.snr, args.offset, args.slope,
            )  # fmt: skip
    except (OSError, ValueError) as exc:
        raise SystemExit(f"error: {exc}") from None
    print(path)
