"""FM, TV and base station bands by country, for the FM station finder and the RF map.

What a country's transmitters send on, in MHz: of base stations only the half
that they send, not the phones' half. A country without a line of its own takes
those of its ITU region, and a kind of transmitter that nobody knows the bands
of there has none. Read on 26 December 2026; the page behind each line stands
beside it. For looking and estimating, never for transmitting.
"""

from __future__ import annotations

from .countries.reach import country_at, in_square, whole
from .localbands import region

MHZ = 1e6
Bands = tuple[tuple[float, float], ...]

# Members of the CEPT, whose TV and mobile bands are harmonised, and Kosovo.
_CEPT = """
    AD AL AT AX AZ BA BE BG BY CH CY CZ DE DK EE ES FI FO FR GB GE GG GI GR HR HU IE IM IS IT
    JE LI LT LU LV MC MD ME MK MT NL NO PL PT RO RS RU SE SI SK SM TR UA VA XK
"""
EUROPE = frozenset(_CEPT.split())
NORTH_AMERICA = ("US", "PR", "VI", "CA")
# Where RDS codes have the meaning of NRSC-4. Mexico has the same rules.
AMERICAN_CODES = frozenset((*NORTH_AMERICA, "MX"))

# -- FM radio ------------------------------------------------------------------

# ITU Radio Regulations, article 5: broadcasting from 87.5 MHz in Region 1 and from 87 MHz in
# Region 3. In Region 2 all from 76 MHz is broadcasting: TV up to 88 MHz, then FM. 87.9 MHz is
# an American FM channel as well (47 CFR 73.501), so the search starts at 87.5 there too.
# https://www.itu.int/en/ITU-R/terrestrial/broadcast/Pages/bands.aspx
FM_REGION: dict[int, tuple[float, float]] = {1: (87.5, 108.0), 2: (87.5, 108.0), 3: (87.0, 108.0)}
FM: dict[str, tuple[float, float]] = {
    # 76 to 95 MHz until 18 May 2025, then to 99 MHz: Ministry of Internal Affairs and
    # Communications, https://www.soumu.go.jp/menu_seisaku/ictseisaku/housou_suishin/fm-seibi.html
    "JP": (76.0, 99.0),
    # Anatel, Resolução 721/2020, table III: "FM Estendida" from 76 MHz.
    # https://informacoes.anatel.gov.br/legislacao/resolucoes/2020/1383-
    "BR": (76.0, 108.0),
}
FM_ANYWHERE = (min(low for low, _ in FM.values()), 108.0)


def fm_band(country: str | None) -> tuple[float, float]:
    """The FM band of a country in Hz, or of a region (ITU2). Without one Region 1's."""
    here = country or ""  # Guam is in Region 3, the rest of the USA in Region 2
    low, high = FM.get(whole(here) or "") or FM_REGION[region(here)]
    return low * MHZ, high * MHZ


# -- TV --------------------------------------------------------------------------

# Bands, and the width of a channel. By region: what article 5 of the Radio Regulations
# gives to broadcasting, up to 694 or 698 MHz, where the mobile bands begin today. VHF
# only where the country is known, and in Region 2, where nothing else shares it.
TV_REGION: dict[int, tuple[Bands, float]] = {
    1: (((470, 694),), 8),
    2: (((54, 72), (76, 88), (174, 216), (470, 608), (614, 698)), 6),
    3: (((470, 694),), 8),
}
TV: dict[str, tuple[Bands, float]] = {
    # Channels 2 to 36, as in the registers of the FCC and ISED (rfmap.registers).
    **dict.fromkeys(NORTH_AMERICA, (((54, 72), (76, 88), (174, 216), (470, 608)), 6)),
    # Anatel, Resolução 721/2020 as changed by 789/2026.
    # https://informacoes.anatel.gov.br/legislacao/resolucoes/2026/2157-resolucao-789
    "BR": (((174, 216), (470, 608), (614, 698)), 6),
    # ACMA, stations book, General information: channels 6 to 12 and 28 to 51.
    # https://www.acma.gov.au/sites/default/files/2026-07/General%20Information.pdf
    "AU": (((174, 230), (526, 694)), 7),
    # Channels 13 to 52: https://www.soumu.go.jp/main_content/000282126.pdf
    "JP": (((470, 710),), 6),
    # Radio Spectrum Management, channels 25 to 39.
    # https://rsm.govt.nz/assets/Uploads/documents/digital-television-channel-usage-table.pdf
    "NZ": (((502, 622),), 8),
}

# -- Base stations ------------------------------------------------------------------

# GSM and UMTS use these nearly everywhere in Regions 1 and 3, and those in Region 2
# (https://en.wikipedia.org/wiki/GSM_frequency_bands, .../UMTS_frequency_bands). A country
# has more bands than that, which are not known here.
MOBILE_REGION: dict[int, Bands] = {
    1: ((925, 960), (1805, 1880), (2110, 2170)),
    2: ((869, 894), (1930, 1990)),
    3: ((925, 960), (1805, 1880), (2110, 2170)),
}
# The gaps matter: WiFi at 2.4 GHz and the phones' own halves lie between the bands.
_EUROPEAN: Bands = (
    (758, 821), (925, 960), (1427, 1517), (1805, 1880), (2110, 2170), (2570, 2690), (3400, 3800),
)  # fmt: skip
# Asia and the Pacific: the regulators' and operators' answers collected by the Asia-Pacific
# Telecommunity, https://iafi.in/system/static/uploads/pdf/IAFI-OPERATOR-FREQ-AWG-33.pdf.
# It is from before some of their 5G bands came into use.
MOBILE: dict[str, Bands] = {
    **dict.fromkeys(EUROPE, _EUROPEAN),
    **dict.fromkeys(NORTH_AMERICA, (
        (617, 652), (728, 768), (869, 894), (1930, 1995), (2110, 2200), (2350, 2360),
        (2496, 2690), (3450, 3980),
    )),
    # Anatel, Resolução 757/2022. 773/2025 replaced it and could not be read.
    # https://informacoes.anatel.gov.br/legislacao/resolucoes/2022/1760-resolucao-757
    "BR": ((758, 803), (864, 894), (943.5, 960), (1805, 1880), (2110, 2170), (2620, 2690)),
    "AU": ((758, 803), (870, 890), (935, 960), (1805, 1880), (2110, 2170), (2302, 2400),
           (2620, 2690), (3400, 3700)),
    "CN": ((870, 880), (934, 960), (1805, 1915), (2010, 2025), (2110, 2170), (2300, 2370),
           (2555, 2655)),
    "ID": ((869, 880), (925, 960), (1805, 1880), (2110, 2170), (2300, 2390)),
    "IN": ((869, 889), (935, 960), (1805, 1880), (2110, 2170), (2300, 2400), (2535, 2555),
           (2635, 2655)),
    "JP": ((773, 803), (860, 890), (945, 960), (1475.9, 1510.9), (1805, 1880), (2110, 2170),
           (2545, 2645), (3400, 4100), (4500, 4600)),
    "KR": ((874, 894), (949.3, 959.3), (1810, 1860), (2110, 2170), (2620, 2670), (3400, 3700)),
    "MY": ((869, 874), (925, 960), (1805, 1880), (2110, 2170), (2620, 2690)),
    # Its own table of spectrum use, PIB 21.
    # https://www.rsm.govt.nz/assets/Uploads/documents/pibs/table-of-radio-spectrum-usage-in-new-zealand-pib-21.pdf
    "NZ": ((758, 803), (870, 885), (935, 960), (1805, 1880), (2110, 2170), (2300, 2370),
           (2620, 2690), (3434, 3497), (3590, 3800)),
    "PH": ((870, 890), (925, 960), (1805, 1880), (2110, 2145), (2300, 2400), (2500, 2690)),
    "SG": ((927, 960), (1805, 1880), (2110, 2170), (2570, 2680)),
    "TH": ((758, 803), (869, 889), (935, 960), (1805, 1845), (2110, 2170), (2310, 2370),
           (2500, 2690)),
    "VN": ((925, 960), (1805, 1880), (2110, 2170)),
}  # fmt: skip


def _hz(bands: Bands) -> list[list[float]]:
    return [[low * MHZ, high * MHZ] for low, high in bands]


def tv(country: str | None) -> tuple[list[list[float]], float]:
    """The TV bands of a country, and the width of a channel, in Hz. None: no bands."""
    code = whole(country)
    if code is None:
        return [], 8 * MHZ
    bands, width = TV.get(code) or TV_REGION[region(code)]
    return _hz(bands), width * MHZ


def mobile(country: str | None) -> list[list[float]]:
    """What base stations send on in a country, in Hz. None: no bands."""
    code = whole(country)
    return _hz(MOBILE.get(code) or MOBILE_REGION[region(code)]) if code else []


def here(position: tuple[float, float] | None) -> str | None:
    """The country of a position, for the functions above. None far out at sea and in
    Antarctica, where no country's bands apply."""
    if position is None:
        return None
    around = in_square(*position)
    # All of Europe has the same bands: no need to look at its borders closely.
    country = around[0] if around and EUROPE.issuperset(around) else country_at(*position)
    return None if country == "AQ" else country
