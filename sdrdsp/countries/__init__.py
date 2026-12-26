"""Amateur bands, licence classes and visitors' rules, one data file per country.

`data/<cc>.toml` holds what a country allows, with its sources and the day they
were read; `itu.toml` the bands of the three ITU regions; `borders.json` the
country outlines (see README.md here for where they come from).

A country without a built-in file can be added on the box, in
/etc/sdrdsp/countries/<cc>.toml ($SDRDSP_COUNTRIES_DIR). Such a file is held to
the amateur bands of its ITU region, must name a source, and can never replace
a built-in one: the transmit check (sdrdsp.bands) relies on these tables.
"""

from __future__ import annotations

import datetime
import itertools
import math
import os
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from ..boxpaths import native
from ..units import fmt_hz, parse_hz

HERE = Path(__file__).resolve().parent
LOCAL = native("/etc/sdrdsp/countries")

MODES = ("cw", "data", "voice")  # what a band row's `modes` can name
CEPT = ("full", "novice", "none")
MAX_FILE_BYTES = 256 * 1024
MAX_LOCAL_FILES = 64
MAX_ROWS = 256
_CODE = re.compile(r"[A-Z]{2}")
_CLASS = re.compile(r"[A-Z0-9]{1,16}")
_PREFIX = re.compile(r"[A-Z0-9]{1,4}")
_POWER = re.compile(r"(\d+(?:\.\d+)?) W (PEP|ERP|EIRP|unstated)")

Segment = tuple[int, int]  # low and high edge in whole Hz


class CountryError(ValueError):
    """A country file is missing or cannot be used."""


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
    partly: bool = False  # open in parts of the country only, which the note names
    note: str = ""

    def modes_for(self, cls: str) -> tuple[str, ...]:
        return self.class_modes.get(cls, self.modes)


@dataclass(frozen=True)
class Licence:
    id: str
    name: str
    cept: str  # full, novice or none: what it counts as abroad
    calls: str = ""


@dataclass(frozen=True)
class Visitor:
    """Foreign amateurs of one CEPT level: the national class whose rights they get."""

    cept: str
    cls: str
    prefix: str
    areas: dict[str, str]  # part of the country (ISO code) -> its own prefix
    needs_digit: bool = False
    note: str = ""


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
    districts: dict[str, str]
    bands: tuple[Band, ...]
    builtin: bool = True

    def licence(self, cls: str) -> Licence | None:
        return next((x for x in self.licences if x.id == cls), None)

    def visitor(self, cept: str) -> Visitor | None:
        return next((v for v in self.visitors if v.cept == cept), None)

    def rows(self, cls: str) -> tuple[Band, ...]:
        """The rows of the table that a licence class may use."""
        return tuple(b for b in self.bands if cls in b.power)

    def ranges(self, cls: str) -> tuple[Segment, ...]:
        """What a class may use anywhere in the country, neighbours joined.

        A row that is open in parts of the country only is left out: nothing
        here can tell whether the station stands in the right part.
        """
        return joined((b.low, b.high) for b in self.rows(cls) if not b.partly)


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


def _modes(value) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or any(m not in MODES for m in value):
        raise CountryError(f"modes must be a list of {', '.join(MODES)}")
    return tuple(value)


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
    return Band(
        name=_text(raw, "name", 80),
        low=low,
        high=high,
        status=status,
        power=dict(power),
        modes=_modes(raw["modes"]) if "modes" in raw else MODES,
        class_modes={k: _modes(v) for k, v in class_modes.items()},
        width=_hz(raw["width"]) if "width" in raw else None,
        partly=raw.get("partly") is True,
        note=_text(raw, "note", default=""),
    )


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
            Licence(cls, _text(raw, "name", 200), cept, _text(raw, "calls", default=""))
        )
    if not licences:
        raise CountryError("at least one [[licence]] is needed")
    classes = {x.id for x in licences}
    visitors = []
    for raw in _tables(doc, "visitor", 4):
        cept, cls, prefix = raw.get("cept"), raw.get("as"), str(raw.get("prefix", ""))
        areas = raw.get("areas", {})
        if (
            cept not in ("full", "novice")
            or cept in {v.cept for v in visitors}
            or cls not in classes
            or not isinstance(areas, dict)
            or any(not _PREFIX.fullmatch(str(p)) for p in (prefix, *areas.values()))
        ):
            raise CountryError("[[visitor]] needs cept, as (a licence id), prefix and areas")
        note = _text(raw, "note", default="")
        visitors.append(
            Visitor(cept, cls, prefix, dict(areas), raw.get("needs_digit") is True, note)
        )
    rows = _tables(doc, "band", MAX_ROWS)
    if not rows:
        raise CountryError("at least one [[band]] is needed")
    bands = tuple(_band(raw, classes) for raw in rows)
    for a, b in itertools.pairwise(bands):
        if b.low < a.high:
            raise CountryError(f"bands must ascend without overlap: {b.name} at {fmt_hz(b.low)}")
    unattended = doc.get("unattended", {})
    districts = doc.get("districts", {})
    if not isinstance(unattended, dict) or not isinstance(districts, dict):
        raise CountryError("[unattended] and [districts] must be tables")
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
        districts={str(k): str(v) for k, v in districts.items()},
        bands=bands,
        builtin=builtin,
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


@lru_cache(maxsize=1)
def _regions() -> dict[int, tuple[str, tuple[Segment, ...]]]:
    doc = _read(HERE / "itu.toml")["region"]
    return {
        int(n): (r["name"], joined((_hz(a), _hz(b)) for a, b in r["bands"])) for n, r in doc.items()
    }


def itu_bands(region: int) -> tuple[Segment, ...]:
    """The amateur bands of an ITU region: the outer fence, not a permission."""
    return _regions()[region][1]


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
            fence = itu_bands(c.itu_region)
            for b in c.bands:
                if not any(a <= b.low and b.high <= z for a, z in fence):
                    raise CountryError(
                        f"{b.name} {fmt_hz(b.low)}-{fmt_hz(b.high)} is outside the amateur bands "
                        f"of ITU Region {c.itu_region}"
                    )
            good[c.code] = c
            taken |= set(c.covers)
        except (OSError, ValueError, KeyError, RecursionError) as exc:
            bad[path.name] = str(exc)[:200]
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
