"""A short made-up downlink, kept in memory. No transmitter or real traffic."""

import numpy as np

from .receiver import SYMBOL_RATE, _matched_filter, analyse


def _levels(word: int, symbols: int) -> list[int]:
    mapping = (1, 3, -1, -3)
    return [mapping[(word >> (2 * i)) & 3] for i in reversed(range(symbols))]


def fixture() -> tuple[np.ndarray, int]:
    """Alternate slots with idle data sync and a periodic voice sync marker."""
    rng = np.random.default_rng(443)
    symbols = rng.choice([-3, -1, 1, 3], size=(24, 144))
    # 12 symbols of announcement, 54 payload symbols, 24 sync symbols.
    # Only these sync and adjacent slot types carry structured test data.
    slot_type = _levels(0x79D1E, 10)  # colour 7, idle, shortened Golay parity
    symbols[::2, 61:95] = slot_type[:5] + _levels(0xDFF57D75DF5D, 24) + slot_type[5:]
    symbols[1::12, 66:90] = _levels(0x755FD7DF75F7, 24)
    sps = 10
    rate = SYMBOL_RATE * sps
    impulses = np.zeros(symbols.size * sps)
    impulses[::sps] = symbols.ravel()
    hz = np.convolve(impulses, _matched_filter(rate), mode="same") * (648 * sps)
    iq = np.exp((2j * np.pi / rate) * np.cumsum(hz + 600))
    return iq + 0.04 * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size)), rate


def demo() -> dict:
    iq, rate = fixture()
    return analyse(iq, rate, 438_500_000, "synthetic")
