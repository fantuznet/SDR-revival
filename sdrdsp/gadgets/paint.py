"""Waterfall painter (Mayhem's Spectrum Painter): pictures you can see on a waterfall.

Each row of the picture becomes a short slice of time; each column a tone
inside `width` Hz, as loud as the pixel is bright. A waterfall that scrolls
down (new rows on top, as SDR++, OpenWebRX and GQRX do) shows the picture
upright, so the bottom row is sent first (--top-first for the other kind).

Text uses a built-in 5x7 font; a picture can be a PGM/PBM (no extra
package) or, when Pillow is installed, a PNG/JPEG. The tones get random
phases so the peak power stays low, and the result is complex baseband at
48 kS/s with the picture centred on 0 Hz.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .common import GadgetError

RATE = 48000

# Classic 5x7 font, five columns per glyph, bit 0 = top row.
FONT = {
    " ": (0, 0, 0, 0, 0),
    "!": (0, 0, 0x5F, 0, 0),
    "-": (8, 8, 8, 8, 8),
    ".": (0, 0x60, 0x60, 0, 0),
    "/": (0x20, 0x10, 8, 4, 2),
    ":": (0, 0x36, 0x36, 0, 0),
    "?": (2, 1, 0x51, 9, 6),
    "+": (8, 8, 0x3E, 8, 8),
    "=": (0x14, 0x14, 0x14, 0x14, 0x14),
    "<": (8, 0x14, 0x22, 0x41, 0),
    ">": (0, 0x41, 0x22, 0x14, 8),
    "*": (0x14, 8, 0x3E, 8, 0x14),
    "#": (0x14, 0x7F, 0x14, 0x7F, 0x14),
    "0": (0x3E, 0x51, 0x49, 0x45, 0x3E),
    "1": (0, 0x42, 0x7F, 0x40, 0),
    "2": (0x42, 0x61, 0x51, 0x49, 0x46),
    "3": (0x21, 0x41, 0x45, 0x4B, 0x31),
    "4": (0x18, 0x14, 0x12, 0x7F, 0x10),
    "5": (0x27, 0x45, 0x45, 0x45, 0x39),
    "6": (0x3C, 0x4A, 0x49, 0x49, 0x30),
    "7": (1, 0x71, 9, 5, 3),
    "8": (0x36, 0x49, 0x49, 0x49, 0x36),
    "9": (6, 0x49, 0x49, 0x29, 0x1E),
    "A": (0x7C, 0x12, 0x11, 0x12, 0x7C),
    "B": (0x7F, 0x49, 0x49, 0x49, 0x36),
    "C": (0x3E, 0x41, 0x41, 0x41, 0x22),
    "D": (0x7F, 0x41, 0x41, 0x22, 0x1C),
    "E": (0x7F, 0x49, 0x49, 0x49, 0x41),
    "F": (0x7F, 9, 9, 9, 1),
    "G": (0x3E, 0x41, 0x49, 0x49, 0x7A),
    "H": (0x7F, 8, 8, 8, 0x7F),
    "I": (0, 0x41, 0x7F, 0x41, 0),
    "J": (0x20, 0x40, 0x41, 0x3F, 1),
    "K": (0x7F, 8, 0x14, 0x22, 0x41),
    "L": (0x7F, 0x40, 0x40, 0x40, 0x40),
    "M": (0x7F, 2, 0x0C, 2, 0x7F),
    "N": (0x7F, 4, 8, 0x10, 0x7F),
    "O": (0x3E, 0x41, 0x41, 0x41, 0x3E),
    "P": (0x7F, 9, 9, 9, 6),
    "Q": (0x3E, 0x41, 0x51, 0x21, 0x5E),
    "R": (0x7F, 9, 0x19, 0x29, 0x46),
    "S": (0x46, 0x49, 0x49, 0x49, 0x31),
    "T": (1, 1, 0x7F, 1, 1),
    "U": (0x3F, 0x40, 0x40, 0x40, 0x3F),
    "V": (0x1F, 0x20, 0x40, 0x20, 0x1F),
    "W": (0x3F, 0x40, 0x38, 0x40, 0x3F),
    "X": (0x63, 0x14, 8, 0x14, 0x63),
    "Y": (7, 8, 0x70, 8, 7),
    "Z": (0x61, 0x51, 0x49, 0x45, 0x43),
    "~": (0x0C, 0x1E, 0x3C, 0x1E, 0x0C),  # a heart
}


def text_bitmap(text: str, scale: int = 1) -> np.ndarray:
    """Text -> 0/1 array (rows x columns), one blank column between glyphs."""
    cols = []
    for ch in text.upper():
        glyph = FONT.get(ch)
        if glyph is None:
            raise GadgetError(
                f"no glyph for {ch!r} (letters, digits and - . / : ? ! + = < > * # ~)"
            )
        cols += [*list(glyph), 0]
    if not cols:
        raise GadgetError("empty text")
    img = np.array([[(c >> r) & 1 for c in cols] for r in range(7)], dtype=np.float32)
    if scale > 1:
        img = np.kron(img, np.ones((scale, scale), np.float32))
    return img


def read_image(path: str, max_cols: int = 120) -> np.ndarray:
    """A picture as brightness 0..1 (rows x columns), at most max_cols wide."""
    p = Path(path)
    data = p.read_bytes()
    if data[:2] in (b"P5", b"P2", b"P4", b"P1"):
        img = _pnm(data)
    else:
        try:
            from PIL import Image  # type: ignore[import-not-found]
        except ImportError:
            raise GadgetError(
                f"{p.name}: use a PGM/PBM, or install python3-pil for PNG/JPEG"
            ) from None
        with Image.open(p) as im:
            img = np.asarray(im.convert("L"), dtype=np.float32) / 255.0
    if img.shape[1] > max_cols:
        step = int(np.ceil(img.shape[1] / max_cols))
        img = img[::step, ::step]
    return img


def _pnm(data: bytes) -> np.ndarray:
    magic = data[:2]
    tokens: list[bytes] = []
    pos = 2
    need = 2 if magic in (b"P4", b"P1") else 3
    while len(tokens) < need:
        while data[pos : pos + 1].isspace():
            pos += 1
        if data[pos : pos + 1] == b"#":
            pos = data.index(b"\n", pos) + 1
            continue
        start = pos
        while not data[pos : pos + 1].isspace():
            pos += 1
        tokens.append(data[start:pos])
    w, h = int(tokens[0]), int(tokens[1])
    maxv = int(tokens[2]) if need == 3 else 1
    body = data[pos + 1 :]
    if magic == b"P5":
        arr = np.frombuffer(body[: w * h], np.uint8).astype(np.float32) / maxv
    elif magic == b"P4":
        row = (w + 7) // 8
        bits = np.unpackbits(np.frombuffer(body[: row * h], np.uint8)).reshape(h, row * 8)[:, :w]
        return 1.0 - bits.astype(np.float32)  # PBM: 1 = black
    else:
        vals = np.array(body.split()[: w * h], dtype=np.float32)
        arr = vals / maxv if magic == b"P2" else 1.0 - vals
    return arr.reshape(h, w)


def render(
    img: np.ndarray,
    width: float = 8000.0,
    row_s: float = 0.08,
    rate: int = RATE,
    top_first: bool = False,
    seed: int = 5,
) -> np.ndarray:
    """Picture -> complex baseband: columns spread over +-width/2, rows in time."""
    h, w = img.shape
    if width >= rate * 0.9:
        raise GadgetError(f"width must stay under {rate * 0.9:g} Hz")
    freqs = (np.arange(w) - (w - 1) / 2) * (width / max(w - 1, 1))
    phases = np.random.default_rng(seed).uniform(0, 2 * np.pi, w)
    n = int(row_s * rate)
    t = np.arange(n) / rate
    tones = np.exp(1j * (2 * np.pi * np.outer(t, freqs) + phases))  # n x w
    rows = range(h) if top_first else range(h - 1, -1, -1)
    edge = np.ones(n)
    k = min(n // 8, int(0.004 * rate))
    if k:
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, k))
        edge[:k], edge[-k:] = ramp, ramp[::-1]
    out = []
    for r in rows:
        amp = img[r]
        # Keep each row's phase where the last one ended, so the tones stay clean.
        out.append((tones @ amp) * edge)
        phases = phases + 2 * np.pi * freqs * n / rate
        tones = np.exp(1j * (2 * np.pi * np.outer(t, freqs) + phases))
    x = np.concatenate(out)
    peak = np.max(np.abs(x)) or 1.0
    return (0.7 * x / peak).astype(np.complex64)


def check(
    iq: np.ndarray,
    img: np.ndarray,
    width: float,
    row_s: float,
    rate: int = RATE,
    top_first: bool = False,
) -> float:
    """Correlation between the picture and the waterfall of iq (1.0 = perfect)."""
    h, w = img.shape
    n = int(row_s * rate)
    freqs = (np.arange(w) - (w - 1) / 2) * (width / max(w - 1, 1))
    bins = np.round(freqs / (rate / n)).astype(int) % n
    seen = np.zeros_like(img)
    for i in range(h):
        seg = iq[i * n : (i + 1) * n]
        spec = np.abs(np.fft.fft(seg))
        r = i if top_first else h - 1 - i
        seen[r] = spec[bins]
    a, b = img.ravel() - img.mean(), seen.ravel() - seen.mean()
    den = np.sqrt((a * a).sum() * (b * b).sum()) or 1.0
    return float((a * b).sum() / den)
