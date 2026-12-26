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

from dataclasses import dataclass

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


# ---------------------------------------------------------------------- APRS

# From sigidwiki's APRS page and the IARU band plans, as in sdrbox's region files.
APRS_HZ = {1: 144.8e6, 2: 144.39e6, 3: 144.8e6}
_APRS = {
    "AR": 144.93e6, "UY": 144.93e6, "BR": 145.57e6,
    "TH": 144.39e6, "MY": 144.39e6, "SG": 144.39e6, "ID": 144.39e6,
    "CN": 144.64e6, "TW": 144.64e6, "HK": 144.64e6,
    "AU": 145.175e6, "NZ": 144.575e6, "JP": 144.66e6,
}  # fmt: skip


def aprs_hz(country: str | None) -> float:
    return _APRS.get(country or "", APRS_HZ[region(country)])


# ------------------------------------- sensors and meters between 860 and 930 MHz


@dataclass(frozen=True)
class Sensors:
    """The band below 1 GHz where a country's licence-free sensors are."""

    low: float
    high: float
    freq: float  # where to listen first: the middle of the band, unless a source says more
    source: str

    @property
    def text(self) -> str:
        return f"{self.low / 1e6:g}-{self.high / 1e6:g} MHz"


# Read on 2026-12-26. ITU Region 3 has no common band, so a country without an
# official source is left out and gets no suggestion: Thailand, Taiwan, Malaysia,
# the Philippines and Indonesia have such bands, but no text of theirs could be read.
SENSORS_CHECKED = "2026-12-26"
_CEPT = Sensors(863e6, 870e6, 868.3e6, "ERC Recommendation 70-03")
_AMERICA = Sensors(902e6, 928e6, 915e6, "47 CFR 15.247 and 15.249")
SENSORS: dict[str, Sensors] = {
    "AU": Sensors(915e6, 928e6, 921.5e6, "LIPD Class Licence 2015, compilation of 2 March 2023"),
    "NZ": Sensors(915e6, 928e6, 921.5e6, "Gazette notice 2022-go3100"),
    "JP": Sensors(920.5e6, 923.5e6, 922e6, "ARIB STD-T108 version 1.4"),
    "KR": Sensors(917e6, 923.5e6, 920.25e6, "MSIT notice 2026-9, article 5"),
    "IN": Sensors(865e6, 868e6, 866.5e6, "G.S.R. 853(E) of 10 December 2021"),
    "SG": Sensors(920e6, 925e6, 922.5e6, "IMDA TS SRD issue 1 rev 7"),
    "HK": Sensors(920e6, 925e6, 922.5e6, "OFCA HKCA 1078 issue 2"),
    "CN": Sensors(868e6, 868.6e6, 868.3e6, "MIIT notice 2019 No. 52"),
    "VN": Sensors(918.4e6, 923e6, 920.7e6, "Circular 08/2021/TT-BTTTT"),
}


def sensors(country: str | None) -> Sensors | None:
    """The band of a country, None where no official source was read."""
    if s := SENSORS.get(country or ""):
        return s
    return {1: _CEPT, 2: _AMERICA}.get(region(country))


# ------------------------------------------------- licence-free handheld radios


@dataclass(frozen=True)
class Handhelds:
    """What a country has instead of PMR446."""

    name: str
    low: float
    high: float
    channel: float  # one to start with
    source: str

    @property
    def text(self) -> str:
        return f"{self.name}, {self.low / 1e6:.7g}-{self.high / 1e6:.7g} MHz"


_PMR446 = frozenset({"IN", "VN"})  # G.S.R. 1047(E) of 18 October 2018; Circular 08/2021/TT-BTTTT
HANDHELDS: dict[str, Handhelds] = {
    "US": Handhelds("FRS and GMRS", 462.55e6, 467.725e6, 462.5625e6, "47 CFR 95.563 and 95.1763"),
    "CA": Handhelds(
        "FRS and GMRS", 462.55e6, 467.7125e6, 462.5625e6, "ISED PS 462/467 MHz, 2nd edition"
    ),
    "AU": Handhelds("UHF CB", 476.4125e6, 477.4125e6, 476.425e6, "ACMA, CB radio class licence"),
    "NZ": Handhelds("PRS", 476.425e6, 477.4125e6, 476.425e6, "Gazette notice 2011-go3629"),
    "CN": Handhelds("the public handhelds", 409.75e6, 409.9875e6, 409.75e6, "MIIT 2005 No. 423"),
    "JP": Handhelds(
        "the low-power handhelds", 421.8e6, 422.3e6, 422.2e6, "MIC working group 2015, 12-3"
    ),
}


def pmr446(country: str | None) -> bool | None:
    """Whether PMR446 exists there; None when no source says so (parts of Region 3)."""
    if country in HANDHELDS or region(country) == 2:
        return False
    return True if region(country) == 1 or country in _PMR446 else None
