"""Amateur bands, licence classes and visitors' rules, one data file per country.

`data/<cc>.toml` holds what a country allows, with its sources and the day they
were read; `itu.toml` the bands of the three ITU regions; `borders.json` the
country outlines (see README.md here for where they come from).

Both kinds of file also name calling and emergency frequencies ([[channel]]):
those of the region hold in each of its countries, next to the country's own.

A country without a built-in file can be added on the box, in
/etc/sdrdsp/countries/<cc>.toml ($SDRDSP_COUNTRIES_DIR). Such a file is held to
the amateur bands of the ITU region the country lies in, speaks for that
country alone, must name a source, and can never replace a built-in one: the
transmit check (sdrdsp.bands) relies on these tables.

A limit that changes on a date stands in a file twice, with `until` and with
`from`. The clock is asked at every check, and where it cannot be believed
only what both states allow counts (see dates.py).
"""

from __future__ import annotations

import datetime
import math
import os
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache, reduce
from pathlib import Path

from ..boxpaths import native
from ..units import fmt_hz, parse_hz
from . import dates

HERE = Path(__file__).resolve().parent
LOCAL = native("/etc/sdrdsp/countries")

MODES = ("cw", "data", "voice")  # what a band row's `modes` can name
CEPT = ("full", "novice", "none")
MAX_FILE_BYTES = 256 * 1024
MAX_LOCAL_FILES = 64
MAX_ROWS = 256
MAX_CHANNELS = 128  # [[channel]] tables in a file, and frequencies in one of them

# What a frequency is for. The first two are amateur radio's own; `distress`
# belongs to other services and lies outside the amateur bands.
KINDS = ("calling", "emergency", "distress")
# Hz on either side of the named frequency that belong to its channel. An SSB
# or data signal lies beside the frequency the dial shows, so its whole width
# counts on both sides. "any" is the 5 kHz that the IARU Region 3 plan gives
# its emergency centres.
REACH = {
    "cw": 250, "ssb": 2_700, "data": 3_000, "am": 3_000, "fm": 6_250, "dv": 6_250, "any": 5_000,
}  # fmt: skip
_CODE = re.compile(r"[A-Z]{2}")
_CLASS = re.compile(r"[A-Z0-9]{1,16}")
_PREFIX = re.compile(r"[A-Z0-9]{1,4}")
_POWER = re.compile(r"(\d+(?:\.\d+)?) W (PEP|ERP|EIRP|unstated)")

_A_DAY = datetime.timedelta(days=1)
ERP_IN_EIRP = 1.64  # 0 dBd is 2.15 dBi

Segment = tuple[int, int]  # low and high edge in whole Hz

# ITU regions by ISO code; everything else is in Region 1. sdrbox has the same
# lists in callprefixes.py, because neither package imports the other.
_REGION_2 = """
AG AI AR AW BB BL BM BO BQ BR BS BZ CA CL CO CR CU CW DM DO EC FK GD GF GL GP GS GT GY HN
HT JM KN KY LC MF MQ MS MX NI PA PE PM PR PY SR SV SX TC TT UM US UY VC VE VG VI
"""
_REGION_3 = """
AF AS AU BD BN BT CC CK CN CX FJ FM GU HK HM ID IN IO IR JP KH KI KP KR LA LK MH MM MO MP
MV MY NC NF NP NR NU NZ PF PG PH PK PN PW SB SG TF TH TK TL TO TV TW VN VU WF WS
"""
REGION_2 = frozenset(_REGION_2.split())
REGION_3 = frozenset(_REGION_3.split())


def region_of(iso: str) -> int:
    """The ITU region a country lies in."""
    return 2 if iso in REGION_2 else 3 if iso in REGION_3 else 1


class CountryError(ValueError):
    """A country file is missing or cannot be used."""


@dataclass(frozen=True)
class Wide:
    """The power of signals wider than `over` Hz, in each MHz they take up."""

    over: int
    power: str


@dataclass(frozen=True)
class Band:
    name: str
    low: int
    high: int
    status: str
    power: dict[str, str]  # licence class -> "100 W PEP"
    modes: tuple[str, ...] = MODES
    class_modes: dict[str, tuple[str, ...]] = field(default_factory=dict)
    width: int | None = None  # widest signal allowed, Hz
    widths: dict[str, int] = field(default_factory=dict)  # of one kind, where that is less
    wide: Wide | None = None  # what signals wider than some width may use at most
    partly: bool = False  # open in parts of the country only, which the note names
    note: str = ""
    since: datetime.date | None = None  # `from`, the first day it holds; None: always did
    until: datetime.date | None = None  # and the last one; None: no end known

    def modes_for(self, cls: str) -> tuple[str, ...]:
        return self.class_modes.get(cls, self.modes)

    def width_for(self, kinds: Iterable[str]) -> tuple[int | None, str]:
        """The widest signal allowed of a kind, and the kind if it has a limit of its own.
        A signal that may be of any of several kinds is held to the most of them."""
        kinds = tuple(kinds)
        if not kinds or not all(k in self.widths for k in kinds):
            return self.width, ""
        most = max(kinds, key=lambda k: self.widths[k])
        return self.widths[most], most

    def power_for(self, cls: str, bw: float = 0.0) -> str:
        """The power of a class for a signal of this width."""
        if self.wide is None or bw <= self.wide.over:
            return self.power[cls]
        return f"{less(self.power[cls], self.wide.power)} in each MHz"

    def holds(self, first: datetime.date, last: datetime.date) -> bool:
        """Whether it holds on one of these days."""
        return (self.since or first) <= last and first <= (self.until or last)


@dataclass(frozen=True)
class Licence:
    id: str
    name: str
    cept: str  # full, novice or none: what it counts as abroad
    calls: str = ""  # the call signs of this class, in words
    match: re.Pattern | None = None  # and how they begin


@dataclass(frozen=True)
class Visitor:
    """Foreign amateurs of one CEPT level: the national class whose rights they get."""

    cept: str
    cls: str
    prefix: str
    areas: dict[str, str]  # part of the country (ISO code) -> its own prefix
    needs_digit: bool = False  # the prefix is not complete without its district
    may_digit: bool = False  # a district digit may follow it
    note: str = ""


@dataclass(frozen=True)
class Channel:
    """A calling frequency, an emergency one, or one of another service."""

    freq: int
    name: str
    mode: str  # one of REACH
    kind: str  # one of KINDS
    source: dict = field(compare=False)  # its title and url
    read: str = ""  # the day the source was read

    @property
    def low(self) -> int:
        return self.freq - REACH[self.mode]

    @property
    def high(self) -> int:
        return self.freq + REACH[self.mode]


@dataclass(frozen=True)
class Country:
    code: str
    name: str
    itu_region: int
    covers: tuple[str, ...]
    regulator: str
    checked: str
    sources: tuple[dict, ...]
    licences: tuple[Licence, ...]
    visitors: tuple[Visitor, ...]
    unattended: dict
    districts: dict[str, tuple[str, ...]]  # W6 -> the parts of the country it stands for
    bands: tuple[Band, ...]
    builtin: bool = True
    channels: tuple[Channel, ...] = ()  # its own; channels_of() adds the region's
    listening: str = ""  # which of the other services' channels may be listened to

    def licence(self, cls: str) -> Licence | None:
        return next((x for x in self.licences if x.id == cls), None)

    def visitor(self, cept: str) -> Visitor | None:
        return next((v for v in self.visitors if v.cept == cept), None)

    @property
    def dated(self) -> bool:
        """Whether a limit of the file begins or ends on a date."""
        return any(b.since or b.until for b in self.bands)

    def states(self, days: dates.Window) -> list[tuple[Band, ...]]:
        """The table as it is on each of these days, one entry for each change."""
        starts = {days.first}
        for b in self.bands:
            starts |= {b.since} if b.since else set()
            starts |= {b.until + _A_DAY} if b.until and b.until < datetime.date.max else set()
        return [
            tuple(b for b in self.bands if b.holds(day, day))
            for day in sorted(starts)
            if days.first <= day <= days.last
        ]

    def table(self) -> tuple[Band, ...]:
        """The rows that hold now, by the clock at the moment of the call. Where
        the clock cannot tell two states apart, what both of them allow."""
        if not self.dated:
            return self.bands
        return reduce(narrower, self.states(today()))

    def rows(self, cls: str) -> tuple[Band, ...]:
        """The rows of the table that a licence class may use now."""
        return tuple(b for b in self.table() if cls in b.power)

    def ranges(self, cls: str) -> tuple[Segment, ...]:
        """What a class may use anywhere in the country, neighbours joined.

        A row that is open in parts of the country only is left out: nothing
        here can tell whether the station stands in the right part.
        """
        return joined((b.low, b.high) for b in self.rows(cls) if not b.partly)

    def coming(self, cls: str) -> tuple[Band, ...]:
        """The rows of a class that begin on a later day."""
        days = today()
        known = days.last if days.trusted else days.first
        return tuple(b for b in self.bands if cls in b.power and b.since and b.since > known)

    @property
    def doubt(self) -> str:
        """Said where the clock may keep back what the file allows today."""
        if not self.dated or today().trusted:
            return ""
        return (
            f"The clock of this computer is not set by a time source. Limits of {self.name} "
            "change on a date, so only what holds before and after it counts."
        )

    def ever(self, cls: str) -> tuple[Segment, ...]:
        """What a class may use today or some day later, by the dates in the file:
        for judging a list of bands that is to outlast a change. No permission."""
        return joined(
            (b.low, b.high)
            for b in self.bands
            if cls in b.power and not b.partly and (b.until is None or b.until >= floor())
        )


def joined(rows: Iterable[Segment]) -> tuple[Segment, ...]:
    """Ascending, with touching and overlapping rows made one."""
    out: list[Segment] = []
    for low, high in sorted(rows):
        if out and low <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], high))
        else:
            out.append((low, high))
    return tuple(out)


def common(a: Iterable[Segment], b: Iterable[Segment]) -> tuple[Segment, ...]:
    """What two lists of ranges share."""
    b = tuple(b)
    both = ((max(x[0], y[0]), min(x[1], y[1])) for x in a for y in b)
    return joined(s for s in both if s[0] < s[1])


def watts(power: str) -> tuple[float, str]:
    """ "100 W PEP" -> (100.0, "PEP")."""
    m = _POWER.fullmatch(power)
    if not m:
        raise CountryError(f"power {power!r}: want e.g. '100 W PEP' (PEP, ERP, EIRP or unstated)")
    return float(m[1]), m[2]


def less(a: str, b: str) -> str:
    """The lower of two powers. The transmitter's and the antenna's are not the
    same thing; between those the smaller number counts."""
    (wa, ka), (wb, kb) = watts(a), watts(b)
    if {ka, kb} == {"ERP", "EIRP"}:
        wa, wb = (w * ERP_IN_EIRP if k == "ERP" else w for w, k in ((wa, ka), (wb, kb)))
    return b if wb < wa else a


def _wide_both(a: Wide | None, b: Wide | None) -> Wide | None:
    if a is None or b is None:
        return a or b
    return Wide(min(a.over, b.over), less(a.power, b.power))


def _both(a: Band, b: Band) -> Band | None:
    """What two rows for the same frequencies, of two states of the law, share."""
    power = {cls: less(p, b.power[cls]) for cls, p in a.power.items() if cls in b.power}
    modes = {
        cls: tuple(m for m in a.modes_for(cls) if m in b.modes_for(cls)) for cls in tuple(power)
    }
    power = {cls: p for cls, p in power.items() if modes[cls]}
    if not power:
        return None
    return Band(
        name=a.name,
        low=max(a.low, b.low),
        high=min(a.high, b.high),
        status=b.status if b.status == "secondary" else a.status,
        power=power,
        class_modes=modes,
        width=min((w for w in (a.width, b.width) if w), default=None),
        widths={
            k: min(w for x in (a, b) if (w := x.widths.get(k, x.width)))
            for k in {**a.widths, **b.widths}
        },
        wide=_wide_both(a.wide, b.wide),
        partly=a.partly or b.partly,
        note=" ".join(dict.fromkeys(n for n in (a.note, b.note) if n)),
    )


def narrower(a: tuple[Band, ...], b: tuple[Band, ...]) -> tuple[Band, ...]:
    """What two states of a country's table both allow."""
    both = (_both(x, y) for x in a for y in b if x is not y and x.low < y.high and y.low < x.high)
    same = [x for x in a if any(x is y for y in b)]
    return tuple(sorted([*same, *(row for row in both if row)], key=lambda row: row.low))


def _hz(value) -> int:
    hz = parse_hz(value)
    if not 0 < hz < 1e12 or abs(hz - round(hz)) > 1e-3:
        raise CountryError(f"not a band edge in whole hertz: {value!r}")
    return round(hz)


def _text(raw: dict, key: str, limit: int = 1000, default: str | None = None) -> str:
    value = raw.get(key, default)
    if not isinstance(value, str) or len(value) > limit or not value.isprintable():
        raise CountryError(f"{key!r} must be a text of at most {limit} characters")
    return value


def _tables(doc: dict, key: str, limit: int) -> list[dict]:
    rows = doc.get(key, [])
    if (
        not isinstance(rows, list)
        or len(rows) > limit
        or any(not isinstance(r, dict) for r in rows)
    ):
        raise CountryError(f"[[{key}]]: at most {limit} tables")
    return rows


def _part(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Z]{2}-[A-Z0-9]{1,3}", value) is not None


def _modes(value) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or any(m not in MODES for m in value):
        raise CountryError(f"modes must be a list of {', '.join(MODES)}")
    return tuple(value)


def _day(raw: dict, key: str) -> datetime.date | None:
    day = raw.get(key)
    if day is not None and type(day) is not datetime.date:
        raise CountryError(f"band {raw.get('name')!r}: {key} must be a date, e.g. 2028-06-27")
    return day


def _widths(raw: dict, width: int | None) -> dict[str, int]:
    """`widths = {data = "2.8k"}`: less than `width` for some kinds of signal."""
    widths = raw.get("widths", {})
    if not isinstance(widths, dict) or not set(widths) <= set(MODES):
        raise CountryError(f"band {raw.get('name')!r}: widths needs kinds of {', '.join(MODES)}")
    widths = {k: _hz(v) for k, v in widths.items()}
    if width and any(w >= width for w in widths.values()):
        raise CountryError(f"band {raw.get('name')!r}: widths must be below width")
    return widths


def _wide(raw: dict) -> Wide | None:
    """`wide = {over = "150k", power = "0.02 W EIRP"}`: less power, and that in each MHz."""
    wide = raw.get("wide")
    if wide is None:
        return None
    if not isinstance(wide, dict) or set(wide) != {"over", "power"}:
        raise CountryError(f"band {raw.get('name')!r}: wide needs over and power")
    watts(str(wide["power"]))
    return Wide(_hz(wide["over"]), str(wide["power"]))


def _band(raw: dict, classes: set[str]) -> Band:
    low, high = _hz(raw.get("low", 0)), _hz(raw.get("high", 0))
    if low >= high:
        raise CountryError(f"band {raw.get('name')!r}: low must be below high")
    power = raw.get("power")
    if not isinstance(power, dict) or not power or not set(power) <= classes:
        raise CountryError(f"band {raw.get('name')!r}: power needs declared licence classes")
    for p in power.values():
        watts(str(p))
    class_modes = raw.get("class_modes", {})
    if not isinstance(class_modes, dict) or not set(class_modes) <= classes:
        raise CountryError(f"band {raw.get('name')!r}: class_modes needs declared licence classes")
    status = _text(raw, "status", 40)
    since, until = _day(raw, "from"), _day(raw, "until")
    width = _hz(raw["width"]) if "width" in raw else None
    if since and until and until < since:
        raise CountryError(f"band {raw.get('name')!r}: until must not be before from")
    return Band(
        name=_text(raw, "name", 80),
        low=low,
        high=high,
        status=status,
        power=dict(power),
        modes=_modes(raw["modes"]) if "modes" in raw else MODES,
        class_modes={k: _modes(v) for k, v in class_modes.items()},
        width=width,
        widths=_widths(raw, width),
        wide=_wide(raw),
        partly=raw.get("partly") is True,
        note=_text(raw, "note", default=""),
        since=since,
        until=until,
    )


def _ascend(bands: tuple[Band, ...]) -> None:
    """Rows go up in frequency, and may share some only when never on the same day."""
    for i, b in enumerate(bands):
        for a in bands[:i]:
            if b.low < a.low or (
                b.low < a.high
                and a.holds(b.since or datetime.date.min, b.until or datetime.date.max)
            ):
                raise CountryError(
                    f"bands must ascend without overlap: {b.name} at {fmt_hz(b.low)}"
                )


def _sources(doc: dict) -> dict[str, dict]:
    """The sources a [[channel]] can name, by their id."""
    found: dict[str, dict] = {}
    for raw in _tables(doc, "source", 40):
        if "id" not in raw:
            continue
        key, url = _text(raw, "id", 40), _text(raw, "url", 500)
        if key in found:
            raise CountryError(f"[[source]] {key!r} is there twice")
        found[key] = {"title": _text(raw, "title", 300, url), "url": url}
    return found


def _channels(
    doc: dict, sources: dict[str, dict], read: str, amateur: Iterable[Segment], own=None
) -> tuple[Channel, ...]:
    """The [[channel]] tables of a file. Amateur ones must lie in one of the
    `own` bands (default: `amateur`), those of other services outside both."""
    amateur = tuple(amateur)
    own = amateur if own is None else tuple(own)
    out: dict[tuple[int, str], Channel] = {}
    for raw in _tables(doc, "channel", MAX_CHANNELS):
        name, kind, mode = _text(raw, "name", 120).strip(), raw.get("kind"), raw.get("mode")
        if not name:
            raise CountryError("[[channel]] needs a name")
        if kind not in KINDS:
            raise CountryError(f"channel {name!r}: kind must be one of {', '.join(KINDS)}")
        if not isinstance(mode, str) or mode not in REACH:
            raise CountryError(f"channel {name!r}: mode must be one of {', '.join(REACH)}")
        source = raw.get("source")
        if not isinstance(source, str) or source not in sources:
            raise CountryError(f"channel {name!r}: source must be the id of a [[source]]")
        freqs = raw.get("freq")
        freqs = freqs if isinstance(freqs, list) else [freqs]
        if not 1 <= len(freqs) <= MAX_CHANNELS or any(not isinstance(f, str) for f in freqs):
            raise CountryError(f'channel {name!r}: freq must be "145.5M", or a list of such texts')
        for hz in map(_hz, freqs):
            if kind == "distress":
                if any(a <= hz <= b for a, b in (*own, *amateur)):
                    raise CountryError(
                        f"{fmt_hz(hz)}: distress is for other services, outside the amateur bands "
                        "(an amateur one is kind emergency)"
                    )
            elif not any(a <= hz <= b for a, b in own):
                raise CountryError(
                    f"{fmt_hz(hz)}: a{'n' * (kind == 'emergency')} {kind} frequency must lie in an "
                    "amateur band of this file (one of another service is kind distress)"
                )
            if (hz, kind) in out:
                raise CountryError(f"[[channel]] {fmt_hz(hz)} ({kind}) is there twice")
            out[hz, kind] = Channel(hz, name, mode, kind, sources[source], read)
    return tuple(out.values())


def parse(doc: dict, *, builtin: bool = True) -> Country:
    """A country from its parsed TOML; CountryError says what is wrong with it."""
    code = doc.get("code")
    if not isinstance(code, str) or not _CODE.fullmatch(code):
        raise CountryError("code must be the two capital letters of ISO 3166")
    region = doc.get("itu_region")
    if type(region) is not int or region not in (1, 2, 3):
        raise CountryError("itu_region must be 1, 2 or 3")
    covers = doc.get("covers", [code])
    if (
        not isinstance(covers, list)
        or code not in covers
        or any(not isinstance(c, str) or not _CODE.fullmatch(c) for c in covers)
    ):
        raise CountryError(f"covers must be a list of ISO codes with {code} in it")
    checked = doc.get("checked")
    if type(checked) is not datetime.date:
        raise CountryError("checked must be the day the sources were read, e.g. 2026-12-26")
    sources = _tables(doc, "source", 40)
    if not sources or any(
        not str(s.get("url", "")).startswith(("https://", "http://")) for s in sources
    ):
        raise CountryError("at least one [[source]] with its url is needed")
    licences = []
    for raw in _tables(doc, "licence", 16):
        cls, cept = str(raw.get("id", "")), raw.get("cept", "none")
        if not _CLASS.fullmatch(cls) or cept not in CEPT or cls in {x.id for x in licences}:
            raise CountryError(
                f"licence {cls!r}: needs its own short id, and cept {'/'.join(CEPT)}"
            )
        licences.append(
            Licence(
                cls,
                _text(raw, "name", 200),
                cept,
                _text(raw, "calls", default=""),
                re.compile(_text(raw, "match", 80)) if "match" in raw else None,
            )
        )
    if not licences:
        raise CountryError("at least one [[licence]] is needed")
    classes = {x.id for x in licences}
    districts = doc.get("districts", {})
    if not isinstance(districts, dict) or any(
        not _PREFIX.fullmatch(p) or not isinstance(parts, list) or not all(map(_part, parts))
        for p, parts in districts.items()
    ):
        raise CountryError('[districts] needs lists of ISO codes, e.g. W6 = ["US-CA"]')
    visitors = []
    for raw in _tables(doc, "visitor", 4):
        cept, cls, prefix = raw.get("cept"), raw.get("as"), str(raw.get("prefix", ""))
        areas = raw.get("areas", {})
        if (
            cept not in ("full", "novice")
            or cept in {v.cept for v in visitors}
            or str(cls) not in classes
            or not isinstance(areas, dict)
            or any(not _PREFIX.fullmatch(str(p)) for p in (prefix, *areas.values()))
        ):
            raise CountryError("[[visitor]] needs cept, as (a licence id), prefix and areas")
        note = _text(raw, "note", default="")
        needs = raw.get("needs_digit") is True
        may = needs or raw.get("may_digit") is True
        if needs:  # the digit follows from the place, as far as the file says so
            areas = {part: p for p, parts in districts.items() for part in parts} | areas
        visitors.append(Visitor(cept, str(cls), prefix, dict(areas), needs, may, note))
    rows = _tables(doc, "band", MAX_ROWS)
    if not rows:
        raise CountryError("at least one [[band]] is needed")
    bands = tuple(_band(raw, classes) for raw in rows)
    _ascend(bands)
    unattended = doc.get("unattended", {})
    if not isinstance(unattended, dict):
        raise CountryError("[unattended] must be a table")
    return Country(
        code=code,
        name=_text(doc, "name", 80),
        itu_region=region,
        covers=tuple(covers),
        regulator=_text(doc, "regulator", 200, ""),
        checked=checked.isoformat(),
        sources=tuple(sources),
        licences=tuple(licences),
        visitors=tuple(visitors),
        unattended=unattended,
        districts={p: tuple(parts) for p, parts in districts.items()},
        bands=bands,
        builtin=builtin,
        channels=_channels(
            doc,
            _sources(doc),
            checked.isoformat(),
            itu_bands(region),
            [(b.low, b.high) for b in bands],
        ),
        listening=_text(doc, "listening", default=""),
    )


def _read(path: Path) -> dict:
    with path.open("rb") as fh:
        raw = fh.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise CountryError(f"larger than {MAX_FILE_BYTES} bytes")
    return tomllib.loads(raw.decode("utf-8"))


@lru_cache(maxsize=1)
def _builtin() -> dict[str, Country]:
    found = (parse(_read(p)) for p in sorted((HERE / "data").glob("*.toml")))
    return {c.code: c for c in found}


def floor() -> datetime.date:
    """The day the newest built-in file was checked: today cannot be before it."""
    return max(datetime.date.fromisoformat(c.checked) for c in _builtin().values())


def today() -> dates.Window:
    """The days that today may be, for the limits that change on a date."""
    return dates.window(floor())


@lru_cache(maxsize=1)
def _regions() -> dict[int, tuple[str, tuple[Segment, ...], tuple[Channel, ...]]]:
    doc = _read(HERE / "itu.toml")
    sources, read = _sources(doc), doc["checked"].isoformat()
    out = {}
    for n, r in doc["region"].items():
        bands = joined((_hz(a), _hz(b)) for a, b in r["bands"])
        # Those at the top of the file hold in all three regions.
        rows = {"channel": [*_tables(doc, "channel", MAX_CHANNELS), *r["channel"]]}
        out[int(n)] = (r["name"], bands, _channels(rows, sources, read, bands))
    return out


def itu_bands(region: int) -> tuple[Segment, ...]:
    """The amateur bands of an ITU region: the outer fence, not a permission."""
    return _regions()[region][1]


def _by_freq(rows: Iterable[Channel]) -> tuple[Channel, ...]:
    return tuple(sorted(rows, key=lambda r: (r.freq, KINDS.index(r.kind))))


def region_channels(region: int) -> tuple[Channel, ...]:
    """The calling and emergency frequencies that hold in a whole ITU region."""
    return _by_freq(_regions()[region][2])


def channels_of(country: Country) -> tuple[Channel, ...]:
    """A country's own calling and emergency frequencies, and those of its
    region. Where both name one, the country's word counts; the amateur ones of
    the region are left out where the country has no such band."""
    own = {(r.freq, r.kind) for r in country.channels}
    region = (
        r
        for r in region_channels(country.itu_region)
        if (r.freq, r.kind) not in own
        and (r.kind == "distress" or any(b.low <= r.freq <= b.high for b in country.bands))
    )
    return _by_freq((*country.channels, *region))


def itu_name(region: int) -> str:
    return _regions()[region][0]


def local_dir() -> Path:
    return Path(os.environ.get("SDRDSP_COUNTRIES_DIR") or LOCAL)


def _local(folder: Path) -> tuple[dict[str, Country], dict[str, str]]:
    """The box's own country files, and why the others cannot be used."""
    good: dict[str, Country] = {}
    bad: dict[str, str] = {}
    try:
        paths = sorted(folder.glob("*.toml"))
    except OSError:
        return good, bad
    taken = {iso for c in _builtin().values() for iso in c.covers}
    for path in paths[:MAX_LOCAL_FILES]:
        try:
            c = parse(_read(path), builtin=False)
            if clash := taken & set(c.covers):
                raise CountryError(f"{', '.join(sorted(clash))} already has a file, which stays")
            if c.covers != (c.code,):
                raise CountryError(f"covers: an own file speaks for {c.code} alone")
            if c.itu_region != region_of(c.code):
                raise CountryError(f"{c.code} lies in ITU Region {region_of(c.code)}")
            fence = itu_bands(c.itu_region)
            for b in c.bands:
                if not any(a <= b.low and b.high <= z for a, z in fence):
                    raise CountryError(
                        f"{b.name} {fmt_hz(b.low)}-{fmt_hz(b.high)} is outside the amateur bands "
                        f"of ITU Region {c.itu_region}"
                    )
            good[c.code] = c
            taken |= set(c.covers)
        except Exception as exc:  # whatever is wrong with it, the others still count
            bad[path.name] = (str(exc) or type(exc).__name__)[:200]
    return good, bad


def known() -> dict[str, Country]:
    """Every country with a usable file, by ISO code."""
    return {**_builtin(), **_local(local_dir())[0]}


def problems() -> dict[str, str]:
    """Local files that cannot be used, with the reason."""
    return _local(local_dir())[1]


def covering(iso: str) -> Country | None:
    """The country whose rules hold in a place: GB for JE, US for PR."""
    return next((c for c in known().values() if iso in c.covers), None)


def licences_of(call: str) -> tuple[str, ...]:
    """The licences whose holders have a call like this: ("CH-HB3",) for HB3XYZ,
    every class where the call does not show it, none when no file knows it."""
    return tuple(
        f"{c.code}-{x.id}"
        for _code, c in sorted(known().items())
        for x in c.licences
        if x.match and x.match.match(call)
    )


def load(code: str) -> Country:
    code = str(code).strip().upper()
    if c := covering(code):
        return c
    why = "; ".join(f"{k}: {v}" for k, v in problems().items())
    raise CountryError(
        f"no rules for country {code!r} (known: {', '.join(sorted(known()))}; add "
        f"{local_dir() / (code.lower() + '.toml')}, see docs/countries.md)"
        + (f". Not usable: {why}" if why else "")
    )


def is_finite_position(lat, lon) -> bool:
    return (
        isinstance(lat, (int, float))
        and isinstance(lon, (int, float))
        and math.isfinite(lat)
        and math.isfinite(lon)
        and -90 <= lat <= 90
        and -180 <= lon <= 360
    )
