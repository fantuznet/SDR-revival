"""Amateur bands this box may transmit on, and the check every TX path runs.

The list is deliberately short: bands the HackRF and the bladeRF can reach
cleanly, with band edges common to IARU Region 1 and the Swiss allocation for
the HB9 (CEPT) licence. Check the current BAKOM/OFCOM tables before relying
on it: https://www.bakom.admin.ch/en/amateur-radio

To add a band (6 m, 13 cm, ...) after checking it, put it in
config/tx-bands.toml; that file replaces this list when present.
"""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .units import fmt_hz, parse_hz


@dataclass(frozen=True)
class Band:
    name: str
    low: float
    high: float


DEFAULT_TX_BANDS = (
    Band("2 m", 144.0e6, 146.0e6),
    Band("70 cm", 430.0e6, 440.0e6),
    Band("23 cm", 1240.0e6, 1300.0e6),
)

REPO_BANDS_FILE = Path(__file__).resolve().parent.parent / "config" / "tx-bands.toml"
# The box's own list (the sdrdsp package's wrapper and sdrbox's TX page read it too).
SYSTEM_BANDS_FILE = Path("/etc/sdrdsp/tx-bands.toml")


def bands_file():
    """$SDRDSP_TX_BANDS, else /etc/sdrdsp/tx-bands.toml, else config/tx-bands.toml."""
    env = os.environ.get("SDRDSP_TX_BANDS")
    if env:
        return Path(env)
    return SYSTEM_BANDS_FILE if SYSTEM_BANDS_FILE.is_file() else REPO_BANDS_FILE


class TxNotAllowed(Exception):
    pass


def load_tx_bands(path=None):
    """Bands from bands_file() (or `path`), else the defaults."""
    path = Path(path or bands_file())
    if not path.is_file():
        return DEFAULT_TX_BANDS
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    bands = tuple(
        Band(b["name"], parse_hz(b["low"]), parse_hz(b["high"])) for b in data.get("band", [])
    )
    return bands or DEFAULT_TX_BANDS


def band_for(low: float, high: float, bands=None):
    """The band that holds the whole range low..high, or None."""
    for band in bands or load_tx_bands():
        if band.low <= low and high <= band.high:
            return band
    return None


def check_tx(center: float, lo: float, occupied_bw: float, bands=None) -> Band:
    """Refuse unless the signal and the LO (which leaks) both sit inside one band.

    center       frequency of the wanted signal
    lo           frequency the radio is tuned to (LO leakage shows up here)
    occupied_bw  width of the wanted signal
    """
    bands = bands or load_tx_bands()
    half = occupied_bw / 2
    low, high = min(center - half, lo), max(center + half, lo)
    band = band_for(low, high, bands)
    if band is None:
        allowed = ", ".join(f"{b.name} {fmt_hz(b.low)}-{fmt_hz(b.high)}" for b in bands)
        raise TxNotAllowed(
            f"{fmt_hz(low)} to {fmt_hz(high)} is not inside one allowed band ({allowed})"
        )
    return band
