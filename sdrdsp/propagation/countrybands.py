"""Which amateur bands a country opens, for the TX-window planner's advice.

`rules()` is the one place here that reads the country files
(sdrdsp/countries/data/<code>.toml, and itu.toml for a country without one).
Nothing in this file allows or refuses a transmission.
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..units import parse_hz

COUNTRIES = Path(__file__).resolve().parent.parent / "countries"
Segment = tuple[float, float]  # low and high edge in Hz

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


@dataclass(frozen=True)
class Rules:
    name: str  # "France", "ITU Region 3"
    segments: tuple[Segment, ...]  # ascending, neighbours joined
    known: bool = True  # False: no file for the country, these are its ITU region's bands


def joined(rows: Iterable[Segment]) -> tuple[Segment, ...]:
    out: list[Segment] = []
    for low, high in sorted(rows):
        if out and low <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], high))
        else:
            out.append((low, high))
    return tuple(out)


@lru_cache(maxsize=32)
def rules(code: str) -> Rules:
    """The bands of a country by ISO code, of PR, JE and the like by the country
    whose rules cover them, or of a whole region with ITU1, ITU2 or ITU3."""
    for path in sorted((COUNTRIES / "data").glob("*.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        if code == data["code"] or code in data["covers"]:
            rows = ((parse_hz(b["low"]), parse_hz(b["high"])) for b in data["band"])
            return Rules(data["name"], joined(rows))
    if code in ("ITU1", "ITU2", "ITU3"):
        region = code[3]
    elif len(code) == 2 and code.isascii() and code.isalpha():
        region = "2" if code in REGION_2 else "3" if code in REGION_3 else "1"
    else:
        raise ValueError(f"country {code!r}: want an ISO code such as CH or US")
    data = tomllib.loads((COUNTRIES / "itu.toml").read_text(encoding="utf-8"))["region"][region]
    rows = ((parse_hz(low), parse_hz(high)) for low, high in data["bands"])
    return Rules(data["name"], joined(rows), known=code.startswith("ITU"))


def common(a: Iterable[Segment], b: Iterable[Segment]) -> tuple[Segment, ...]:
    """What two lists of segments share."""
    b = tuple(b)
    both = ((max(x[0], y[0]), min(x[1], y[1])) for x in a for y in b)
    return joined(s for s in both if s[0] < s[1])
