"""Amateur bands this box may transmit on, and the check every TX path runs.

The list is deliberately short: bands the HackRF and the bladeRF can reach
cleanly, with band edges common to IARU Region 1 and the Swiss allocation for
the HB9 (CEPT) licence. Check the current BAKOM/OFCOM tables before relying
on it: https://www.bakom.admin.ch/en/amateur-radio

To add a band (6 m, 13 cm, ...) after checking it, put it in
config/tx-bands.toml; that file replaces this list when present.
"""

import math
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


MAX_BAND_BYTES = 64 * 1024
MAX_BANDS = 128
MAX_NAME_CHARS = 80


class TxNotAllowed(ValueError):
    pass


def _present(path):
    # A dangling symlink or an inaccessible path must not restore the defaults.
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise TxNotAllowed(f"cannot check TX bands in {path}: {exc}") from None
    return True


def bands_file():
    """$SDRDSP_TX_BANDS, else /etc/sdrdsp/tx-bands.toml, else config/tx-bands.toml."""
    env = os.environ.get("SDRDSP_TX_BANDS")
    if env:
        return Path(env)
    return SYSTEM_BANDS_FILE if _present(SYSTEM_BANDS_FILE) else REPO_BANDS_FILE


def load_tx_bands(path=None):
    """Use built-ins only when no file has been selected or installed."""
    if path is None:
        path = bands_file()
        if not os.environ.get("SDRDSP_TX_BANDS") and path == REPO_BANDS_FILE and not _present(path):
            return DEFAULT_TX_BANDS
    path = Path(path)
    try:
        if not path.is_file():
            raise ValueError("expected a readable regular file")
        with path.open("rb") as fh:
            raw = fh.read(MAX_BAND_BYTES + 1)
        if len(raw) > MAX_BAND_BYTES:
            raise ValueError(f"file exceeds {MAX_BAND_BYTES} bytes")
        entries = tomllib.loads(raw.decode("utf-8")).get("band")
        if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_BANDS:
            raise ValueError(f"expected 1 to {MAX_BANDS} [[band]] entries")
        bands = []
        for index, entry in enumerate(entries, 1):
            if not isinstance(entry, dict) or not {"name", "low", "high"} <= entry.keys():
                raise ValueError(f"band {index} requires name, low and high")
            name = entry["name"]
            if (
                not isinstance(name, str)
                or not name.strip()
                or len(name) > MAX_NAME_CHARS
                or not name.isprintable()
            ):
                raise ValueError(
                    f"band {index} requires a printable name of 1 to {MAX_NAME_CHARS} characters"
                )
            low, high = parse_hz(entry["low"]), parse_hz(entry["high"])
            if not 0 < low < high:
                raise ValueError(f"band {index} requires 0 < low < high")
            bands.append(Band(name.strip(), low, high))
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        raise TxNotAllowed(f"invalid TX bands in {path}: {str(exc)[:200]}") from None
    return tuple(bands)


def band_for(low: float, high: float, bands=None):
    """The band that holds the whole range low..high, or None."""
    if not (0 < low <= high and math.isfinite(high)):
        return None
    for band in load_tx_bands() if bands is None else bands:
        if band.low <= low and high <= band.high:
            return band
    return None


def occupied_span(center, lo, occupied_bw):
    """Outer edges of the occupied channel and LO leakage, in Hz."""
    if not all(math.isfinite(n) and n > 0 for n in (center, lo, occupied_bw)):
        raise TxNotAllowed("frequency, LO and occupied bandwidth must be positive and finite")
    half = occupied_bw / 2
    return min(center - half, lo), max(center + half, lo)


def check_tx(center: float, lo: float, occupied_bw: float, bands=None) -> Band:
    """Refuse unless the signal and the LO (which leaks) both sit inside one band.

    center       frequency of the wanted signal
    lo           frequency the radio is tuned to (LO leakage shows up here)
    occupied_bw  width of the wanted signal
    """
    if bands is None:
        bands = load_tx_bands()
    low, high = occupied_span(center, lo, occupied_bw)
    band = band_for(low, high, bands)
    if band is None:
        allowed = ", ".join(f"{b.name} {fmt_hz(b.low)}-{fmt_hz(b.high)}" for b in bands)
        raise TxNotAllowed(
            f"{fmt_hz(low)} to {fmt_hz(high)} is not inside one allowed band ({allowed})"
        )
    return band
