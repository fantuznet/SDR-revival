"""Amateur bands this box may transmit on, and the check every TX path runs.

Two layers:

- The allowlist: a deliberately short list of bands the HackRF and the
  bladeRF reach cleanly (2 m, 70 cm, 23 cm built in). A band file
  ($SDRDSP_TX_BANDS, /etc/sdrdsp/tx-bands.toml, config/tx-bands.toml)
  replaces it.
- The licence ceiling: the amateur allocations of the licence that the band
  file names (`licence = "CH-HB9"`, the default). A band file can narrow the
  ceiling but never widen it: a band that does not sit inside one allocation
  refuses the whole file, and check_tx tests the ceiling again on every
  transmission. The ceiling comes from OFCOM/BAKOM's table "Art. 6 VVNF
  Frequency bands allocated to the radio amateur service" (27.10.2025):
  https://www.bakom.admin.ch/en/amateur-radio
"""

import math
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .boxpaths import native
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

# OFCOM, "Art. 6 VVNF Frequency bands allocated to the radio amateur service",
# 27.10.2025. Adjacent rows of the table are joined (the split there is
# primary/secondary status or satellite use, not a gap). Power limits and
# conditions (1240-1260 MHz only after reporting to OFCOM; 13 cm above 20 W
# only after notifying OFCOM) are the operator's to keep.
_K, _M, _G = 1e3, 1e6, 1e9
LICENCE_CEILINGS = {
    "CH-HB9": (
        (135.7 * _K, 137.8 * _K),
        (472 * _K, 479 * _K),
        (1810 * _K, 2000 * _K),
        (3500 * _K, 3800 * _K),
        (5351.5 * _K, 5366.5 * _K),
        (7000 * _K, 7200 * _K),
        (10100 * _K, 10150 * _K),
        (14000 * _K, 14350 * _K),
        (18068 * _K, 18168 * _K),
        (21000 * _K, 21450 * _K),
        (24890 * _K, 24990 * _K),
        (28000 * _K, 29700 * _K),
        (50 * _M, 52 * _M),
        (70.0 * _M, 70.0375 * _M),
        (70.1125 * _M, 70.5 * _M),
        (144 * _M, 146 * _M),
        (430 * _M, 440 * _M),
        (1240 * _M, 1300 * _M),
        (2300 * _M, 2450 * _M),
        (5650 * _M, 5850 * _M),
        (10000 * _M, 10500 * _M),
        (24000 * _M, 24250 * _M),
        (47.0 * _G, 47.2 * _G),
        (76.0 * _G, 81.5 * _G),
        (122.25 * _G, 123.0 * _G),
        (134 * _G, 141 * _G),
        (241 * _G, 250 * _G),
    ),
    "CH-HB3": (
        (1810 * _K, 2000 * _K),
        (3500 * _K, 3800 * _K),
        (21000 * _K, 21450 * _K),
        (28000 * _K, 29700 * _K),
        (144 * _M, 146 * _M),
        (430 * _M, 440 * _M),
    ),
}
# Whole hertz, so a band file's edges compare exactly.
LICENCE_CEILINGS = {
    k: tuple((round(a), round(b)) for a, b in v) for k, v in LICENCE_CEILINGS.items()
}
DEFAULT_LICENCE = "CH-HB9"


class TxBands(tuple):
    """Allowed bands plus the licence whose ceiling they were checked against."""

    licence = DEFAULT_LICENCE

    def __new__(cls, bands, licence=DEFAULT_LICENCE):
        self = super().__new__(cls, bands)
        self.licence = licence
        return self


REPO_BANDS_FILE = Path(__file__).resolve().parent.parent / "config" / "tx-bands.toml"
# The box's own list (the sdrdsp package's wrapper and sdrbox's TX page read it too).
SYSTEM_BANDS_FILE = native("/etc/sdrdsp/tx-bands.toml")


MAX_BAND_BYTES = 64 * 1024
MAX_BANDS = 128
MAX_NAME_CHARS = 80


class TxNotAllowed(ValueError):
    pass


def ceiling(licence=DEFAULT_LICENCE):
    """The amateur allocations of a licence ("CH-HB9"), lowest first."""
    try:
        return LICENCE_CEILINGS[licence]
    except KeyError:
        raise TxNotAllowed(
            f"no built-in amateur allocation table for licence {licence!r} "
            f"(known: {', '.join(LICENCE_CEILINGS)})"
        ) from None


def within_ceiling(low, high, licence=DEFAULT_LICENCE):
    """True when low..high sits inside one allocation of the licence."""
    return any(a <= low and high <= b for a, b in ceiling(licence))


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
            return TxBands(DEFAULT_TX_BANDS)
    path = Path(path)
    try:
        if not path.is_file():
            raise ValueError("expected a readable regular file")
        with path.open("rb") as fh:
            raw = fh.read(MAX_BAND_BYTES + 1)
        if len(raw) > MAX_BAND_BYTES:
            raise ValueError(f"file exceeds {MAX_BAND_BYTES} bytes")
        doc = tomllib.loads(raw.decode("utf-8"))
        unknown = set(doc) - {"band", "licence"}
        if unknown:
            raise ValueError(f"unknown key {sorted(unknown)[0]!r} (expected licence and [[band]])")
        licence = doc.get("licence", DEFAULT_LICENCE)
        if not isinstance(licence, str) or licence.upper() not in LICENCE_CEILINGS:
            raise ValueError(
                f"licence must be one of {', '.join(LICENCE_CEILINGS)} (got {licence!r})"
            )
        licence = licence.upper()
        entries = doc.get("band")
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
            if not within_ceiling(low, high, licence):
                raise ValueError(
                    f"band {index} ({name.strip()} {fmt_hz(low)}-{fmt_hz(high)}) is outside "
                    f"the {licence} amateur allocations; a band file can narrow them, never widen"
                )
            bands.append(Band(name.strip(), low, high))
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        raise TxNotAllowed(f"invalid TX bands in {path}: {str(exc)[:200]}") from None
    return TxBands(bands, licence)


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

    The span must also sit inside one allocation of the bands' licence
    (CH-HB9 for a plain tuple), whatever list was passed in.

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
    licence = getattr(bands, "licence", DEFAULT_LICENCE)
    if not within_ceiling(low, high, licence):
        raise TxNotAllowed(
            f"{fmt_hz(low)} to {fmt_hz(high)} is outside the {licence} amateur allocations"
        )
    return band
