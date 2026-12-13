"""Synthetic APRS: AX.25 UI frames as Bell 202 AFSK audio, no radio needed.

Used by the decoder benchmarks (multimon-ng, Dire Wolf) and by
`sdrdsp testsignal --aprs N`, an NBFM recording carrying N packets that a
replay must decode again: the end-to-end check of the capture workbench.
"""

import numpy as np


def _crc_x25(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def _ax25_address(call: str, last: bool) -> bytes:
    name, _, ssid = call.partition("-")
    body = bytes((ord(c) << 1) for c in name.ljust(6)[:6])
    return body + bytes([0x60 | (int(ssid or 0) << 1) | (1 if last else 0)])


def ax25_frame(src: str, dst: str, info: str) -> bytes:
    """An APRS UI frame with its FCS (no flags, no bit stuffing)."""
    body = _ax25_address(dst, False) + _ax25_address(src, True) + b"\x03\xf0" + info.encode()
    fcs = _crc_x25(body)
    return body + bytes([fcs & 0xFF, fcs >> 8])


def _hdlc_bits(frame: bytes, flags: int = 30) -> list[int]:
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    bits = flag * flags
    ones = 0
    for byte in frame:
        for i in range(8):
            bit = (byte >> i) & 1
            bits.append(bit)
            ones = ones + 1 if bit else 0
            if ones == 5:
                bits.append(0)
                ones = 0
    return bits + flag * 3


def afsk1200(frames: list[bytes], rate: int, gap_s: float = 0.2) -> np.ndarray:
    """Bell 202 audio (1200 Hz mark, 2200 Hz space, NRZI), int16 mono."""
    sps = rate / 1200.0
    tones = []
    level = 1
    for frame in frames:
        for bit in _hdlc_bits(frame):
            if bit == 0:
                level ^= 1
            tones.append(1200.0 if level else 2200.0)
        tones += [0.0] * int(gap_s * 1200)
    idx = (np.arange(int(len(tones) * sps)) / sps).astype(int)
    freq = np.asarray(tones)[np.minimum(idx, len(tones) - 1)]
    phase = 2 * np.pi * np.cumsum(freq) / rate
    audio = np.where(freq > 0, np.sin(phase), 0.0) * 0.5
    audio += np.random.default_rng(9).standard_normal(audio.size) * 0.01
    return (audio * 32767).astype("<i2")


def aprs_frames(count: int) -> list[bytes]:
    return [
        ax25_frame("N0CALL-9", "APRS", f">sdrbox perf test packet {i:04d}") for i in range(count)
    ]
