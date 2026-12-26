"""Which amateur bands a country opens, for the TX-window planner's advice.

From the country files (sdrdsp.countries), and the ITU region's bands for a
country without one. Nothing in this file allows or refuses a transmission.
"""

from __future__ import annotations

from dataclasses import dataclass

from .. import countries
from ..countries import HERE as COUNTRIES
from ..countries import Segment, common, joined
from ..countries.where import locate

__all__ = ["COUNTRIES", "REGION_2", "REGION_3", "Rules", "common", "joined", "planning", "rules"]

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


def rules(code: str) -> Rules:
    """The bands of a country by ISO code, of PR, JE and the like by the country
    whose rules cover them, or of a whole region with ITU1, ITU2 or ITU3."""
    if c := countries.covering(code):
        return Rules(c.name, joined((b.low, b.high) for b in c.bands))
    if code in ("ITU1", "ITU2", "ITU3"):
        region = int(code[3])
    elif len(code) == 2 and code.isascii() and code.isalpha():
        region = 2 if code in REGION_2 else 3 if code in REGION_3 else 1
    else:
        raise ValueError(f"country {code!r}: want an ISO code such as CH or US")
    return Rules(countries.itu_name(region), countries.itu_bands(region), known=code[:3] == "ITU")


def planning(licence: str | None, lat: float | None = None, lon: float | None = None) -> str | None:
    """Whose bands to advise on: the licence's country, and with a position in
    another one what both allow ("CH,FR"). None when nothing is known."""
    if not licence or "," in licence or lat is None or lon is None:
        return licence or None
    try:
        here = locate(lat, lon).code
    except ValueError:
        return licence
    if here is None:
        return licence
    home, stands = countries.covering(licence.upper()), countries.covering(here)
    if here == licence.upper() or (home and stands and home.code == stands.code):
        return licence
    return f"{licence},{here}"
