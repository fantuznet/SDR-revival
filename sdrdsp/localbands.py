"""What differs from country to country in the things sdrdsp listens to.

Receiving only: nothing here allows or refuses a transmission (that is
sdrdsp/bands.py with the files in sdrdsp/countries/). `here()` says whose
values count, and every table answers for an ISO code, for a whole region with
ITU1, ITU2 or ITU3, and for None (nothing known: the plan of Region 1).

sdrbox keeps the same values in its region files (sdrbox/regions/itu2.yaml and
itu3.yaml), because neither package imports the other; tests/test_localbands.py
holds the two together.
"""

from __future__ import annotations

from .countries import region_of

ITU = ("ITU1", "ITU2", "ITU3")


def check(country: str | None) -> str | None:
    """The code in capitals, None for none; ValueError when it is no ISO code."""
    code = (country or "").strip().upper()
    if not code:
        return None
    if code not in ITU and not (len(code) == 2 and code.isascii() and code.isalpha()):
        raise ValueError(f"country {country!r}: want an ISO code such as CH or US")
    return code


def region(country: str | None) -> int:
    """The ITU region of a code that check() took; 1 when nothing is known."""
    if country in ITU:
        return int(country[3])
    return region_of(country) if country else 1


def here(country: str | None = None) -> str | None:
    """Whose frequencies count: the country given, else the one the box's settings name."""
    from . import site

    return check(country) or check(site.listening())


# --------------------------------------------------- broadcast FM de-emphasis

# Broadcast FM lifts the treble before it is sent and the receiver takes it down
# again, with a time constant of 50 or 75 microseconds. ITU-R BS.450-4 (10/2019),
# 1.2: Europe 50, the USA 75; it names nobody else. Read on 2026-12-26 for others:
#   75: Canada (BETS-6 issue 3), Mexico (DT-IFT-002), Uruguay (URSEC, Reglamento
#       Tecnico FM 7.2), the Philippines (KBP technical standards 5.2.3)
#   50: Japan (Ministry ordinance on FM broadcasting), Brazil (Anatel Ato 4174/2021, 1.1.3)
# South Korea, the rest of the Americas (75) and the rest of the world (50) rest on
# Wikipedia's "FM broadcasting" only. The French territories and Greenland are taken
# to follow France and Denmark, which nobody confirmed.
EUROPE_US, AMERICA_US = 50, 75
_NOT_75 = frozenset({"BR", "BL", "GF", "GL", "GP", "MF", "MQ", "PM"})  # in Region 2, but 50
_ALSO_75 = frozenset({"KR", "PH", "AS", "GU", "MP"})  # in Region 3, but 75


def deemphasis_us(country: str | None) -> int:
    """The de-emphasis of broadcast FM in a country, in microseconds."""
    if country in _ALSO_75 or (region(country) == 2 and country not in _NOT_75):
        return AMERICA_US
    return EUROPE_US


def deemphasis(value: str | float | None = "auto", country: str | None = None) -> float:
    """Seconds from what somebody wrote: 50, 75 or "auto" for the country's."""
    text = str("auto" if value is None else value).strip().lower()
    if text == "auto":
        return deemphasis_us(here(country)) / 1e6
    if text not in ("50", "75"):
        raise ValueError(f"deemphasis {value!r}: want 50, 75 or auto")
    return int(text) / 1e6
