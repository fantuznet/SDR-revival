"""Amateur bands this box may transmit on, and the check every TX path runs.

Three layers, each of which can only take away:

- The licence: what the class in the band file (`licence = "CH-HB9"`, the
  default) may use at home, from the country files (sdrdsp/countries/data).
- Where the station stands: with a saved position in another country, only what
  the home licence and the visited country both allow, and nothing at all where
  that country does not accept the licence (CEPT T/R 61-01 and
  ECC/REC/(05)06). Within the error of the outlines at a border, both sides
  count. Without a saved position the rules of home apply.
  While the last GPS fix puts the box somewhere else (sdrdsp.gpsfix), nothing
  is sent until the position is corrected or a person dismisses the fix.
- The allowlist: a deliberately short list of bands the HackRF and the
  bladeRF reach cleanly (2 m, 70 cm, 23 cm built in). A band file
  ($SDRDSP_TX_BANDS, /etc/sdrdsp/tx-bands.toml, config/tx-bands.toml)
  replaces it. A band in it that does not sit inside one allocation of the
  licence refuses the whole file.

check_tx tests all of it again on every transmission, with the limits that hold
on that day: some change on a date (sdrdsp/countries/dates.py). Power is not checked:
the radios have no calibrated output, so the limits are shown, not enforced.
"""

import math
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from . import gpsfix, site
from .boxpaths import native
from .countries import MODES, Country, CountryError, Segment, Visitor, common, covering, known, load
from .countries.where import NOWHERE, Where, locate, part_name
from .units import fmt_hz, parse_hz


@dataclass(frozen=True)
class Band:
    name: str
    low: float
    high: float


DEFAULT_LICENCE = "CH-HB9"
# Built in when no band file is there: what the licence may use of these.
DEFAULT_NAMES = ("2 m", "70 cm", "23 cm")


REPO_BANDS_FILE = Path(__file__).resolve().parent.parent / "config" / "tx-bands.toml"
# The box's own list (the sdrdsp package's wrapper and sdrbox's TX page read it too).
SYSTEM_BANDS_FILE = native("/etc/sdrdsp/tx-bands.toml")


MAX_BAND_BYTES = 64 * 1024
MAX_BANDS = 128
MAX_NAME_CHARS = 80


class TxNotAllowed(ValueError):
    pass


class SignalNotAllowed(TxNotAllowed):
    """The frequency is open, but not to this kind or width of signal."""


def licences() -> list[str]:
    """Every licence with a table: CH-HB9, FR-HAREC, US-GENERAL, ..."""
    return [f"{c.code}-{x.id}" for _code, c in sorted(known().items()) for x in c.licences]


def licence_parts(licence: str) -> tuple[Country, str]:
    code, _dash, cls = str(licence).partition("-")
    country = known().get(code)
    if country is None or country.licence(cls) is None:
        raise TxNotAllowed(
            f"no amateur allocation table for licence {licence!r} (known: {', '.join(licences())})"
        )
    return country, cls


def ceiling(licence=DEFAULT_LICENCE) -> tuple[Segment, ...]:
    """The amateur allocations of a licence at home ("CH-HB9"), lowest first."""
    country, cls = licence_parts(licence)
    return country.ranges(cls)


def within_ceiling(low, high, licence=DEFAULT_LICENCE):
    """True when low..high sits inside one allocation of the licence at home."""
    return any(a <= low and high <= b for a, b in ceiling(licence))


class GpsElsewhere(TxNotAllowed):
    """The GPS contradicts the position whose rules count."""

    def __init__(self, gps: dict):
        super().__init__(gps["refused"])
        self.gps = gps


@dataclass(frozen=True)
class Layer:
    """One country's table with the class whose rights the station has there."""

    country: Country
    cls: str

    def rows(self, low: float, high: float):
        return [b for b in self.country.rows(self.cls) if b.low < high and low < b.high]

    def outside(self, low, high) -> str | None:
        """Why the span (signal and LO) does not fit, or None."""
        if any(a <= low and high <= b for a, b in self.country.ranges(self.cls)):
            return None
        who = f"{self.country.code}-{self.cls}"
        if any(a <= low and high <= b for a, b in self.country.ever(self.cls)):
            why = f"is not open to {who} today, only on other days"
            return f"{fmt_hz(low)} to {fmt_hz(high)} {why}. {self.country.doubt}".rstrip()
        return f"{fmt_hz(low)} to {fmt_hz(high)} is outside the {who} amateur allocations"

    def unsuited(self, center, bw, needs, off=0.0) -> str | None:
        """Why this kind or width of signal is not allowed there, or None. off: how far
        the radio may be from the frequency it shows, in Hz."""
        who = f"{self.country.code}-{self.cls}"
        half = bw / 2 + off
        for row in self.rows(center - half, center + half):
            if missing := [m for m in needs if m not in row.modes_for(self.cls)]:
                return (
                    f"{row.name} {fmt_hz(row.low)}-{fmt_hz(row.high)} is not open to "
                    f"{' or '.join(missing)} for {who} (only {', '.join(row.modes_for(self.cls))})"
                )
            width, kind = row.width_for(needs)
            if width and bw > width:
                return (
                    f"{row.name} {fmt_hz(row.low)}-{fmt_hz(row.high)}: {who} allows "
                    f"{f'{kind} ' if kind else ''}signals up to {fmt_hz(width)} wide, "
                    f"this one is {fmt_hz(bw)}"
                )
        return None


def prefixes_at(v: Visitor | None, where: Where | None) -> tuple[str, ...]:
    """What may stand in front of a visitor's call in a place of the visited country."""
    if v is None or where is None:
        return ()
    parts = (where.area, *where.areas)
    found = (v.areas.get(p) or v.areas.get(where.code) or v.prefix for p in parts)
    return tuple(dict.fromkeys(found))


@dataclass(frozen=True)
class Limits:
    """What a licence allows where the station stands: every layer must agree."""

    licence: str
    layers: tuple[Layer, ...]  # the home country first, then where the station is
    segments: tuple[Segment, ...]  # what all layers share
    where: Where | None  # None: no position saved
    visitor: Visitor | None  # how the country the station stands in takes it, if not home
    gps: dict | None = None  # what the last fix says about that place (gpsfix.verdict)

    @property
    def text(self) -> str:
        if not self.where:
            return f"{self.licence} at home (no position saved)"
        near = f", at the border of {', '.join(self.where.also)}" if self.where.also else ""
        how = " as a visitor" if self.visitor else ""
        return f"{self.licence}{how} in {self.place}{near}"

    @property
    def place(self) -> str:
        """The country, with the state in front where a visitor's call depends on it."""
        if self.where is None:
            return self.layers[0].country.name
        part = part_name(self.where.area) if self.visitor and self.visitor.needs_digit else None
        return f"{part}, {self.where.name}" if part else self.where.name

    @property
    def stands(self) -> Layer:
        """The layer of the country the station is in, not of one across the border."""
        if self.where:
            for layer in self.layers:
                if self.where.code in layer.country.covers:
                    return layer
        return self.layers[0]

    @property
    def prefixes(self) -> tuple[str, ...]:
        """What may stand in front of a visitor's call here, the likely one first.
        More than one near the edge of a part with its own, such as Scotland."""
        return prefixes_at(self.visitor, self.where)

    def outside(self, low, high) -> str | None:
        """Why a span (signal and LO) may not go out: the first country that says no."""
        return next((p for x in self.layers if (p := x.outside(low, high))), None)

    def unsuited(self, center, bw, needs=MODES, off=0.0) -> str | None:
        """Why a signal of this kind and width may not, where the span fits."""
        return next((p for x in self.layers if (p := x.unsuited(center, bw, needs, off))), None)

    def power(self, low: float, high: float, bw: float = 0.0) -> list[dict]:
        """The power each country's table allows in a range, with its remarks.
        bw: the width of the signal, for rows that give wide ones less."""
        return [
            {
                "country": layer.country.name,
                "licence": f"{layer.country.code}-{layer.cls}",
                "power": row.power_for(layer.cls, bw),
                "status": row.status,
                "note": row.note,
            }
            for layer in self.layers
            for row in layer.rows(low, high)
        ]


HERE = object()  # "where the box's settings say"


def _saved() -> tuple[tuple[float, float] | None, Where | None]:
    try:
        position = site.saved()
        return position, None if position is None else locate(*position)
    except ValueError as exc:
        raise TxNotAllowed(f"cannot tell which country the station is in: {exc}") from None


def here() -> Where | None:
    """Where the station stands, from the box's saved position; None when not set."""
    return _saved()[1]


def gps_verdict(licence=DEFAULT_LICENCE, position=None, where=None) -> dict | None:
    """Whether the last GPS fix agrees with a saved position (gpsfix.verdict)."""
    home, cls = licence_parts(licence)
    country = covering(where.code) if where and where.code else home
    guest = None
    if country and country.code != home.code:
        guest = country.visitor(home.licence(cls).cept)
    try:
        return gpsfix.verdict(position, where, home, lambda place: prefixes_at(guest, place))
    except ValueError as exc:
        raise TxNotAllowed(f"cannot tell which country the station is in: {exc}") from None


def limits(licence=DEFAULT_LICENCE, where=HERE) -> Limits:
    """The limits of a licence in a place, TxNotAllowed where it may not transmit.
    Without a place it is the saved position, as long as the GPS does not contradict it."""
    home, cls = licence_parts(licence)
    gps = None
    if where is HERE:
        position, where = _saved()
        gps = gps_verdict(licence, position, where)
        if gps and gps["refused"]:
            raise GpsElsewhere(gps)
    layers = [Layer(home, cls)]
    visitor = None
    if where is not None:
        if not where.codes:
            raise TxNotAllowed(
                f"the saved position is {NOWHERE} (the British bases and the north of "
                "Cyprus are such land), and no country's rules are known there: "
                "set the box's position if it is wrong"
            )
        for iso in where.codes:
            country = covering(iso)
            if country is None:
                try:
                    load(iso)
                except CountryError as exc:
                    raise TxNotAllowed(f"the station is in or next to {iso}: {exc}") from None
            if any(x.country.code == country.code for x in layers):
                continue
            guest = country.visitor(home.licence(cls).cept)
            if guest is None:
                raise TxNotAllowed(
                    f"{country.name} does not accept the licence {licence} for visits"
                    + ("" if iso == where.code else f", and the station is at its border ({iso})")
                )
            layers.append(Layer(country, guest.cls))
            if iso == where.code:
                visitor = guest
    segments = home.ranges(cls)
    for layer in layers[1:]:
        segments = common(segments, layer.country.ranges(layer.cls))
    return Limits(licence, tuple(layers), segments, where, visitor, gps)


class TxBands(tuple):
    """Allowed bands plus the licence and the limits they were cut to."""

    licence = DEFAULT_LICENCE

    def __new__(cls, bands, licence=DEFAULT_LICENCE, held=None):
        self = super().__new__(cls, bands)
        self.licence = licence
        self._held = held
        return self

    @property
    def limits(self) -> Limits:
        if self._held is None:
            self._held = limits(self.licence)
        return self._held


def default_bands(licence=DEFAULT_LICENCE) -> tuple[Band, ...]:
    """The built-in list: 2 m, 70 cm and 23 cm as far as the licence has them at home."""
    country, cls = licence_parts(licence)
    out = []
    for name in DEFAULT_NAMES:
        rows = [(b.low, b.high) for b in country.rows(cls) if b.name == name]
        out += [Band(name, float(a), float(b)) for a, b in common(rows, country.ranges(cls))]
    return tuple(out)


DEFAULT_TX_BANDS = default_bands()  # as they were when the program started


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


def _cut(bands, held: Limits, path) -> TxBands:
    """The bands as far as the station may use them where it stands."""
    out = []
    for band in bands:
        for low, high in held.segments:
            a, b = max(band.low, float(low)), min(band.high, float(high))
            if a < b:
                out.append(Band(band.name, a, b))
    if not out:
        raise TxNotAllowed(f"no band of {path or 'the built-in list'} is open to {held.text}")
    return TxBands(out, held.licence, held)


def load_tx_bands(path=None, where=HERE):
    """The bands this station may use now. Built-ins only when no file has been
    selected or installed."""
    if path is None:
        path = bands_file()
        if not os.environ.get("SDRDSP_TX_BANDS") and path == REPO_BANDS_FILE and not _present(path):
            return _cut(default_bands(), limits(DEFAULT_LICENCE, where), None)
    licence, bands = _read_bands(path)
    return _cut(bands, limits(licence, where), path)


def licence_in_use() -> str:
    """The licence of the band file in use (CH-HB9 without one)."""
    path = bands_file()
    if not os.environ.get("SDRDSP_TX_BANDS") and path == REPO_BANDS_FILE and not _present(path):
        return DEFAULT_LICENCE
    return _read_bands(path)[0]


def _read_bands(path) -> tuple[str, list[Band]]:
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
        if not isinstance(licence, str) or licence.upper() not in licences():
            raise ValueError(f"licence must be one of {', '.join(licences())} (got {licence!r})")
        licence = licence.upper()
        if "licence" in doc and "band" not in doc:  # just the licence: its share of the built-ins
            return licence, list(default_bands(licence))
        country, cls = licence_parts(licence)
        ever = country.ever(cls)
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
            # On any day: a file that outlasts a change of the rules is cut, not refused.
            if not any(a <= low and high <= b for a, b in ever):
                raise ValueError(
                    f"band {index} ({name.strip()} {fmt_hz(low)}-{fmt_hz(high)}) is outside "
                    f"the {licence} amateur allocations; a band file can narrow them, never widen"
                )
            bands.append(Band(name.strip(), low, high))
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        raise TxNotAllowed(f"invalid TX bands in {path}: {str(exc)[:400]}") from None
    return licence, bands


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


def _margin(ppm: float, off: float) -> str:
    return (
        f", with {fmt_hz(off)} on both sides for the radio's {ppm:g} ppm (--clock-ppm),"
        if off
        else ""
    )


def check_tx(
    center: float, lo: float, occupied_bw: float, bands=None, needs=MODES, ppm: float = 0.0
) -> Band:
    """Refuse unless the signal and the LO (which leaks) both sit inside one band.

    The span must also sit inside one allocation of the bands' licence (CH-HB9
    for a plain tuple) and of the country the station stands in, whatever list
    was passed in, and the signal must be of a kind and width allowed there.

    center       frequency of the wanted signal
    lo           frequency the radio is tuned to (LO leakage shows up here)
    occupied_bw  width of the wanted signal
    needs        what the signal is: of cw, data, voice. All, when not known
    ppm          how far the radio's clock may be off: the edges stay clear by as much
    """
    if bands is None:
        bands = load_tx_bands()
    low, high = occupied_span(center, lo, occupied_bw)
    if not (math.isfinite(ppm) and ppm >= 0):
        raise TxNotAllowed("the radio's frequency error must be 0 ppm or more")
    off = high * ppm / 1e6
    held = bands.limits if isinstance(bands, TxBands) else limits(DEFAULT_LICENCE)
    band = band_for(low - off, high + off, bands)
    if band is None:
        allowed = ", ".join(f"{b.name} {fmt_hz(b.low)}-{fmt_hz(b.high)}" for b in bands)
        raise TxNotAllowed(
            f"{fmt_hz(low)} to {fmt_hz(high)}{_margin(ppm, off)} is not inside one allowed band "
            f"for {held.text} ({allowed})"
        )
    if problem := held.outside(low - off, high + off):
        raise TxNotAllowed(problem + _margin(ppm, off))
    if problem := held.unsuited(center, occupied_bw, needs, off):
        raise SignalNotAllowed(problem)
    return band
