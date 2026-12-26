"""Which amateur bands a country opens, for the TX-window planner's advice.

From the country files (sdrdsp.countries), and the ITU region's bands for a
country without one. A licence class may follow the country, as in the TX band
file: CH-HB3. Nothing in this file allows or refuses a transmission.
"""

from __future__ import annotations

from dataclasses import dataclass

from .. import countries
from ..countries import HERE as COUNTRIES
from ..countries import REGION_2, REGION_3, Segment, common, joined, region_of
from ..countries.where import locate

__all__ = [
    "COUNTRIES",
    "REGION_2",
    "REGION_3",
    "Rules",
    "check",
    "common",
    "joined",
    "licence",
    "planning",
    "rules",
]


@dataclass(frozen=True)
class Rules:
    name: str  # "France", "ITU Region 3"
    segments: tuple[Segment, ...]  # ascending, neighbours joined
    known: bool = True  # False: no file for the country, these are its ITU region's bands
    cls: str | None = None  # the licence class these are the bands of, None: every class
    classes: tuple[str, ...] = ()  # the classes the country has
    note: str = ""


def rules(licence: str, home: str | None = None) -> Rules:
    """The bands of a country by ISO code, of PR, JE and the like by the country
    whose rules cover them, or of a whole region with ITU1, ITU2 or ITU3.

    "CH-HB3" is one licence class. home: the licence of a visitor, "CH-HB3" too,
    who gets the class that the country gives to its CEPT level, or no band."""
    code, _dash, cls = licence.partition("-")
    if c := countries.covering(code):
        ids = tuple(x.id for x in c.licences)
        note = ""
        if not cls and home and (level := _cept(home)):
            visitor = c.visitor(level)
            if visitor is None:
                note = f"{c.name} does not recognise {home}: no band without its own permit."
                return Rules(c.name, (), classes=ids, note=note)
            cls = visitor.cls
        if cls and cls not in ids:
            note = f"{_unknown(c, cls)}, so all of them count."
            cls = ""
        rows = c.rows(cls) if cls else c.table()
        return Rules(
            c.name, joined((b.low, b.high) for b in rows), cls=cls or None, classes=ids, note=note
        )
    if code in ("ITU1", "ITU2", "ITU3"):
        region = int(code[3])
    elif len(code) == 2 and code.isascii() and code.isalpha():
        region = region_of(code)
    else:
        raise ValueError(f"country {code!r}: want an ISO code such as CH or US")
    return Rules(countries.itu_name(region), countries.itu_bands(region), known=code[:3] == "ITU")


def _unknown(c: countries.Country, cls: str) -> str:
    return f"{cls} is no licence class of {c.name} ({', '.join(x.id for x in c.licences)})"


def _cept(licence: str) -> str | None:
    """The CEPT level of a licence such as CH-HB3, None when no class is named."""
    code, _dash, cls = licence.partition("-")
    c = countries.covering(code)
    found = c.licence(cls) if c else None
    return found.cept if found else None


def check(country: str) -> str:
    """What somebody typed; ValueError for a country or class that is not there."""
    for code in (c.strip().upper() for c in country.split(",") if c.strip()):
        rules(code)
        name, dash, cls = code.partition("-")
        c = countries.covering(name)
        if dash and (c is None or c.licence(cls) is None):
            raise ValueError(_unknown(c, cls) if c else f"no licence classes are known for {name}")
    return country


def licence(country: str | None, cls: str | None = None, call: str | None = None) -> str | None:
    """The licence of the station, "CH-HB3": with the class given, else the one the
    call sign shows, else the country alone, whose classes then all count."""
    if not country:
        return None
    code = country.upper()
    cls = str(cls or "").strip().upper().removeprefix(f"{code}-")
    if cls:
        return f"{code}-{cls}"
    own = countries.covering(code)
    shown = countries.licences_of(str(call or "").strip().upper())
    if own and len(shown) == 1 and shown[0].startswith(f"{own.code}-"):
        return f"{code}-{shown[0].partition('-')[2]}"
    return code


def planning(licence: str | None, lat: float | None = None, lon: float | None = None) -> str | None:
    """Whose bands to advise on: the licence ("CH" or "CH-HB3"), and with a position in
    another country what both allow ("CH-HB3,FR"). None when nothing is known."""
    if not licence or "," in licence or lat is None or lon is None:
        return licence or None
    try:
        here = locate(lat, lon).code
    except ValueError:
        return licence
    if here is None:
        return licence
    code = licence.upper().partition("-")[0]
    home, stands = countries.covering(code), countries.covering(here)
    if here == code or (home and stands and home.code == stands.code):
        return licence
    return f"{licence},{here}"
