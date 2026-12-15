"""Synthetic AIS: class A position reports as GMSK IQ, no radio needed.

AIS sends HDLC frames (the same CRC and bit stuffing as AX.25, see afsk.py)
NRZI coded at 9600 Bd with GMSK (BT 0.4) on 161.975 MHz (channel A, 87B) and
162.025 MHz (channel B, 88B). `sdrdsp testsignal --ais N` writes a recording
centred on 162.000 MHz carrying N reports that AIS-catcher must decode again:
the end-to-end check of `decoder: ais-catcher` stations.
"""

import numpy as np

from .afsk import _crc_x25, _hdlc_bits

BAUD = 9600
CENTER = 162_000_000
CHANNEL_OFFSET = {"A": -25_000, "B": 25_000}
TEST_MMSI = 269_000_001  # 269 = Switzerland; made up


def _field(value: int, width: int) -> list[int]:
    value &= (1 << width) - 1
    return [(value >> (width - 1 - i)) & 1 for i in range(width)]


def position_report(
    mmsi: int, lat: float, lon: float, sog: float = 7.5, cog: float = 90.0
) -> bytes:
    """Message 1 (class A position report), 168 bits packed MSB first."""
    bits = (
        _field(1, 6)  # message type
        + _field(0, 2)  # repeat indicator
        + _field(mmsi, 30)
        + _field(0, 4)  # under way using engine
        + _field(-128, 8)  # no rate of turn
        + _field(round(sog * 10), 10)
        + _field(1, 1)  # position accuracy
        + _field(round(lon * 600000), 28)
        + _field(round(lat * 600000), 27)
        + _field(round(cog * 10), 12)
        + _field(round(cog), 9)  # true heading
        + _field(30, 6)  # UTC second
        + _field(0, 2)
        + _field(0, 3)
        + _field(0, 1)
        + _field(0, 19)  # radio status
    )
    return bytes(int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits), 8))


def frame(payload: bytes) -> bytes:
    """Payload and FCS. Bytes go out LSB first, as in AX.25."""
    fcs = _crc_x25(payload)
    return payload + bytes([fcs & 0xFF, fcs >> 8])


def _nrzi_levels(payload: bytes) -> np.ndarray:
    training = [0, 1] * 12
    bits = training + _hdlc_bits(frame(payload), flags=1) + [0] * 8
    level, out = 1, []
    for bit in bits:
        if bit == 0:  # NRZI: a 0 is a change
            level = -level
        out.append(level)
    return np.asarray(out, dtype=np.float32)


def gmsk(levels: np.ndarray, rate: float, bt: float = 0.4) -> np.ndarray:
    """Unit-amplitude GMSK (h = 0.5) baseband for +-1 symbols."""
    sps = rate / BAUD
    idx = (np.arange(int(len(levels) * sps)) / sps).astype(int)
    nrz = levels[np.minimum(idx, len(levels) - 1)]
    t = (np.arange(-2 * sps, 2 * sps + 1)) / sps  # 4 symbols of Gaussian
    sigma = np.sqrt(np.log(2)) / (2 * np.pi * bt)
    g = np.exp(-(t**2) / (2 * sigma**2))
    shaped = np.convolve(nrz, g / g.sum(), mode="same")
    phase = np.cumsum(shaped) * (np.pi / 2) / sps
    return np.exp(1j * phase).astype(np.complex64)


def ais_iq(
    count: int,
    rate: float = 1.2e6,
    gap_s: float = 0.1,
    snr_db: float = 25.0,
    mmsi: int = TEST_MMSI,
    seed: int = 7,
) -> np.ndarray:
    """count reports, alternating channels A and B, around 162.000 MHz."""
    rng = np.random.default_rng(seed)
    gap = np.zeros(int(gap_s * rate), dtype=np.complex64)
    parts = [gap]
    for i in range(count):
        burst = gmsk(_nrzi_levels(position_report(mmsi + i, 46.4 + i * 1e-3, 6.5)), rate)
        offset = CHANNEL_OFFSET["A" if i % 2 == 0 else "B"]
        n = np.arange(burst.size)
        parts += [burst * np.exp(2j * np.pi * offset * n / rate).astype(np.complex64), gap]
    iq = np.concatenate(parts) * 0.5
    noise = 0.5 * 10 ** (-snr_db / 20) / np.sqrt(2)
    iq += (rng.standard_normal(iq.size) + 1j * rng.standard_normal(iq.size)) * noise
    return iq.astype(np.complex64)


def write_recording(base, count: int, rate: float = 1.2e6, snr_db: float = 25.0):
    """A ci16_le SigMF recording centred on 162 MHz with count reports."""
    from . import sigmf_io

    iq = ais_iq(count, rate=rate, snr_db=snr_db)
    return sigmf_io.write_samples(
        base, iq, rate, CENTER, datatype="ci16_le", description=f"{count} synthetic AIS reports"
    )
